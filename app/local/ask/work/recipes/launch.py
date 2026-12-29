"""What is needed on the day something is shown to the world, as drafts (VOX-WRK-009): the readme, posts, the script of a demo, and who to show it to and why.
Nobody is written to. Of a real person or firm only what a page says is told, with the page."""
from __future__ import annotations

import uuid

from app.local.ask.lists import counted
from app.local.ask.work import blocks as b
from app.local.ask.work import evidence as e
from app.local.ask.work.desk import cited
from app.local.ask.work.facts import same_firm
from app.local.ask.work.forms import form, many, text
from app.local.ask.work.schema import WorkState
from app.local.graph_library import StateGraph

_TOLD = "You prepare the launch of what one builder made. Lead with the problem and what was learned, not with adjectives. Invent no number, no user and nothing about the person: where a detail is missing, put it in square brackets. "


def _about(d) -> str:
    before = "\n".join(f"- {p['title']}: {p['summary']}" for p in d.made.get("before", []))
    f = d.made.get("frame")
    idea = d.made.get("idea")
    return "\n".join(x for x in (f"They ask for: {d.made['request']}", f"About them, in their own words: {d.made['about'][:700]}" if d.made.get('about') else "", f"Made earlier:\n{before}" if before else "",
                                 f"The product: {idea['name']}. {idea['line']} The problem: {idea['problem']} Built first: {'; '.join(idea.get('build', []))}" if idea else "", f"In a line: {f['line']}" if f else "") if x)


async def frame(d) -> None:
    d.made["frame"] = await d.fill("frame", _TOLD, f"{_about(d)}\n\nGive the name of the product, one sentence that says what it does and for whom, its field in two to five words, and words to search the web for investors and builders who care about this field, four to eight words each.",
                                   form(name=text(40), line=text(200), field=text(60), investors=text(90), builders=text(90)), most=500)


async def readme(d) -> None:
    d.made["readme"] = await d.fill("readme", _TOLD, f"{_about(d)}\n\nWrite the readme in Markdown, 220 to 350 words: the name and one line, the problem in three points, what it does, a quick start with commands that are clearly placeholders, how it works, what it does not do yet, the licence as [your choice]. "
                                    "Then the script of a demo of sixty seconds in five parts of equal length.", form(readme=text(3_200), demo=many(form(title=text(50), shown=text(220)), 5, 5)), most=1_700)
    d.made["readme"]["demo"] = [x | {"when": f"{n * 12} to {n * 12 + 12} seconds"} for n, x in enumerate(d.made["readme"]["demo"])]


async def posts(d) -> None:
    d.made["posts"] = await d.fill("posts", _TOLD, f"{_about(d)}\n\nWrite three texts: a post for LinkedIn of 90 to 150 words in the first person, a post for X of at most 270 characters, and a title of at most 75 characters with a first comment of 60 to 110 words for Hacker News.",
                                   form(linkedin=text(1_300), x=text(275), hn_title=text(80), hn_text=text(900)), most=1_300)


async def circles(d) -> None:
    f = d.made["frame"]
    d.made["rigor"] = e.AUDIENCE
    about = f"who should see {f['name']}: {f['line']} Its field: {f['field']}. Wanted are"
    d.made["subjects"] = [{"key": "Communities", "about": f"{about} communities, newsletters, events and programmes of people who do this work.", "search": f["builders"], "other": f"{f['field']} community newsletter meetup"},
                          {"key": "Investors", "about": f"{about} investors who say that they put money into young firms in this field.", "search": f["investors"], "other": f"seed investors {f['field']} startups"}]


async def who(d) -> None:
    made = await d.fill("who", _TOLD, f"{_about(d)}\n\nThree kinds of people whom the builder should find themselves and show it to, each with where.", form(kinds=many(text(180), 3, 3)), most=300)
    idea = d.made.get("idea") or {}
    rivals = [*(idea.get("rivals") or []), *(r["name"] for r in idea.get("rivals_found") or [])]
    found = {c["name"].casefold(): c for c in d.made.get("claims", {}).values() if c["type"] == "audience" and not any(same_firm(c["name"], r) for r in rivals)}        # nobody shows it to a rival first
    d.made["who"] = {"found": list(found.values())[:8], "kinds": made["kinds"]}


# By code, because it is the same for every launch of one builder, and a model fills it with what it was told before.
_DAY = ("Install it on a machine that has never seen it, with nothing but the readme.", "Put what is still in square brackets right, and read all three posts aloud once.", "Post on Hacker News in the morning of the west coast, and stay there for two hours to answer.",
        "Post on LinkedIn and X after that, each with the demo.", "Write to five people from the list under \"Who should see it\", each with one sentence on why them.", "In the evening note who tried it, where they stopped and what they asked. That is the plan for tomorrow.")


async def page(d) -> None:
    f, r, p, w = d.made["frame"], d.made["readme"], d.made["posts"], d.made["who"]
    out = [b.section("In a line"), b.text(f"**{f['line']}**"), b.note("These are drafts", "I have sent and posted nothing. Check every sentence, and fill in what stands in square brackets."),
           b.section("The readme"), b.code(r["readme"], "markdown"), b.section("The posts"), b.sub("LinkedIn"), b.text(p["linkedin"]), b.sub("X"), b.text(p["x"]), b.sub("Hacker News"), b.text(f"**{p['hn_title']}**", p["hn_text"]),
           b.section("A demo of sixty seconds"), b.plan([(x["when"], x["title"], x["shown"]) for x in r["demo"]]), b.section("Who should see it")]
    if w["found"]:
        out.append(b.table(["Who", "Why"], [[x["name"], cited(x["text"], x["refs"])] for x in w["found"]]))
    out += [b.text("For you to find:", b.bullets(w["kinds"])), b.section("On the day"), b.text(b.numbered(list(_DAY)))]
    d.made["pages"] = [{"id": str(uuid.uuid4()), "kind": "launch", "title": f"{f['name']}: launch kit", "summary": f"The readme, three posts, a demo of sixty seconds and who should see it. Drafts for you to check.", "blocks": out, "sources": d.shown_sources(b.used_sources(out)),     # noqa: F541
                        "checks": d.checks(), "related": [x for x in [d.made.get("origin"), *(q["id"] for q in d.made.get("before", []))] if x and x != ""][:5]}]
    d.made["ending"] = ending(d)


def ending(d) -> dict:
    f, w = d.made["frame"], d.made["who"]
    found = f", and {counted(len(w['found']), 'place', 'places')} to show it to, each with the page that says why" if w["found"] else ""
    return {"text": f"The launch kit for **{f['name']}** is ready: the readme, posts for LinkedIn, X and Hacker News, a demo of sixty seconds"
                  f"{found}. All of it is a draft. I have sent and posted nothing.", "card": None}


LABELS = ["Gathering what is known", "Writing the readme", "Writing the posts", "Looking for who should see it", "Checking what is still missing", "Reading the web", "Holding every fact against its page", "Putting the launch kit together"]


def graph(desk, saver):
    from app.local.ask.work import research
    from app.local.ask.work.graphs import chain

    g = StateGraph(WorkState)
    chain(g, desk, [("intake", frame, LABELS[0]), ("write_readme", readme, LABELS[1]), ("write_posts", posts, LABELS[2]), ("circles", circles, LABELS[3])], start=True)
    g.add_node("research", research.graph(desk))
    g.add_edge("circles", "research")
    g.add_edge("research", "find_who")
    chain(g, desk, [("find_who", who, ""), ("write_kit", page, LABELS[7])], end=True)
    return g.compile(checkpointer=saver)
