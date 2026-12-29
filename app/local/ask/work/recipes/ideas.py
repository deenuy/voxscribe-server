"""The best few ideas for what the person wants to build, each checked (VOX-WRK-006): who has the problem, how large the market is, who is
in it with what money, what to build first, and what would prove it wrong.

    intake -> signals -> generate -> compare -> RESEARCH (research.py) -> assess, side by side -> size -> second_look --an idea fails: the next candidate--> RESEARCH
                                                                                                 `--> rank -> report -> the person chooses (founder.py)

Which idea is better at what is the model's judgement, made by comparing them; the points, their weights and the order are code's. The size of a market comes from a page or is not given. The part of it that can
be reached is an estimate that says so, with its sum.
"""
from __future__ import annotations

import re
import uuid

from app.local.ask import cards
from app.local.ask.tools.base import Unavailable
from app.local.ask.work import blocks as b
from app.local.ask.work import critic, facts
from app.local.ask.work import evidence as e
from app.local.ask.work.desk import cited
from app.local.ask.work.forms import form, many, number, one_of, refs, text
from app.local.ask.work.schema import Market
from app.local.graph_library import Command, Send

WEIGHTS = {"demand": 0.3, "fit": 0.3, "two_weeks": 0.25, "room": 0.15}
SCORES = {"demand": "Demand", "fit": "Fits you", "two_weeks": "Two-week build", "room": "Room beside rivals"}
_COUNT = {"two": 2, "2": 2, "three": 3, "3": 3, "four": 4, "4": 4}
RFS = "https://www.ycombinator.com/rfs"        # what one investor asks founders to build, in its own words
SIGNALS = "signals"


def count(request: str) -> int:
    found = re.search(r"\b(two|three|four|2|3|4)\b(?=[^.?!]{0,60}\b(?:ideas?|products?|wedges?|startups?|options?)\b)", request, re.I)
    return _COUNT[found[1].lower()] if found else 3


async def intake(d) -> None:
    said, request = d.made["about"] or d.made["request"], d.made["request"]
    d.made["frame"] = await d.fill("frame", "You prepare research for somebody who wants to build a product. Take only what they say about themselves.",
                                   f"What they told:\n{said}\n\nWhat they ask for:\n{request}\n\nThe year is {d.now.year}. Give: who they are, in one sentence; their field in two to six words as a market is named; what they are strong at; their limits; "
                                   "six jobs that people with exactly this background have done many times and that are slow, risky or badly paid for by their companies, each in five to twelve words and as concrete as somebody says it at work, "
                                   "such as \"moving old stored procedures to the cloud without changing results\"; and two web searches of four to eight words with the year: one for recent funding of startups in this field, one for what buyers in it struggle with. No name of a person or an employer in a search.",
                                   form(who=text(200), field=text(60), strengths=many(text(80), 2, 5), limits=many(text(100), 0, 3), jobs=many(text(110), 6, 6), funding=text(90), problems=text(90)), most=900)
    d.made["wanted"], d.made["rigor"], d.made["loops"] = count(request), e.rigor_of(f"{request} {said}"), 0
    d.decided(f"You asked for {'checked numbers' if d.made['rigor'] == e.INVESTOR else 'a plan'}, so I hold this to the {'investor' if d.made['rigor'] == e.INVESTOR else 'plan'} level of checklist {e.CHECKLISTS.version}: {len(e.requirements(d.made['rigor']))} things to prove for each idea.")


async def signals(d) -> None:
    f = d.made["frame"]
    await d.open(RFS, "Requests for Startups, Y Combinator", SIGNALS, most=6_000)
    for words in (f["funding"], f["problems"], *(f"{job} problems cost {d.now.year}" for job in f["jobs"][:3])):
        try:
            await d.look(words, SIGNALS)
        except Unavailable:
            d.caveat("One of the searches did not work, so something may be missing.")
    d.note(f"I've read {sum(s['opened'] for s in d.sources)} pages on what investors ask for, where money goes and what people struggle with. Next I'll narrow it to {_word(d.made['wanted'])} ideas and size the market for each.")


