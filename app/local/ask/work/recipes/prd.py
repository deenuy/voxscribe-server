"""What a product has to do, for whoever builds it, and a clickable prototype of its screens (VOX-WRK-007).

    why -> people -> goals -> stories --second look, once more when it is weak--> parts -> build -> plan --second look--> launch -> risks -> page
                                                                                      -> screen_map --Send, one for each screen--> draw -> prototype

Each step is one form. Code gives the stories their numbers, takes care that every story belongs to a person that is named, that the plan has all its
days and that every button of the prototype leads to a screen that is there. The screens are fields that the app draws, never code of a model.
"""
from __future__ import annotations

import re
import uuid
from itertools import pairwise

from app.local.ask import cards
from app.local.ask.work import blocks as b
from app.local.ask.work import critic, facts
from app.local.ask.work import evidence as e
from app.local.ask.work.desk import WorkFailed, cited
from app.local.ask.work.forms import form, many, one_of, text
from app.local.ask.work.recipes import ideas
from app.local.graph_library import Send

DAYS = 14
SCREENS = 6
_TOLD = "You write product requirements that one person can build from in two weeks. Every sentence says something that can be checked. "


def about(d) -> str:
    i = d.made["idea"]
    lines = [f"The product: {i['name']}. {i['line']}", f"Who pays: {i['buyer']}", f"The problem: {i['problem']}"]
    lines += [f"Known: {x['text']}" for x in i.get("demand", [])[:3]]
    lines += [f"Built first: {'; '.join(i['build'])}" if i.get("build") else "", f"Left out: {'; '.join(i['leave_out'])}" if i.get("leave_out") else ""]
    if people_ := d.made.get("people"):
        lines.append("Who uses it: " + "; ".join(f"{p['name']} ({p['job']})" for p in people_))
    if stories_ := d.made.get("stories"):
        lines.append("Stories: " + " | ".join(f"{s['id']} {s['priority']}: {s['story']}" for s in stories_ if s["priority"] in ("must", "should")))
    if d.made.get("about"):
        lines.append(f"The builder, in their own words: {d.made['about'][:700]}")
    if d.made.get("change"):
        lines.append(f"The builder read the first version and wants this changed, and nothing else: {d.made['change']}")
    if d.made.get("advice"):
        lines.append(f"A second look at your last draft said: {d.made['advice']} Do it better this time.")
    return "\n".join(x for x in lines if x)


async def _fill(d, name: str, ask: str, shape: dict, *, told: str = "", most: int = 1_400) -> dict:
    return await d.fill(name, _TOLD + told, f"{about(d)}\n\n{ask}", shape, most=most)


async def brief(d) -> None:
    before = "\n".join(f"{p['title']}: {p['summary']}" for p in d.made.get("before", []))
    made = await d.fill("brief", _TOLD, f"{'Earlier in this conversation:' + chr(10) + before + chr(10) + chr(10) if before else ''}What they ask for:\n{d.made['request']}\n\nAbout them:\n{d.made['about']}\n\n"
                        "Say what the product is: its name, the one they gave or an invented one of one word; one sentence that says what it does; who pays; the problem in one or two sentences without numbers; why this builder; the kind of software or service it is as analysts name it, two to four words; three or four firms that sell something alike; and words to search for numbers on the problem.",
                        form(name=text(40), line=text(220), buyer=text(100), problem=text(320), why_you=text(240), market=text(60), rivals=many(text(40), 3, 4), numbers=text(90)))
    if not made["line"]:
        raise WorkFailed("I could not tell from this what the product is. Say in a sentence what it does and for whom.")
    d.made["idea"], d.made["rigor"], d.made["subjects"] = made, e.INVESTOR, [ideas.subject(made)]
    d.decided(f"No report stands behind {made['name']}, so I look up its market and rivals first.")


async def why(d) -> None:
    d.made["why"] = await _fill(d, "why", "Write: a line under the title that says what it is and for whom, at most 25 words; the summary, 50 to 80 words; why it is needed now, 50 to 80 words, without a number that is not above; "
                                "why it fits this builder, one or two sentences; the one thing that nobody else does as well, at most 15 words; and the first command or button that shows its worth, at most 8 words.",
                                form(under=text(220), summary=text(620), need=text(620), fit=text(300), edge=text(140), first=text(70)))


