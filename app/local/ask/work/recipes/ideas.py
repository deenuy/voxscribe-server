"""The best few ideas for what the person wants to build, each checked (VOX-WRK-006): who has the problem, how large the market is, who is
in it with what money, what to build first, and what would prove it wrong.

    intake -> signals -> generate -> RESEARCH (research.py) -> assess, side by side -> size -> second_look --an idea fails: the next candidate--> RESEARCH
                                                                                                 `--> rank -> report -> the person chooses (founder.py)

The points are the model's, their weights and the order are code's. The size of a market comes from a page or is not given. The part of it that can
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


_POINTS = {"demand": "demand that the sources show: 1 none, 3 some, 5 many buyers or an investor who asks for exactly this", "fit": "fit: 1 anybody could do it, 5 it needs what this builder has done for years",
           "two_weeks": "two weeks: 1 one person cannot show anything that works, 3 a narrow demo on sample data, 5 a tool that somebody can use", "room": "room: 1 a large firm gives it away, 5 nobody does this part well"}


async def generate(d) -> None:
    f, mine = d.made["frame"], d.of(SIGNALS)
    points = {k: number(1, 5, whole=True) for k in WEIGHTS}
    ask = (f"The builder: {f['who']}\nStrong at: {', '.join(f['strengths'])}\nLimits: {', '.join(f['limits']) or 'none said'}\nJobs they know from the inside:\n" + "\n".join(f"- {x}" for x in f["jobs"]) + f"\nThey ask for: {d.made['request']}\n\n"
           "Give six different ideas for a first product. Each takes one of these jobs, or two that belong together, and does the painful part of it for a buyer who has a budget. None is for consumers. None repeats a company, a product or a listed idea of the sources: a source shows that somebody needs it, or that somebody pays for it, and never what to build. "
           "For each: a name of one unusual word made of two parts, that no company you know has; one sentence that says what it does, whose first word is a verb such as \"Compares\" or \"Moves\" and never \"It\", and that names what makes it different; who pays, as a role in a kind of company; the problem in one or two sentences; the sources that show the need; one sentence that begins with \"Y Combinator asks for\" and says which request "
           "of the first source it answers, in that source's words, or nothing when it answers none; why this builder, naming what they did; the name of its market as analysts write it, two to five words; three or four firms that sell something alike, by name; words to search for numbers on the problem, three to seven; and points from 1 to 5 for " + "; ".join(_POINTS.values()) + ". Use the whole range.")
    first, others = [n for n in mine if d.sources[n - 1]["url"] == RFS], [n for n in mine if d.sources[n - 1]["url"] != RFS]
    made = await d.fill("generate", "You find product ideas that join what the market asks for with what one builder has done for years. Prefer a narrow tool that proves something over a platform, and over a wrapper around a chat model.", ask,
                        form(ideas=many(form(name=text(24), line=text(200), buyer=text(100), problem=text(320), refs=refs(len(d.sources)), asked=text(220), why_you=text(240), market=text(60), rivals=text(80), numbers=text(90), **points), 6, 6)),
                        sources=f"{d.passages(first, chars=5_000)}\n\n{d.passages(others, chars=560)}", most=3_000)
    names, ideas, read_ = set(), [], " ".join(s["text"] for s in d.sources).casefold()
    for i in made["ideas"]:
        name = re.sub(r"[^\w-]", "", i["name"].split()[0] if i["name"].split() else "")
        if name and name.casefold() not in names and i["line"]:
            names.add(name.casefold())
            score = {k: i.pop(k) for k in WEIGHTS}
            taken = name.casefold() in read_                # the name stands on a page: it belongs to somebody
            ideas.append(i | {"name": name, "line": re.sub(r"^It\s+(\w)", lambda m: m[1].upper(), i["line"]), "score": score, "points": round(sum(score[k] * w for k, w in WEIGHTS.items()) - (1 if taken else 0), 2)})
    ideas.sort(key=lambda i: -i["points"])
    d.made["ideas"], d.made["reserve"] = ideas[:d.made["wanted"]], ideas[d.made["wanted"]:]
    await _said_by_an_investor(d, first)
    d.made["subjects"] = [subject(i) for i in d.made["ideas"]]
    listed = ", ".join(f"{i['name']} {i['points']:.1f}" for i in ideas)
    d.decided(f"{len(ideas)} candidates by points: {listed}. I go on with the first {_word(d.made['wanted'])}.")
    d.note(f"These look strongest: {_and([i['name'] for i in d.made['ideas']])}. Now I look up their markets, rivals and recent funding.")


async def _said_by_an_investor(d, page: list[int]) -> None:
    """The request of an investor that an idea answers, as a claim of its own: only when that page says it."""
    from app.local.ask.work.research import (
        _id,  # lazy: research.py builds on the desk, as this does
    )
    from app.local.ask.work.schema import Claim

    rows = [{"text": i["asked"], "refs": page, "of": i["name"]} for i in d.made["ideas"] if i["asked"].startswith("Y Combinator asks") and page]
    for x in await d.backed(rows):
        c = Claim(id=_id(x["of"], "investor_request", x["text"]), type="investor_request", subject=x["of"], text=x["text"], refs=x["refs"], name="Y Combinator", as_of=d.now.date().isoformat())
        d.made.setdefault("claims", {})[c.id] = c.model_dump()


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
    firms = list(dict.fromkeys(c["name"] for c in known if c["type"] in ("competitor", "funded_firm") and c["name"]))
    made = await d.fill("assess", "You assess a product idea as a sceptical investor who has built products.",
                        f"The idea: {one['name']}. {one['line']}\nWho pays: {one['buyer']}\nThe problem: {one['problem']}\nThe builder: {one['why_you']}\nWhat was found:\n" + ("\n".join(f"- {c['text']}" for c in known) or "- nothing") + "\n\nGive from your own judgement:\n"
                        "- the share of its market that such a product could serve, in percent, usually one to five, and why; how many customers in three years, from and to; what one customer would pay in a year, in US dollars\n"
                        "- two or three risks, each one sentence\n- wrong_if: one sentence on what buyers would have to say or do that proves the idea wrong\n- build: four or five things that the product itself does after two weeks, each beginning with a verb\n"
                        "- skip: two or three things that the first version does not do, each a few words\n- show_to: two or three kinds of people to show it to\n"
                        "- alike: those of these firms whose customers could buy this product instead, or that do the same job for them, and no other: " + (", ".join(firms) or "none"),
                        form(alike=many(one_of(*(firms or ["none"])), 0, max(1, len(firms))), share_pct=number(0.5, 10), share_why=text(180), customers_low=number(1, 100_000, whole=True), customers_high=number(1, 100_000, whole=True), price=number(1, 2_000_000, whole=True),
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
        for c in [x for x in [*of["funded_firm"], *of["competitor"]] if x["name"] in a["alike"]]:       # a true sentence on a firm that does something else is no rival
            row = firms.setdefault(re.sub(r"\W", "", c["name"].casefold()), {"name": c["name"], "does": "", "money": "", "when": "", "refs": []})
            row["refs"] = list(dict.fromkeys([*row["refs"], *c["refs"]]))
            if c["type"] == "funded_firm":
                row |= {"money": c["text"], "when": c["when"]} if not row["money"] else {}
            elif not row["does"]:
                row["does"] = c["text"]
        i |= {"demand": [{"text": c["text"], "refs": c["refs"]} for c in [*of["investor_request"], *of["problem_stat"]]], "rivals_found": list(firms.values())[:5], "against": [{"text": c["text"], "refs": c["refs"]} for c in of["risk_signal"]][:2],
              "size": _market(of["market_size"], a), "leave_out": _points(a["skip"]), "build": _points(a["build"]), **{k: a[k] for k in ("share_why", "risks", "wrong_if", "show_to")}}
        if i["size"]:
            d.made["counted"] = d.made.get("counted", {}) | {"estimates": d.made.get("counted", {}).get("estimates", 0) + 3}      # the share, what can be reached, and three years


def _market(found: list[dict], a: dict) -> dict | None:
    if not found:
        return None
    best = sorted(found, key=lambda c: c["as_of"], reverse=True)[0]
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
    weak = [i for i in d.made["ideas"] if out[i["name"]]["mean"] < 3 or min(out[i["name"]]["scores"][k] for k in ("fit", "possible")) < 2]
    if weak and d.made["reserve"] and d.made["loops"] < e.CHECKLISTS.budget.second_looks:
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
                                   f"The person: {d.made['frame']['who']}\nThe ideas in their order:\n{told}\n\nGive a title of four to nine words that names the field and says how many ideas, a summary of at most 60 words without numbers that says what the ideas have in common and for whom they are, and one sentence that begins with the words \"It fits you best because\" and gives the reason that the first one comes first.",
                                   form(title=text(90), summary=text(480), first=text(240)))


async def report(d) -> None:
    ideas, words, looks = d.made["ideas"], d.made["words"], d.made["critiques"]
    out = [b.section("In short"), b.text(f"**I would start with {ideas[0]['name']}.** {words['first']}")]
    sized = [i for i in ideas if i["size"]]
    out.append(b.tiles(b.tile(str(len(ideas)), "Ideas checked", "from six candidates"), b.tile(str(sum(s["opened"] for s in d.sources)), "Pages read"),
                       *(b.tile(facts.money(i["size"]["size"]), f"Market of {i['name']}", cited(i["size"]["of"], [i["size"]["ref"]])) for i in sized[:2])))
    out += [b.section("Side by side"), b.table(["", *(i["name"] for i in ideas)], [
        ["What it does", *(i["line"] for i in ideas)], ["Who pays", *(i["buyer"] for i in ideas)],
        *([label, *(f"{i['score'][k]} of 5" for i in ideas)] for k, label in SCORES.items()), ["**Points**", *(f"**{i['points']:.1f}**" for i in ideas)], ["Second look", *(f"{looks[i['name']]['mean']} of 5" for i in ideas)],
        ["Market", *(f"{facts.money(i['size']['size'])} [{i['size']['ref']}]" if i["size"] else "no figure found" for i in ideas)]]),
        b.text("Points are my own judgement: demand and fit count 30 percent each, the two-week build 25, room beside rivals 15. The second look is a judge with other instructions, who sees only what was found.")]
    if len(sized) > 1:
        out.append(b.chart("What each could reach", "$ million", [i["name"] for i in sized], [("Part that can be served (estimate)", [round(i["size"]["reach"] / 1e6, 1) for i in sized])], "My estimate: the market a page names, times the share I assume."))
    for n, i in enumerate(ideas, 1):
        out += one(i, f"{n}. {i['name']}", shorter=False)
    out += [b.section("How we go on"), b.text("Two weeks from here, when you choose one today. What is mine can be ready within the hour; the days are for you to read and decide."), b.table(["What", "Whose", "When"], e.cadence()),
            b.section("Why I looked things up"), b.text(f"I look something up only when the checklist asks for it and it is missing or too old: {len(d.made.get('searched', []))} searches in {d.made.get('rounds', 0)} rounds.", b.bullets(d.made.get("log", []))),
            b.table(["Idea", "What had to be proven", "Known then", "What I searched for"], d.made.get("looked", []), tabs=0),
            b.text("A statement is on this page only when the page it cites says it, and a number only when it stands there. Names of ideas are working titles: check that they are free.")]
    for line in critic.below(d):
        d.caveat(line)
    page = {"id": str(uuid.uuid4()), "kind": "ideas", "title": words["title"] or f"{len(ideas)} ideas in {d.made['frame']['field']}", "summary": words["summary"], "blocks": out, "sources": d.shown_sources(b.used_sources(out)), "checks": d.checks(),
            "data": {"ideas": ideas, "frame": d.made["frame"], "sources": d.sources, "claims": d.made.get("claims", {}), "assessed": d.made["assessed"]}}
    d.made["pages"], d.made["origin"], d.made["ending"] = [page], page["id"], ending(d)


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
    return b.table(["Company", "What a page says of it", "Money raised"], [[r["name"], cited(r["does"], r["refs"]) if r["does"] else "", cited(r["money"], r["refs"]) if r["money"] else "not found"] for r in rows])


def market_blocks(size: dict | None, i: dict) -> list[dict]:
    if not size:
        return [b.note("No size that I can cite", "No page that I could open states the size of this market, so I give none.", "warn")]
    return [b.tiles(b.tile(facts.money(size["size"]), f"The whole market, {size['year']}", cited(size["of"], [size["ref"]])), b.tile(facts.money(size["reach"]), "The part it could serve", i["share_why"], estimate=True),
                    b.tile(f"{facts.money(size['ours'][0])} to {facts.money(size['ours'][1])}", "A year, after three years", "customers and price are assumed", estimate=True)),
            b.text(f"The sum: {size['sum']}. Share, customers and price are my assumptions.")]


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