_BEST_FIRST = {"demand": "demand: for which do the sources show the most buyers who have the problem and pay for it", "fit": "fit: which needs most what this builder has done for years, and which could anybody do",
               "two_weeks": "two_weeks: which can one person show working in two weeks, with sample data", "room": "room: where does no known firm do this part well"}


async def generate(d) -> None:
    """One idea for each job that the person knows. What an investor asks for comes in later: a model that reads a list of wishes copies it."""
    f, mine = d.made["frame"], d.of(SIGNALS)
    others = [n for n in mine if d.sources[n - 1]["url"] != RFS]
    jobs = "\n".join(f"{n}. {x}" for n, x in enumerate(f["jobs"], 1))
    ask = (f"The builder: {f['who']}\nStrong at: {', '.join(f['strengths'])}\nLimits: {', '.join(f['limits']) or 'none said'}\nThey ask for: {d.made['request']}\nJobs they know from the inside:\n{jobs}\n\n"
           "Give six ideas for a first product, one for each job, in the order of the jobs. Each does the painful part of its job for a team that has this job and a budget. None is for consumers, and none leaves the job for another field. A source shows what people struggle with or pay for, and never what to build. "
           "For each: the number of its job; a name of one unusual word made of two parts, that no company you know has; one sentence that says what it does, whose first word is a verb such as \"Compares\" or \"Moves\" and never \"It\" or the name, and that says what goes in and what comes out; who pays, as a role in a kind of company; the problem in one or two sentences; "
           "the sources that show the need; the kind of software it is as analysts name it, two to four words, such as \"data observability\"; "
           "three firms that sell something for the same job, by name; and words to search for numbers on the problem, three to seven.")
    made = await d.fill("generate", "You find product ideas inside the work that one builder has done for years. Prefer a narrow tool that proves something over a platform, and over a wrapper around a chat model.", ask,
                        form(ideas=many(form(job=number(1, 6, whole=True), name=text(24), line=text(200), buyer=text(100), problem=text(320), refs=refs(len(d.sources)), market=text(50), rivals=many(text(40), 3, 3), numbers=text(90)), 6, 6)),
                        sources=d.passages(others, chars=560), most=3_000)
    names, ideas, read_ = set(), [], " ".join(s["text"] for s in d.sources).casefold()
    for i in made["ideas"]:
        name = re.sub(r"[^\w-]", "", i["name"].split()[0] if i["name"].split() else "")
        if name and name.casefold() not in names and i["line"]:
            names.add(name.casefold())
            ideas.append(i | {"name": name, "line": _upper(re.sub(rf"^(?:{re.escape(i['name'])}|{re.escape(name)}|It)\s+(?=\w)", "", i["line"])), "job": (job := f["jobs"][i["job"] - 1]), "why_you": f"People with your background know this job from the inside: {_lower_first(job)}.", "taken": name.casefold() in read_})
    d.made["ideas"] = ideas


