"""Deep research as a graph (VOX-WRK-012): it looks for what is missing, and for nothing else.

    gap_check --Send, one for each search--> lane (search, open, take the parts that fit)
        ^                                       |
        |                                    gather --Send, one for each subject--> extract (claims, each held against its page)
        +--------------------------------------------------------------------------------+
    gap_check --nothing is missing, or the rounds or the budget are used up--> remember --> end

It is built into the graphs of the recipes as one node. Before: `subjects`, `rigor` or the needs of the kind. After: `claims`, `sources`, `unresolved` and
the `log`. A subject is what is looked into: an idea, a section of a report, people who should see something:

    {key, about, market, rivals, numbers, search, other}        the last five are the words that a search of checklists.yaml is made of
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import re
from collections.abc import Awaitable, Callable
from itertools import zip_longest

from app.local.ask.tools.base import Unavailable
from app.local.ask.work import evidence as e
from app.local.ask.work import facts
from app.local.ask.work.desk import Desk, WorkFailed
from app.local.ask.work.forms import form, many, number, one_of, refs, text
from app.local.ask.work.schema import REDUCED, Claim, Task, WorkState, changes
from app.local.graph_library import END, START, RetryPolicy, Send, StateGraph

log = logging.getLogger("app.local.ask.work.research")

AT_A_TIME = 9               # sources that are read for one subject in one round
LANE_S = 90
_YC = "ycombinator.com"


def node(desk: Desk, work: Callable[[Desk], Awaitable[object]], doing: str = "") -> Callable:
    """A step of ours as a node of a graph: it gets the state, and gives back the channels that it changed. `doing`: what the person reads meanwhile."""
    async def go(state: dict):
        d = desk.at(state)
        if doing:
            d.doing(doing)
        before = desk.at(state).made
        extra = await work(d, **{k: v for k, v in state.items() if k not in WorkState.__annotations__})
        changed = changes(before, d.made)
        return extra(changed) if callable(extra) else changed       # a step that also says where to go on: Command(update=..., goto=...)
    go.__name__ = getattr(work, "__name__", "step")
    return go


def needs_of(d: Desk) -> list[e.Requirement]:
    return e.requirements(d.made["rigor"])


def _mine(d: Desk, subject: str) -> list[dict]:
    return [c for c in d.made.get("claims", {}).values() if c["subject"] == subject]


async def recall(d: Desk) -> None:
    """What earlier work found on the same markets, as long as it is fresh. It is not looked up again."""
    needed, today, reused = needs_of(d), d.now.date(), 0
    d.made |= {"rounds": 0, "checklist": e.CHECKLISTS.version}
    if d.offline:
        return
    memory, claims = e.Memory(d.app.state.store.pool), d.made.setdefault("claims", {})
    for s in d.made["subjects"]:
        if not s.get("market"):
            continue
        for old in await memory.of(s["market"]):
            need = next((n for n in needed if n.claim == old["type"]), None)
            if need is None or not e.fresh(old | {"dated": old["fields"].get("dated", True)}, need, today) or not old["sources"]:
                continue
            for page in old["sources"]:
                if page["url"] not in {x["url"] for x in d.sources}:
                    d.sources.append(page | {"n": len(d.sources) + 1, "subjects": [s["key"]], "date": None})
            numbers = [next(x["n"] for x in d.sources if x["url"] == p["url"]) for p in old["sources"]]
            c = Claim(id=_id(s["key"], old["type"], old["text"]), type=old["type"], subject=s["key"], text=old["text"], refs=numbers, as_of=old["as_of"], dated=old["fields"].get("dated", True), remembered=True, **{k: old["fields"].get(k, "") for k in ("name", "amount", "when")})
            claims.setdefault(c.id, c.model_dump())
            reused += 1
    if reused:
        d.decided(f"{reused} facts on these markets were still fresh from earlier work, so I did not look them up again.")


async def gap_check(d: Desk) -> None:
    """What is missing, and the searches for it. The decision is code's, and each has its reason."""
    needed, today, sources, budget = needs_of(d), d.now.date(), {s["n"] for s in d.sources}, e.CHECKLISTS.budget
    round_, tasks, left = d.made.get("rounds", 0), [], []
    used = len(d.made.get("searched", []))
    for s in d.made["subjects"]:
        for gap in e.gaps(needed, _mine(d, s["key"]), sources, today):
            words = e.searches(gap, s, round_, d.now.year) if round_ < budget.rounds and used + len(tasks) < budget.searches else []
            for w in words:
                if w.casefold() not in {t["words"].casefold() for t in tasks}:
                    tasks.append(Task(need=gap.need.id, subject=s["key"], words=w, reason=gap.reason).model_dump())
            if words:
                d.made.setdefault("looked", []).append([s["key"], gap.need.what[:1].upper() + gap.need.what[1:], gap.reason, words[0]])
            else:
                left.append((s["key"], gap))
    d.made |= {"tasks": tasks, "rounds": round_ + (1 if tasks else 0)}
    if not tasks:
        others = [x for x in d.made.get("unresolved", []) if not x.startswith(tuple(f"{s['key']}: " for s in d.made["subjects"]))]
        d.made["unresolved"] = others + [_not_proven(key, [g for k, g in left if k == key]) for key in dict.fromkeys(k for k, _ in left)]
        d.decided("Nothing is missing any more, so I stopped looking." if not left else f"{'One thing' if len(left) == 1 else f'{len(left)} things'} could not be found in {round_} rounds. {'It is' if len(left) == 1 else 'They are'} named under \"What to know\".")
    elif round_:
        first, more = tasks[0], len({(t["need"], t["subject"]) for t in tasks}) - 1
        what = next(n.what for n in needed if n.id == first["need"]).split(",")[0]
        d.note(f"Still missing for {first['subject']}: {what}{f', and {more} more like it' if more else ''}. So I look once more.")