async def people(d) -> None:
    made = await _fill(d, "people", "Name three or four kinds of people who use it or decide on it. For each: a role of two to four words, where they work and what they own, the one job they want done, and what goes wrong for them today.",
                       form(people=many(form(name=text(50), where=text(180), job=text(180), pain=text(180)), 3, 4)), most=900)
    d.made["people"] = made["people"]


async def goals(d) -> None:
    d.made["goals"] = await _fill(d, "goals", "Give four goals for the first version, four things that are not goals, and six measures: two of the main use, one of quality, one of speed, one of privacy, one of the launch. Each has a target with a number and its unit, such as \"under 5 minutes\" or \"95 percent\", and how it is measured.",
                                  form(goals=many(text(200), 4, 4), not_goals=many(text(200), 4, 4), measures=many(form(kind=one_of("Main use", "Quality", "Speed", "Privacy", "Launch"), what=text(120), target=text(80), how=text(160)), 5, 6)), most=1_500)


async def stories(d) -> None:
    d.made.pop("stories", None) if not d.made.get("advice") else None
    names = [p["name"] for p in d.made["people"]]
    made = await _fill(d, "stories", "Write eleven user stories: seven that the first version must have, two that it should have, one that it could have later and one that it will not have. Each says what the person does and why, begins with a verb and never with \"The system\", "
                       "such as \"Connects the warehouse with a key, so that the first scan runs the same day\". The acceptance says what is seen when it works, with a number or a clear yes or no. Together the seven cover the whole way from the first start to the result.",
                       form(stories=many(form(who=one_of(*names), story=text(260), acceptance=text(260), priority=one_of("must", "should", "could", "wont")), 10, 12)), most=2_200)
    order = {"must": 0, "should": 1, "could": 2, "wont": 3}
    d.made["stories"] = [s | {"id": f"US-{n:02d}"} for n, s in enumerate(sorted((s for s in made["stories"] if s["story"]), key=lambda s: order[s["priority"]]), 1)]
    d.note(f"The {len(d.made['stories'])} user stories stand, {sum(s['priority'] == 'must' for s in d.made['stories'])} of them for the first version.")


async def parts(d) -> None:
    made = await _fill(d, "parts", "Split the product into five or six parts that are built. Research, the market and the launch are none. For each: a name of two to four words, what it does in the first version in one to three sentences, and what waits for later.",
                       form(parts=many(form(name=text(50), first=text(360), later=text(200)), 5, 6)), most=1_500)
    d.made["parts"] = made["parts"]


async def build(d) -> None:
    ids = [f"n{k}" for k in range(1, 9)]
    d.made["build"] = await _fill(d, "build", f"Design the simplest thing that works for one builder. Give: one or two sentences on the shape of it; six to eight boxes of its picture in the order that work flows, with the ids {', '.join(ids)}, a title of one to three words, a few words on what it is, "
                                  "and its kind (person, step, store, gate for a decision); the arrows between them with one or two words; five to eight tables of the database with their columns and what they are for; six to eight rows of the stack that a senior engineer would ship, among them the language, the framework, the database, how work runs in the background, tests, and how it is deployed; "
                                  "six to eight routes of its interface; and four or five rules for security and privacy.",
                                  form(shape=text(400), boxes=many(form(id=one_of(*ids), title=text(36), what=text(60), kind=one_of("person", "step", "store", "gate")), 6, 8),
                                       arrows=many(form(**{"from": one_of(*ids), "to": one_of(*ids), "label": text(24)}), 5, 10), tables=many(form(name=text(40), columns=text(200), why=text(140)), 5, 8),
                                       stack=many(form(area=text(40), choice=text(160)), 5, 8), routes=many(form(method=one_of("GET", "POST", "PUT", "PATCH", "DELETE"), path=text(80), what=text(120)), 5, 8), safety=many(text(200), 4, 5)), most=3_000)