async def compare(d) -> None:
    """The six are put in order for each question, because a model that gives points gives every idea a five. Points and sum are made by code from the places."""
    ideas = d.made["ideas"]
    names = [i["name"] for i in ideas]
    told = "\n".join(f"- {i['name']}: {i['line']} Who pays: {i['buyer']} The problem: {i['problem']} It comes from this job: {i['job']}. Known firms: {', '.join(i['rivals'])}" for i in ideas)
    made = await d.fill("compare", "You compare product ideas for a sceptical investor. You decide between them: no two are equal.",
                        f"The builder: {d.made['frame']['who']}\n\nThe ideas:\n{told}\n\nFor each question put all {len(names)} names in order, the best first and each name once:\n" + "\n".join(f"- {q}" for q in _BEST_FIRST.values()),
                        form(**{k: many(one_of(*names), len(names), len(names)) for k in WEIGHTS}), most=700)
    for i in ideas:
        i["place"] = {k: 1 + [*dict.fromkeys([*made[k], *names])].index(i["name"]) for k in WEIGHTS}
        i["points"] = round(sum((5 - 4 * (i["place"][k] - 1) / max(1, len(names) - 1)) * w for k, w in WEIGHTS.items()) - (1 if i.pop("taken") else 0), 2)      # a name that stands on a page belongs to somebody
    ideas.sort(key=lambda i: -i["points"])
    d.made["ideas"], d.made["reserve"] = ideas[:d.made["wanted"]], ideas[d.made["wanted"]:]
    await _said_by_an_investor(d)
    d.made["subjects"] = [subject(i) for i in d.made["ideas"]]
    listed = ", ".join(f"{i['name']} {i['points']:.1f}" for i in ideas)
    d.decided(f"I compared {len(ideas)} candidates, one for each of six jobs that you know: {listed}. I go on with the first {_word(d.made['wanted'])}.")
    d.note(f"These look strongest: {_and([i['name'] for i in d.made['ideas']])}. Now I look up their markets, rivals and recent funding.")


async def _said_by_an_investor(d) -> None:
    """The request of an investor that an idea answers, as a claim of its own: only when that page says it."""
    from app.local.ask.work.research import (
        _id,  # lazy: research.py builds on the desk, as this does
    )
    from app.local.ask.work.schema import Claim

    page, ideas = [s["n"] for s in d.sources if s["url"] == RFS and s["text"]], d.made["ideas"]
    if not page:
        return
    made = await d.fill("asked_for", "You match product ideas with what an investor asks founders to build. You are strict: a request on another subject is no match, and most ideas have none.",
                        "The ideas:\n" + "\n".join(f"- {i['name']}: {i['line']} Who pays: {i['buyer']}" for i in ideas) + "\n\nWhich of them does exactly what a request on this page asks for? For each such idea its name and one sentence that begins with \"Y Combinator asks for\" and says the request in the page's words. Give nothing for an idea that has no match.",
                        form(matches=many(form(idea=one_of(*(i["name"] for i in ideas)), asks=text(220)), 0, len(ideas))), sources=d.passages(page, chars=5_000), most=400)
    for x in await d.backed([{"text": m["asks"], "refs": page, "of": m["idea"]} for m in made["matches"] if m["asks"].startswith("Y Combinator asks")]):
        c = Claim(id=_id(x["of"], "investor_request", x["text"]), type="investor_request", subject=x["of"], text=x["text"], refs=x["refs"], name="Y Combinator", as_of=d.now.date().isoformat())
        d.made.setdefault("claims", {})[c.id] = c.model_dump()


def _lower_first(words: str) -> str:
    words = words.strip().rstrip(".")
    return words if words[:2].isupper() else words[:1].lower() + words[1:]


def _upper(line: str) -> str:
    return line[:1].upper() + line[1:]


def subject(i: dict) -> dict:
    return {"key": i["name"], "about": f"{i['name']}: {i['line']} Who pays: {i['buyer']} The problem: {i['problem']}", "market": i["market"], "rivals": i["rivals"], "numbers": i["numbers"]}


def to_assess(state: dict) -> list[Send]:
    keep = {k: state[k] for k in ("claims", "sources", "about", "rigor") if k in state}
    ideas = state["ideas"] if state.get("begin") in (None, "ideas") and not state.get("idea") else [state["idea"]]
    return [Send("assess", {**keep, "one": i}) for i in ideas if i["name"] not in (state.get("assessed") or {})] or [Send("assess", {**keep, "one": None})]