def _not_proven(key: str, left: list[e.Gap]) -> str:
    said = "; ".join(f"{g.need.what.split(',')[0]} ({g.reason})" for g in left)
    return f"{key}: not proven are {said}."


def to_lanes(state: dict) -> list[Send] | str:
    if not state["tasks"]:
        return "remember"
    keep = {k: state[k] for k in ("sources", "searched") if k in state}
    return [Send("lane", {**keep, "task": t}) for t in state["tasks"]]


async def lane(d: Desk, *, task: dict) -> None:
    """One search and its pages. A lane that fails says so and stops nobody else."""
    try:
        async with asyncio.timeout(LANE_S):
            await d.look(task["words"], task["subject"], pages=3, need=task["need"])
    except (Unavailable, TimeoutError) as exc:
        d.caveat("One of the searches took too long, so something may be missing." if isinstance(exc, TimeoutError) else "One of the searches did not work, so something may be missing.")


async def gather(d: Desk) -> None:
    if not any(s["text"] for s in d.sources):
        raise WorkFailed("The web could not be searched just now. What was done until then is kept, so I can go on from there.")


def to_extract(state: dict) -> list[Send] | str:
    keep = {k: state[k] for k in ("sources", "claims", "read", "rigor") if k in state}
    out = []
    for s in state["subjects"]:
        new = _in_turn([x for x in state["sources"] if s["key"] in x["subjects"] and x["text"] and x["n"] not in (state.get("read") or {}).get(s["key"], [])])
        if new:
            out.append(Send("extract", {**keep, "subject": s, "new": new[:AT_A_TIME]}))
    return out or "gap_check"


def _in_turn(sources: list[dict]) -> list[int]:
    """One page for each thing that has to be proven, then the second of each: a model takes most from what it reads first. A longer text goes before an excerpt."""
    by_need: dict[str, list[int]] = {}
    for s in sorted(sources, key=lambda s: len(s["text"]) < 400):
        by_need.setdefault(s.get("need", ""), []).append(s["n"])
    return [n for row in zip_longest(*by_need.values()) for n in row if n]