async def plan(d) -> None:
    made = await _fill(d, "plan", f"Plan {DAYS} days for one builder. For every day a title of two to four words that says what is built, and one line of 12 to 30 words: what is finished at its end, so that somebody else could check it. Days 1 to 6 build the core of the stories marked must, day 7 ends with a test of the whole way, days 8 to 11 finish the rest, day 12 is for tests and faults, day 13 for the readme and the demo, and only day 14 is the launch.",
                       form(days=many(form(title=text(50), done=text(240)), DAYS, DAYS)), most=1_900)
    d.made["plan"] = made["days"][:DAYS]


async def launch(d) -> None:
    d.made["launch"] = await _fill(d, "launch", "Prepare the launch: one sentence that says what the product is and for whom, and nothing about the builder; a title of six to ten words for a forum of builders; the hook of a post, one or two sentences that begin with the pain; the script of a demo of sixty seconds in five parts of equal length, with a title and what is shown; "
                                   "and the outline of the readme in seven or eight points.",
                                   form(liner=text(220), forum=text(140), hook=text(320), demo=many(form(title=text(50), shown=text(220)), 5, 5), readme=many(text(140), 7, 8)), most=1_400)
    made = d.made["launch"]
    if re.match(r"(?:I|My|We)\b", made["liner"]):           # it told of the builder all the same
        made["liner"] = f"{d.made['idea']['name']} {_lower(d.made['idea']['line'])}"
    made["demo"] = [x | {"when": f"{n * 12} to {n * 12 + 12} seconds"} for n, x in enumerate(made["demo"])]


async def risks(d) -> None:
    d.made["risks"] = await _fill(d, "risks", "Give four or five risks with how bad they are and what the first version does about them; three or four questions that the builder has to decide before the first day, each with two or three answers to choose from; and what comes in the weeks 3 to 6 and the months 2 to 4.",
                                  form(risks=many(form(risk=text(180), weight=one_of("high", "medium", "low"), answer=text(240)), 4, 5), questions=many(form(question=text(180), answers=many(text(110), 2, 3)), 3, 4), soon=text(280), later=text(280)), most=1_400)