async def assess(d, *, one: dict | None) -> None:
    """What nobody can look up: shares, customers, price, risks, what to build. Assumptions, and called so."""
    if one is None:
        return
    known = [c for c in d.made.get("claims", {}).values() if c["subject"] == one["name"]]
    made = await d.fill("assess", "You assess a product idea as a sceptical investor who has built products.",
                        f"The idea: {one['name']}. {one['line']}\nWho pays: {one['buyer']}\nThe problem: {one['problem']}\nThe builder: {one['why_you']}\nWhat was found:\n" + ("\n".join(f"- {c['text']}" for c in known) or "- nothing") + "\n\nGive from your own judgement:\n"
                        "- the share of its market that such a product could serve, in percent, usually one to five, and why; how many customers in three years, from and to; what one customer would pay in a year, in US dollars\n"
                        "- two or three risks, each one sentence\n- wrong_if: one sentence on what buyers would have to say or do that proves the idea wrong\n- build: four or five things that the product itself does after two weeks, each beginning with a verb\n"
                        "- skip: two or three things that the first version does not do, each a few words\n- show_to: two or three kinds of people to show it to",
                        form(share_pct=number(0.5, 10), share_why=text(180), customers_low=number(1, 100_000, whole=True), customers_high=number(1, 100_000, whole=True), price=number(1, 2_000_000, whole=True),
                             risks=many(text(180), 2, 3), wrong_if=text(220), build=many(text(140), 4, 5), skip=many(text(120), 2, 3), show_to=many(text(120), 2, 3)), most=1_100)
    d.made.setdefault("assessed", {})[one["name"]] = made


async def size(d) -> None:
    """By code: what was found on each idea put together, and the sum of its market."""
    for i in [*d.made.get("ideas", []), *([d.made["idea"]] if d.made.get("idea") else [])]:
        a = d.made["assessed"].get(i["name"])
        if a is None or "size" in i:
            continue
        mine = [c for c in d.made.get("claims", {}).values() if c["subject"] == i["name"]]
        of = {t: [c for c in mine if c["type"] == t] for t in e.TYPES}
        firms: dict[str, dict] = {}
        i["markets_told"] = sorted({facts.sizes(c["amount"])[0] for c in of["market_size"]})
        for c in [*sorted(of["funded_firm"], key=lambda c: (c.get("dated", True), c["as_of"]), reverse=True), *of["competitor"]]:        # the last round of each
            row = firms.setdefault(re.sub(r"\W", "", c["name"].casefold()), {"name": c["name"], "does": "", "money": "", "when": "", "refs": [], "money_refs": []})
            if c["type"] == "funded_firm":
                row |= {"money": c["text"], "when": c["when"], "money_refs": c["refs"]} if not row["money"] else {}
            elif not row["does"]:
                row |= {"does": c["text"], "refs": c["refs"]}
        i |= {"demand": [{"text": c["text"], "refs": c["refs"]} for c in [*of["investor_request"], *of["problem_stat"]]], "rivals_found": list(firms.values())[:5], "against": [{"text": c["text"], "refs": c["refs"]} for c in of["risk_signal"]][:2],
              "size": _market(of["market_size"], a), "leave_out": _points(a["skip"]), "build": _points(a["build"]), **{k: a[k] for k in ("share_why", "risks", "wrong_if", "show_to")}}


def _market(found: list[dict], a: dict) -> dict | None:
    if not found:
        return None
    # Of the newest year the smallest: reports on one market differ by half, and a small one that holds is worth more than a large one that does not.
    newest = max(c["when"] or c["as_of"][:4] for c in found)
    best = min((c for c in found if (c["when"] or c["as_of"][:4]) == newest), key=lambda c: facts.sizes(c["amount"])[0])
    return Market(**facts.market(facts.sizes(best["amount"])[0], a["share_pct"], (a["customers_low"], a["customers_high"]), a["price"]), year=(re.findall(r"20\d\d", best["when"]) or [best["as_of"][:4]])[0], of=best["text"], ref=best["refs"][0]).model_dump()


def _points(rows: list[str]) -> list[str]:
    """Without the name of a field that slipped in among them."""
    return [x for x in rows if len(x.split()) > 1]