async def extract(d: Desk, *, subject: dict, new: list[int]) -> None:
    """The claims of the new pages, only of the kinds that are missing. Each is compared with its page before it counts."""
    d.made.setdefault("read", {})[subject["key"]] = [*d.made.get("read", {}).get(subject["key"], []), *new]
    today = d.now.date()
    missing = [g.need for g in e.gaps(needs_of(d), _mine(d, subject["key"]), {s["n"] for s in d.sources}, today)] or needs_of(d)
    told = _markets(d, new) if any(n.claim == _MARKET for n in missing) else []
    asked = [n for n in missing if not (told and n.claim == _MARKET)] or missing        # what code has read is not asked for again
    made = await d.fill("extract", "You take facts out of sources for a careful report. You write down only what a source says, one fact in one sentence, with its numbers, names and dates exactly as the source has them. A forecast is told as a forecast.",
                        f"The subject: {subject['about']}\n\nLook for:\n" + "\n".join(f"- {n.claim}: {n.what}" for n in asked)
                        + "\n\nGo through the kinds one after the other. For each give one or two facts, if the sources have them, from different sources, and none that is not on this subject. A sentence that names several firms becomes a fact on each of the two that fit best. "
                        "Each sentence is understood alone: it names the firm or the market and never says \"it\" or \"the round\". For each fact: its kind from the list; the sentence; its sources; the name of the firm when it is about one, else empty; the amount of money or the size exactly as it is written with its unit, else empty; "
                        "and the month or year that it speaks of, else empty. When the sources have nothing of a kind, give nothing for it.",
                        form(facts=many(form(type=one_of(*dict.fromkeys(n.claim for n in asked)), text=text(300), refs=refs(max(s["n"] for s in d.sources)), name=text(50), amount=text(50), when=text(24)), 0, 10)),
                        sources=d.passages(new, chars=1_100), most=1_800)
    rows = told + [f for m in made["facts"] if m["text"] for x in _each_firm(m) if _fits(f := _raised(x) | {"refs": [r for r in m["refs"] if r in new]}, d)]
    for f in await d.backed(await _on_the_subject(d, subject, missing, rows)):
        when = e.as_of(f["when"], today) or e.as_of(max((y for y in re.findall(r"\b20[0-4]\d\b", f["text"]) if int(y) <= today.year), default=""), today)
        c = Claim(id=_id(subject["key"], f["type"], f["text"]), subject=subject["key"], as_of=(when or today).isoformat(), dated=when is not None, **{k: f[k] for k in ("type", "text", "refs", "name", "amount", "when")})
        d.made.setdefault("claims", {})[c.id] = c.model_dump()


_FIRMS, _MARKET = ("funded_firm", "competitor"), "market_size"