async def page(d) -> None:
    i, m = d.made["idea"], d.made
    size, w, g, bd, la, ri = i.get("size"), m["why"], m["goals"], m["build"], m["launch"], m["risks"]
    words = {"must": "Must", "should": "Should", "could": "Could", "wont": "Will not"}
    out = [b.section("In short"), b.text(w["summary"]),
           b.tiles(*([b.tile(facts.money(size["size"]), f"The whole market, {size['year']}", cited(size["of"], [size["ref"]])), b.tile(facts.money(size["reach"]), "The part it could serve", i["share_why"], estimate=True)] if size else []),
                   b.tile(f"{DAYS} days", "One builder", "to the first version"), b.tile(str(sum(s["priority"] == "must" for s in m["stories"])), "Stories", "that the first version must have")),
           b.fact_rows(("Shows its worth", w["first"]), ("What nobody else does as well", w["edge"])),
           b.section("Why it is needed"), b.text(w["need"])]
    if i.get("demand"):
        out.append(b.text("What I found on it:", b.bullets([cited(x["text"], x["refs"]) for x in i["demand"]])))
    if size:
        out.append(b.text(f"The sum of the market: {size['sum']}. Share, customers and price are assumptions."))
    if i.get("rivals_found"):
        out += [b.sub("Who is there already"), ideas.rivals_table(i["rivals_found"])]
    out += [b.note("Why this fits you", w["fit"]),
            b.section("Who it is for"), b.table(["Who", "Where they work", "What they want done", "What goes wrong today"], [[p["name"], p["where"], p["job"], p["pain"]] for p in m["people"]]),
            b.section("Goals and measures"), b.lists(("The first version", "plus", g["goals"]), ("Not in it", "minus", g["not_goals"])),
            b.table(["Kind", "Measure", "Target (assumed)", "How it is measured"], [[x["kind"], x["what"], x["target"], x["how"]] for x in g["measures"]]),
            b.section("User stories"), b.table(["No.", "Who", "Story", "It works when", "Priority"], [[s["id"], s["who"], s["story"], s["acceptance"], words[s["priority"]]] for s in m["stories"]], tabs=4),
            b.section("What each part does"), b.table(["Part", "First version", "Later"], [[p["name"], p["first"], p["later"]] for p in m["parts"]]),
            b.section("How it is built"), b.text(bd["shape"]), picture(bd), b.sub("What is stored"), b.table(["Table", "Columns", "What for"], [[t["name"], t["columns"], t["why"]] for t in bd["tables"]]),
            b.sub("The stack"), b.fact_rows(*((s["area"][:1].upper() + s["area"][1:], s["choice"]) for s in bd["stack"])), b.sub("The interface"), b.code("\n".join(f"{r['method']:<7}{r['path']:<38}# {r['what']}" for r in bd["routes"])),
            b.sub("Security and privacy"), b.text(b.bullets(bd["safety"])),
            b.section(f"The {DAYS} days"), b.plan([(f"Day {n}", "" if re.fullmatch(r"(?i)day \d+", x["title"]) else x["title"], x["done"]) for n, x in enumerate(m["plan"], 1)]),
            b.section("Launch"), b.text(f"**{la['liner']}**"), b.fact_rows(("For a forum of builders", la["forum"]), ("The hook", la["hook"])), b.sub("A demo of sixty seconds"), b.plan([(x["when"], x["title"], x["shown"]) for x in la["demo"]]),
            b.sub("The readme"), b.text(b.numbered(la["readme"])),
            b.section("Risks, questions and what comes later"), b.table(["Risk", "Weight", "What the first version does"], [[r["risk"], r["weight"].title(), r["answer"]] for r in ri["risks"]]),
            b.sub("Yours to decide before day 1"), b.text(b.bullets([f"{q['question']} {' / '.join(q['answers'])}" for q in ri["questions"]])), b.fact_rows(("Weeks 3 to 6", _without(ri["soon"], "Weeks 3 to 6")), ("Months 2 to 4", _without(ri["later"], "Months 2 to 4")))]
    m["prd_id"], related = m.get("prd_id") or str(uuid.uuid4()), [p for p in [m.get("origin")] if p]
    for line in critic.below(d):
        d.caveat(line) if not line.startswith(f"My second look gave {i['name']}") else None
    used = b.used_sources(out)
    cites = sum(1 for c in m.get("claims", {}).values() if c["subject"] == i["name"] and set(c["refs"]) & used)
    m["pages"] = [{"id": m["prd_id"], "kind": "prd", "title": f"{i['name']}: product requirements", "summary": w["under"], "blocks": out, "sources": d.shown_sources(used), "checks": d.checks() | {"statements": cites, "backed": cites, "leftOut": 0, "numbers": 0, "numbersBacked": 0, "estimates": b.estimates(out)}, "related": related,
                   "data": {"idea": i, "people": m["people"], "stories": m["stories"], "questions": ri["questions"], "goals": g, "plan": m["plan"], "sources": d.sources, "claims": m.get("claims", {})}}]
    d.note("The requirements are written. Now I draw the screens, so that you can click through them.")


def _without(words: str, head: str) -> str:
    """A model now and then writes the name of the field before it."""
    return re.sub(rf"^{head}\s*[:,-]\s*", "", words, flags=re.I)


def picture(bd: dict) -> dict:
    boxes = {x["id"]: x for x in bd["boxes"]}
    order, arrows = list(boxes), [a for a in bd["arrows"] if a["from"] in boxes and a["to"] in boxes and a["from"] != a["to"]]
    arrows += [{"from": before, "to": box, "label": ""} for before, box in pairwise(order) if not any(a["to"] == box for a in arrows)]        # nothing stands there without a way to it
    return b.diagram([{"id": k, "title": x["title"], "text": x["what"], "kind": x["kind"]} for k, x in boxes.items()], arrows)


# ── for the second look ──────────────────────────────────────────────────────


def told_stories(d) -> str:
    return f"The product: {d.made['idea']['line']}\n" + "\n".join(f"{s['id']} ({s['priority']}) {s['who']}: {s['story']} It works when: {s['acceptance']}" for s in d.made["stories"])