async def second_look(d):
    """Each idea is judged once. One that does not fit the person, or cannot be built, makes room for the next candidate, once."""
    bar, out = e.CHECKLISTS.rigor[d.made["rigor"]].bar, d.made.setdefault("critiques", {})
    for i in d.made["ideas"]:
        if i["name"] not in out:
            shown = f"The person: {d.made['frame']['who']} Strong at: {', '.join(d.made['frame']['strengths'])}\nThe idea: {i['name']}. {i['line']} Who pays: {i['buyer']} Built first: {'; '.join(i['build'])}\nFacts: " + (" ".join(x["text"] for x in i["demand"]) or "none") + "\nFirms: " + (", ".join(r["name"] for r in i["rivals_found"]) or "none found")
            out[i["name"]] = (await critic.judge(d, i["name"], critic.IDEA, shown, bar)).model_dump()
    budget = e.CHECKLISTS.budget
    weak = [i for i in d.made["ideas"] if out[i["name"]]["mean"] < budget.weak_below or min(out[i["name"]]["scores"][k] for k in ("fit", "possible")) < budget.never_below]
    if weak and d.made["reserve"] and d.made["loops"] < budget.second_looks:
        gone, new = min(weak, key=lambda i: out[i["name"]]["mean"]), d.made["reserve"].pop(0)
        d.made["ideas"] = [new if i["name"] == gone["name"] else i for i in d.made["ideas"]]
        d.made["loops"] += 1
        d.made["subjects"] = [subject(new)]
        d.decided(f"Second look: {gone['name']} got {out[gone['name']]['mean']} of 5 ({out[gone['name']]['words']}) so {new['name']} takes its place.")
        out.pop(gone["name"])
        d.note(f"{gone['name']} did not hold up in my second look, so I check {new['name']} instead.")
        return lambda changed: Command(update=changed, goto="research")
    d.decided("Second look: " + ", ".join(f"{i['name']} {out[i['name']]['mean']} of 5" for i in d.made["ideas"]) + f". The bar is {bar}.")
    return lambda changed: Command(update=changed, goto="rank")


async def rank(d) -> None:
    """By the points, by how much of each was backed, and by the second look."""
    looks = d.made["critiques"]
    d.made["ideas"] = ideas = sorted(d.made["ideas"], key=lambda i: -(i["points"] + 0.1 * min(len(i["demand"]), 4) + (0.1 if i["size"] else 0) + 0.3 * (looks[i["name"]]["mean"] - 3)))
    told = "\n".join(f"{n}. {i['name']}: {i['line']} Buyer: {i['buyer']}. Why them: {i['why_you']}" for n, i in enumerate(ideas, 1))
    d.made["words"] = await d.fill("rank", "You write the opening of a report for the person who asked for it. Speak to them as \"you\".",
                                   f"The person: {d.made['frame']['who']}\nThe ideas in their order:\n{told}\n\nGive a title of four to nine words that names the field and says how many ideas, a summary of at most 60 words without numbers that says what the ideas have in common and for whom they are, and nothing else.",
                                   form(title=text(90), summary=text(480)))
    d.made["words"]["first"] = _why_first(ideas[0])


def _why_first(i: dict) -> str:
    """From the places, so that the reason is the one that counted."""
    label = {"demand": "for the demand that the sources show", "fit": "for how much it needs what you have done", "two_weeks": "for what two weeks allow", "room": "for the room beside its rivals"}
    best = sorted(i["place"], key=lambda k: (i["place"][k], -WEIGHTS[k]))[:2] if i.get("place") else []
    came = [f"{_nth(i['place'][k])} {label[k]}" for k in best]
    return f"It came {_and(came)}, among all candidates." if came else ""