async def _on_the_subject(d: Desk, subject: dict, needs: list[e.Requirement], rows: list[dict]) -> list[dict]:
    """A statement can be true and still say nothing about this idea. Each is held against what makes one of its kind belong here, each firm against what
    it sells (a sentence on where a firm sits says nothing on whether it is a rival), and each market by its name. A firm that the idea named itself is one."""
    if d.offline:
        return rows
    rules = {n.claim: n.belongs for n in needs if n.belongs}
    named = [r.casefold() for r in subject.get("rivals") or ()]
    known = {f["name"] for f in rows if f["type"] in _FIRMS and any(facts.same_firm(f["name"], r) for r in named)}
    asked, sizes = [f for f in rows if f["type"] in rules], [f for f in rows if f["type"] == _MARKET]
    firms = [n for n in dict.fromkeys(f["name"] for f in rows if f["type"] in _FIRMS) if n not in known]
    parts, shape = [], {}
    if asked:
        parts.append("When a statement belongs here:\n" + "\n".join(f"- {k}: {v}" for k, v in rules.items()) + "\n\nThe statements:\n" + "\n".join(f"{n}. ({f['type']}) {f['text']}" for n, f in enumerate(asked, 1))
                     + "\nFor each statement: its number; in at most ten words what it is about, whoever says it; and whether that is \"this\", \"part of this\" (a cause, a cost or a larger problem that has this one in it) or \"something else\" (another industry, another kind of project, technology in general).")
        shape["statements"] = many(form(n=number(1, len(asked), whole=True), about=text(100), belongs=one_of("this", "part of this", "something else")), len(asked), len(asked))
    if sizes:
        parts.append("The markets:\n" + "\n".join(f"{n}. {f['text']}" for n, f in enumerate(sizes, 1)) + f"\nFor each market: its number; its name in a few words; and what it is for a product that is sold as \"{subject.get('market', '')}\": \"its market\" when analysts would list the product in it, also under another name; "
                     "\"too wide\" when it is software, cloud, data or AI as a whole, or a whole industry; \"another\" when the product is not sold in it, or when it is about takeovers or investments.")
        shape["markets"] = many(form(n=number(1, len(sizes), whole=True), name=text(60), kind=one_of("its market", "too wide", "another")), len(sizes), len(sizes))
    if firms:
        parts.append("The firms, with what the sources say of them:\n" + "\n".join(f"- {n}: {' '.join(f['text'] for f in rows if f['name'] == n)[:260]}" for n in firms) + "\nFor each firm: its name; in at most eight words what it sells, or \"unknown\" when neither the sources nor you know this firm; "
                     "and whether that does the same job as the product, or a larger job that has this one in it, for the same kind of buyers. An unknown one does not, and neither does an investor.")
        shape["firms"] = many(form(firm=one_of(*firms), sells=text(80), same_job=one_of("yes", "no")), len(firms), len(firms))
    if not parts:
        return rows
    said = await d.fill("belongs", "You check the evidence of a colleague before an investor reads it. You are strict: most weak reports fail because true statements are about something else.",
                        f"{'The product' if subject.get('market') else 'What is asked for'}: {subject['about']}\n\n" + "\n\n".join(parts), form(**shape), most=70 * len(asked) + 45 * len(sizes) + 60 * len(firms) + 80)
    # Named by number and by name, because a list that is only counted slips by one. What is not named does not belong.
    good = {id(asked[r["n"] - 1]) for r in said.get("statements", ()) if r["belongs"] != "something else"} | {id(sizes[r["n"] - 1]) for r in said.get("markets", ()) if r["kind"] == "its market"}
    rivals = known | {r["firm"] for r in said.get("firms", ()) if r["same_job"] == "yes" and "unknown" not in r["sells"].casefold()}
    out = [f for f in rows if (f["type"] not in _FIRMS or f["name"] in rivals) and (id(f) in good or f["type"] not in {*rules, _MARKET})]
    counted = d.made.setdefault("counted", {})
    counted["beside"] = counted.get("beside", 0) + len(rows) - len(out)
    return out


_LIST = re.compile(r"\b(?:include|includes|including|such as|like|are|against|versus|vs\.?)\s+((?:[^,.;]{2,40},\s*)+(?:(?:and|or)\s+)?[^,.;]{2,40})", re.I)


def _each_firm(f: dict) -> list[dict]:
    """"The tools include Debezium, Fivetran and Airbyte" names three firms, and is a fact on each of them."""
    if f["type"] != "competitor" or f["name"] or not (m := _LIST.search(f["text"])):
        return [f]
    names = [re.sub(r"^(?:and|or)\s+", "", x.strip()) for x in re.split(r",\s*|\s+(?:and|or)\s+", m[1])]
    return [f | {"name": n} for n in dict.fromkeys(names) if n[:1].isupper() and len(n.split()) <= 4][:6]


def _markets(d: Desk, numbers: list[int]) -> list[dict]:
    """The sizes that market reports among these pages name, read by code."""
    out = []
    for s in d.sources:
        if s["n"] in numbers and (m := facts.market_told(s["title"], s["text"], d.now.year)):
            out.append({"type": _MARKET, "text": f"The {m['name'].lower() if m['name'].istitle() else m['name']} market was {m['amount']} in {m['when']}.", "refs": [s["n"]], "name": "", "amount": m["amount"], "when": m["when"]})
    return out