def told_plan(d) -> str:
    return "Must be built: " + "; ".join(s["story"] for s in d.made["stories"] if s["priority"] == "must") + "\nThe plan:\n" + "\n".join(f"Day {n}: {x['title']}. {x['done']}" for n, x in enumerate(d.made["plan"], 1))


# ── the prototype ────────────────────────────────────────────────────────────


async def screen_map(d) -> None:
    made = await _fill(d, "map", f"Choose the {SCREENS} screens that show the whole way through the first version, in the order in which somebody meets them, the first an overview. For each: a title of one to four words, what the person does on it in one sentence, and the numbers of the stories it shows. "
                       "Also invent a company whose sample data fills all screens, and say what it does.",
                       form(company=text(60), company_does=text(120), screens=many(form(title=text(36), purpose=text(200), stories=many(one_of(*(s["id"] for s in d.made["stories"])), 1, 3)), SCREENS, SCREENS)), most=900)
    d.made["map"] = made | {"screens": [s | {"id": f"s{n}"} for n, s in enumerate(made["screens"], 1)]}


def to_draw(state: dict) -> list[Send]:
    """One for each screen, side by side. Each has only what it needs."""
    keep = {k: state[k] for k in ("idea", "people", "stories", "map", "about", "change") if k in state}
    return [Send("draw", {**keep, "screen": s}) for s in state["map"]["screens"]]


async def draw(d, *, screen: dict) -> None:
    m, s = d.made["map"], screen
    ids = [x["id"] for x in m["screens"]]
    others = "; ".join(f"{x['id']} {x['title']}" for x in m["screens"])
    by_id = {x["id"]: x for x in d.made["stories"]}
    shows = " ".join(f"{by_id[x]['story']} {by_id[x]['acceptance']}" for x in s["stories"] if x in by_id)
    i = d.made["idea"]
    made = await d.fill("draw", "You fill the screens of a clickable prototype with sample data. You write what stands on the screen of a real product, and never a word about the task, its facts or its assumptions. ",
                        f"The product: {i['name']}. {i['line']}\nToday is {d.now:%d %B %Y}. All dates lie in the last days.{chr(10) + 'The builder wants this changed: ' + d.made['change'] if d.made.get('change') else ''}\n\nFill the screen \"{s['title']}\" ({s['id']}) of a clickable prototype. What the person does on it: {s['purpose']} It shows: {shows}\nAll screens: {others}\nThe sample company: {m['company']}, {m['company_does']}\n\n"
                       "Use realistic sample data that fits the company, never the name of a real person or firm. Give: up to four numbers for its head, each with a label of one to four words and a trend of at most four words such as \"up 4% this week\", or no trend; a table that a person works with, three to five columns and three to five rows, without a column for actions, with the word on the button of each row and what is said when it is pressed; "
                       "a small form with two to four fields when the screen has something to fill in, else none; and one or two buttons that lead on, the first to the screen that comes next.",
                       form(numbers=many(form(value=text(16), label=text(48), trend=text(40)), 0, 4), table=form(columns=many(text(30), 3, 5), rows=many(many(text(70), 3, 5), 3, 5), button=text(20), said=text(90)),
                            form_title=text(50), fields=many(form(label=text(40), kind=one_of("text", "choice", "toggle"), value=text(80), options=many(text(40), 0, 4)), 0, 4), buttons=many(form(text=text(30), to=one_of(*ids)), 1, 2)), most=1_300)
    d.made.setdefault("drawn", {})[s["id"]] = {"id": s["id"], "title": s["title"], "purpose": s["purpose"], "parts": _parts(made, s["id"], ids)}