async def report(d) -> None:
    ideas, words, looks = d.made["ideas"], d.made["words"], d.made["critiques"]
    out = [b.section("In short"), b.text(f"**I would start with {ideas[0]['name']}.** {words['first']}")]
    sized, six = [i for i in ideas if i["size"]], len(ideas) + len(d.made["reserve"]) + d.made["loops"]
    out.append(b.tiles(b.tile(str(len(ideas)), "Ideas checked", f"from {six} candidates, one for each of your jobs"), b.tile(str(sum(s["opened"] for s in d.sources)), "Pages read"),
                       *(b.tile(facts.money(i["size"]["size"]), f"Market of {i['name']}", cited(i["size"]["of"], [i["size"]["ref"]])) for i in sized[:2])))
    out += [b.section("Side by side"), b.table(["", *(i["name"] for i in ideas)], [
        ["What it does", *(i["line"] for i in ideas)], ["Who pays", *(i["buyer"] for i in ideas)],
        *([label, *(f"{_nth(i['place'][k])} of {six}" for i in ideas)] for k, label in SCORES.items()), ["**Points**", *(f"**{i['points']:.1f}**" for i in ideas)], ["Second look", *(f"{looks[i['name']]['mean']} of 5" for i in ideas)],
        ["Market", *(f"{facts.money(i['size']['size'])} [{i['size']['ref']}]" if i["size"] else "no figure found" for i in ideas)]]),
        b.text("The places are my own judgement: I put all candidates in order for each question. In the points, from 1 to 5, demand and fit count 30 percent each, the two-week build 25, room beside rivals 15. The second look is a judge with other instructions, who sees only what was found.")]
    if len(sized) > 1:
        out.append(b.chart("What each could reach", "$ million", [i["name"] for i in sized], [("Part that can be served (estimate)", [round(i["size"]["reach"] / 1e6, 1) for i in sized])], "My estimate: the market a page names, times the share I assume."))
    for n, i in enumerate(ideas, 1):
        out += one(i, f"{n}. {i['name']}", shorter=False)
    out += [b.section("How we go on"), b.text("Two weeks from here, when you choose one today. What is mine can be ready within the hour; the days are for you to read and decide."), b.table(["What", "Whose", "When"], e.cadence()),
            b.section("Why I looked things up"), b.text(f"I look something up only when the checklist asks for it and it is missing or too old: {len(d.made.get('searched', []))} searches in {d.made.get('rounds', 0)} rounds.", b.bullets(d.made.get("log", []))),
            b.table(["Idea", "What had to be proven", "At first", "Searches", "In the end"], _looked(d), tabs=0),
            b.text("A statement is on this page only when the page it cites says it, and a number only when it stands there. Names of ideas are working titles: check that they are free.")]
    for line in critic.below(d):
        d.caveat(line)
    page = {"id": str(uuid.uuid4()), "kind": "ideas", "title": words["title"] or f"{len(ideas)} ideas in {d.made['frame']['field']}", "summary": words["summary"], "blocks": out, "sources": d.shown_sources(b.used_sources(out)), "checks": d.checks() | {"estimates": b.estimates(out)},
            "data": {"ideas": ideas, "frame": d.made["frame"], "sources": d.sources, "claims": d.made.get("claims", {}), "assessed": d.made["assessed"]}}
    d.made["pages"], d.made["origin"], d.made["ending"] = [page], page["id"], ending(d)


def _looked(d) -> list[list[str]]:
    """One row for each thing that had to be proven, and not one for each search."""
    sources, needed = {s["n"] for s in d.sources}, e.requirements(d.made["rigor"])
    rows: dict[tuple[str, str], list] = {}
    for subject_, what, known, _words in d.made.get("looked", []):
        rows.setdefault((subject_, what), [known, 0])[1] += 1
    names = [i["name"] for i in d.made["ideas"]]
    still = {(s, g.need.what[:1].upper() + g.need.what[1:]): g.reason for s in names for g in e.gaps(needed, [c for c in d.made.get("claims", {}).values() if c["subject"] == s], sources, d.now.date())}
    return [[s, what.split(",")[0], known, "one" if n == 1 else f"{n} rounds", still.get((s, what), "proven")] for (s, what), (known, n) in rows.items() if s in names]


def _nth(n: int) -> str:
    return f"{n}{'st' if n == 1 else 'nd' if n == 2 else 'rd' if n == 3 else 'th'}"