def _fits(f: dict, d: Desk) -> bool:
    """What code can tell of a kind: money that was raised is no price, a market has a size in dollars, and what an investor asks for stands on that investor's page."""
    if f["type"] == "funded_firm":
        worth = re.search(rf"\bvalu(?:e|es|ed|ing|ation)\b[^.$€£]{{0,30}}{re.escape(f['amount'])}", f["text"], re.I)       # what a firm is worth is not what it raised
        return bool(f["name"]) and is_money(f["amount"]) and worth is None
    if f["type"] == "market_size":
        if any(int(y) > d.now.year for y in re.findall(r"\b20[0-9]\d\b", f["when"])) or re.search(r"\bby 20\d\d\b", f["text"]):
            return False                # a forecast is no size of today
        said, pages = facts.sizes(f["amount"]), " ".join(s["text"] + " " + s["title"] for s in d.sources if s["n"] in f["refs"])
        return bool(said) and said[0] >= 1e6 and any(abs(x - said[0]) <= 0.01 * said[0] for x in facts.sizes(pages))
    if f["type"] == "investor_request":
        return any(s["site"].endswith(_YC) for s in d.sources if s["n"] in f["refs"])
    if f["type"] == "pricing":          # a price has a number or is none at all, and is no money that was raised
        return bool(f["name"]) and re.search(r"[$€£]\s?\d|\d\s?(?:usd|eur|dollars)\b|\bfree\b|\bopen[- ]source\b", f["amount"], re.I) is not None and not re.search(r"\b(?:million|billion)\b", f["amount"], re.I)
    return f["type"] not in ("competitor", "audience") or bool(f["name"])


def _raised(f: dict) -> dict:
    """"Fivetran has raised more than $850 million" is told of a rival and says what it raised: it counts as that."""
    if f["type"] == "competitor" and (m := re.search(r"\brais(?:ed|es)\b[^.]{0,60}?([$€£]\s?\d[\d.,]*\s?(?:billion|million|bn|m|b)\b)(?! valuation)", f["text"], re.I)):
        return f | {"type": "funded_firm", "amount": f["amount"] or m[1]}
    return f


def is_money(words: str) -> bool:
    return re.search(r"[$€£]\s?\d|\d\s?(?:million|billion|m|bn)\b", words, re.I) is not None and re.search(r"/|\b(?:per|a|each) (?:month|year|user|seat)|\bflat\b", words, re.I) is None


def _id(*parts: str) -> str:
    return hashlib.sha256("|".join(parts).casefold().encode()).hexdigest()[:16]


async def remember(d: Desk) -> None:
    """For later work on the same market. Facts of the web, and nothing that the person said."""
    if d.offline:
        return
    memory, pages = e.Memory(d.app.state.store.pool), {s["n"]: s for s in d.sources}
    for s in d.made["subjects"]:
        if s.get("market") and (new := [c for c in _mine(d, s["key"]) if not c["remembered"]]):
            await memory.keep(s["market"], new, pages)


def graph(desk: Desk):
    """The subgraph. It has no checkpointer of its own: the graph around it stores its steps as well."""
    g = StateGraph(WorkState)
    g.add_node("recall", node(desk, recall))
    g.add_node("gap_check", node(desk, gap_check, "Checking what is still missing"))
    g.add_node("lane", node(desk, lane, "Reading the web"))
    g.add_node("gather", node(desk, gather))
    g.add_node("extract", node(desk, extract, "Holding every fact against its page"), retry_policy=RetryPolicy(max_attempts=2, initial_interval=1.0, retry_on=WorkFailed))
    g.add_node("remember", node(desk, remember))
    g.add_edge(START, "recall")
    g.add_edge("recall", "gap_check")
    g.add_conditional_edges("gap_check", to_lanes, ["lane", "remember"])
    g.add_edge("lane", "gather")
    g.add_conditional_edges("gather", to_extract, ["extract", "gap_check"])
    g.add_edge("extract", "gap_check")
    g.add_edge("remember", END)
    return g.compile()


assert set(REDUCED) <= set(WorkState.__annotations__)