def _parts(made: dict, here: str, ids: list[str]) -> list[dict]:
    """What the app draws. A row is as wide as the table's head, and the way on is always there."""
    out = []
    if made["numbers"]:
        out.append(b.tiles(*(b.tile(x["value"], x["label"], x["trend"] if len(x["trend"].split()) <= 6 else "") for x in made["numbers"])))
    columns = made["table"]["columns"]
    keep = [n for n, c in enumerate(columns) if not c.casefold().startswith("action")]         # each row has its button already
    rows, columns = [[(r + [""] * len(columns))[n] for n in keep] for r in made["table"]["rows"]], [columns[n] for n in keep]
    if columns and rows:
        out.append({"type": "table", "columns": columns, "rows": rows, "action": {"text": made["table"]["button"], "done": made["table"]["said"] or "Done"} if made["table"]["button"] else None})
    if made["fields"]:
        out.append({"type": "form", "title": made["form_title"] or "Details", "fields": [f | {"options": list(dict.fromkeys([f["value"], *f["options"]])) if f["kind"] == "choice" else []} for f in made["fields"] if f["label"]]})
    after = ids[(ids.index(here) + 1) % len(ids)]
    ways = [{"text": x["text"], "to": x["to"], "done": None} for x in made["buttons"] if x["text"] and x["to"] != here]
    if after not in [w["to"] for w in ways] and ids.index(here) + 1 < len(ids):
        ways.insert(0, {"text": "Go on", "to": after, "done": None})
    out.append({"type": "actions", "items": ways[:3] or [{"text": "Back to the overview", "to": ids[0], "done": None}]})
    return out


async def prototype(d) -> None:
    await prototype_page(d)
    d.made["ending"] = ending(d)


async def prototype_page(d) -> None:
    m = d.made
    m["prototype_id"] = m.get("prototype_id") or str(uuid.uuid4())
    name, company = m["idea"]["name"], m["map"]["company"]
    screens_ = [m["drawn"][s["id"]] for s in m["map"]["screens"] if s["id"] in m.get("drawn", {})]
    page_ = {"id": m["prototype_id"], "kind": "prototype", "title": f"{name}: clickable prototype", "summary": f"{len(screens_)} screens to click through, with made-up data of {company}, {_lower(m['map']['company_does'])}",
             "blocks": [b.section("The screens"), {"type": "screens", "note": f"All names, numbers and entries are made up. {company} does not exist.", "screens": screens_},
                        b.section("What each screen shows"), b.table(["Screen", "What happens on it", "Stories"], [[s["title"], s["purpose"], ", ".join(s["stories"])] for s in m["map"]["screens"]])],
             "related": [p for p in (m.get("prd_id"), m.get("origin")) if p], "sources": [], "data": {"idea": m["idea"]}, "checks": {"caveats": []}}
    m["pages"] = [p for p in m.get("pages", []) if p["kind"] != "prototype"] + [page_]


def _lower(words: str) -> str:
    return words[:1].lower() + words[1:]


def ending(d) -> dict:
    m, name = d.made, d.made["idea"]["name"]
    said, again = [], bool(m.get("change"))
    if m.get("prd_id"):
        musts = sum(s["priority"] == "must" for s in m["stories"])
        said.append(f"**{name}: requirements.** {m['why']['under']} It has {len(m['stories'])} user stories, {musts} of them for the first version, a picture of how it is built, a plan for {DAYS} days, a demo of sixty seconds and a launch plan.")
    if m.get("prototype_id"):
        said.append(f"**{name}: clickable prototype.** {len(m['drawn'])} screens: {', '.join(s['title'] for s in m['map']['screens'])}. The company in it is made up.")
    both = len(said) == 2
    text_ = f"{'I changed what you asked for. ' if again else ''}{'The requirements and the prototype are' if both else 'This is'} ready{', and each leads to the other' if both else ''}:\n\n{b.bullets(said)}"
    if (questions := (m.get("risks") or {}).get("questions")) and not again:
        text_ += "\n\nA few choices are yours before you build:\n\n" + b.bullets([f"{q['question']} {' / '.join(q['answers'])}" for q in questions[:4]])
    text_ += "\n\nTell me what to change, such as \"change the requirements: ...\", and I make a new version of both." if both else ""
    page_ = m.get("prd_id") or m["prototype_id"]
    return {"text": text_, "card": cards.make("What should I prepare next?", [("The launch kit: readme, posts and who to show it to", {"kind": "work", "recipe": "launch", "page": page_, "ask": f"Prepare the launch kit for {name}"}),
                                                                              ("The technical build plan, step by step", {"kind": "work", "recipe": "spec", "page": page_, "ask": f"Write the technical build plan for {name}"})])}