def one(i: dict, title: str, *, shorter: bool) -> list[dict]:
    """What was found on one idea."""
    size = i.get("size")
    out = [b.section(title), b.text(f"**{i['line']}** Who pays: {i['buyer'].rstrip('.')}.", i["why_you"])]
    if i["demand"]:
        out += [b.sub("The problem is real"), b.text(b.bullets([cited(x["text"], x["refs"]) for x in i["demand"]]))]
    else:
        out.append(b.note("No page backs the demand yet", "I found nothing that I could cite for it. Talk to five buyers before you build.", "warn"))
    out.append(b.sub("The market"))
    out += market_blocks(size, i)
    out.append(b.sub("Who is there already"))
    out.append(rivals_table(i["rivals_found"]) if i["rivals_found"]
               else b.text("I found no company that a page names for exactly this. That can mean room, or that nobody buys it."))
    if not shorter:
        out += [b.sub("Two weeks, one person"), b.lists(("Build", "plus", i["build"]), ("Leave out", "minus", i["leave_out"])), b.fact_rows(("Risks", b.bullets([*(cited(x["text"], x["refs"]) for x in i.get("against", [])), *i["risks"]])), ("It is wrong if", i["wrong_if"]), ("Show it to", b.bullets(i["show_to"])))]
    return out


def rivals_table(rows: list[dict]) -> dict:
    return b.table(["Company", "What a page says of it", "Money raised"], [[r["name"], cited(r["does"], r["refs"]) if r["does"] else "", cited(r["money"], r.get("money_refs") or r["refs"]) if r["money"] else "not found"] for r in rows])


def market_blocks(size: dict | None, i: dict) -> list[dict]:
    if not size:
        return [b.note("No size that I can cite", "No page that I could open states the size of this market, so I give none.", "warn")]
    return [b.tiles(b.tile(facts.money(size["size"]), f"The whole market, {size['year']}", cited(size["of"], [size["ref"]])), b.tile(facts.money(size["reach"]), "The part it could serve", i["share_why"], estimate=True),
                    b.tile(f"{facts.money(size['ours'][0])} to {facts.money(size['ours'][1])}", "A year, after three years", "customers and price are assumed", estimate=True)),
            b.text(f"The sum: {size['sum']}. Share, customers and price are my assumptions." + _spread(i))]


def _spread(i: dict) -> str:
    told = i.get("markets_told") or []
    return f" Reports name {facts.money(told[0])} to {facts.money(told[-1])} for this market; I took the smallest of the newest year." if len(told) > 1 else ""


def ending(d) -> dict:
    ideas, words, checks = d.made["ideas"], d.made["words"], d.checks()
    lines = b.bullets([f"**{i['name']}** {_lower(i['line'], i['name'])}" for i in ideas])
    honest = "The market sizes come from public pages. What each idea could reach is my own estimate, with the sum on the page." if any(i["size"] for i in ideas) else "I found no market size that I could cite, so I give none."
    shut = sum(not s["opened"] for s in d.sources)
    more = f" {shut} pages were closed to me or did not open, and the report says which." if shut else ""
    told = (f"Your report is ready. I read {sum(s['opened'] for s in d.sources)} pages, and {checks['backed']} statements are backed by the page they cite.\n\n{lines}\n\n"
            f"I would start with {ideas[0]['name']}. {words['first']} {honest}{more}")
    # The work waits at this question (founder.py). What an option does is read from the row of the card.
    return {"text": told, "card": cards.make("Which one should I write the requirements and a clickable prototype for first?", [(i["name"], {"kind": "work", "resume": d.work.id, "answer": {"pick": n}}) for n, i in enumerate(ideas)])}


def _lower(line: str, name: str) -> str:
    """"Kept moves old jobs" after its own name in bold: the name is not said twice."""
    line = re.sub(rf"^(?:{re.escape(name)}|It)\s+(?:is\s+)?", "", line).strip()
    return line[:1].lower() + line[1:] if not line[:2].isupper() else line


def _word(n: int) -> str:
    return {2: "two", 3: "three", 4: "four"}.get(n, str(n))


def _and(names: list[str]) -> str:
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"
