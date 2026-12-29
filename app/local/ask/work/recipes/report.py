"""A report on any subject (VOX-WRK-010): what a careful person would find out in an afternoon, with the page behind each statement.

    outline -> RESEARCH (research.py), the sections side by side, again where facts are missing -> short --second look, once more when it is weak--> page
"""
from __future__ import annotations

import uuid

from app.local.ask import web
from app.local.ask.work import blocks as b
from app.local.ask.work import critic
from app.local.ask.work import evidence as e
from app.local.ask.work.desk import WorkFailed, cited
from app.local.ask.work.forms import form, many, text
from app.local.ask.work.schema import WorkState
from app.local.graph_library import StateGraph

_TOLD = "You write a report for one person who has to decide something. "
MOST = 7                    # statements of a section


async def outline(d) -> None:
    made = await d.fill("outline", _TOLD, f"They ask for:\n{d.made['request']}\n\nAbout them:\n{d.made['about']}\n\nThe year is {d.now.year}. Give a title of four to nine words, and four or five sections that together answer it, in the order of a reader: a title of two to six words, the question that the section answers, "
                        "and two different web searches of four to eight words that find it, with the place when the answer depends on one. No name of a person in a search.",
                        form(title=text(90), sections=many(form(title=text(60), question=text(200), search=text(90), other=text(90)), 4, 5)), most=1_000)
    d.made["outline"], d.made["rigor"] = made, e.SECTIONS
    d.made["subjects"] = [{"key": s["title"], "about": f"{made['title']}. The section \"{s['title']}\" answers: {s['question']}", "search": s["search"], "other": s["other"]} for s in made["sections"]]


def _of(d, section: dict) -> list[dict]:
    return [c for c in d.made.get("claims", {}).values() if c["subject"] == section["title"]][:MOST]


def _found(d) -> str:
    return "\n".join(f"{s['title']}: {' '.join(c['text'] for c in _of(d, s))}" for s in d.made["outline"]["sections"] if _of(d, s))


async def short(d) -> None:
    if not (told := _found(d)):
        raise WorkFailed("No page that I could read backs an answer to this, so I write none.")
    advice = f"\n\nA second look at your last draft said: {d.made['advice']}" if d.made.get("advice") else ""
    d.made["short"] = await d.fill("short", _TOLD, f"They asked: {d.made['request']}\nAbout them: {d.made['about'][:500]}\n\nWhat was found:\n{told}{advice}\n\nWrite the short version from this and nothing else: the answer in 40 to 70 words, spoken to them as \"you\", which says what follows for them; and two to four next steps that they can take, each beginning with a verb.",
                                   form(answer=text(560), next=many(text(180), 2, 4)), most=600)


async def page(d) -> None:
    o, short_ = d.made["outline"], d.made["short"]
    out = [b.section("The short version"), b.text(short_["answer"])]
    if web.needs_care(d.made["request"]):
        out.append(b.note("Not advice for your case", web.GENERAL, "warn"))
    for s in o["sections"]:
        out += [b.section(s["title"]), b.text(f"**{s['question']}**", b.bullets([cited(c["text"], c["refs"]) for c in _of(d, s)])) if _of(d, s) else b.text("I found nothing on this that I could cite.")]
    out += [b.section("What you can do next"), b.text(b.numbered(short_["next"])), b.section("Why I looked things up"), b.text(b.bullets(d.made.get("log", []))), b.table(["Section", "What had to be found", "Known then", "What I searched for"], d.made.get("looked", []), tabs=0)]
    for line in critic.below(d):
        d.caveat(line)
    d.made["pages"] = [{"id": str(uuid.uuid4()), "kind": "report", "title": o["title"], "summary": short_["answer"], "blocks": out, "sources": d.shown_sources(b.used_sources(out)), "checks": d.checks(), "data": {"outline": o, "claims": d.made.get("claims", {}), "sources": d.sources}}]
    d.made["ending"] = ending(d)


def ending(d) -> dict:
    o, short_, c = d.made["outline"], d.made["short"], d.checks()
    care = f"\n\n{web.GENERAL}" if web.needs_care(d.made["request"]) else ""
    return {"text": f"Your report is ready: **{o['title']}**. I read {sum(s['opened'] for s in d.sources)} pages, and {c['backed']} statements are backed by the page they cite.\n\n{short_['answer']}\n\nNext:\n\n{b.bullets(short_['next'])}{care}", "card": None}


LABELS = ["Planning the report", "Checking what is still missing", "Reading the web", "Holding every fact against its page", "Writing the short version", "Reading it a second time", "Putting the report together"]


def graph(desk, saver):
    from app.local.ask.work import research
    from app.local.ask.work.graphs import chain, node

    g = StateGraph(WorkState)
    chain(g, desk, [("plan_outline", outline, LABELS[0])], start=True)
    g.add_node("research", research.graph(desk))
    g.add_edge("plan_outline", "research")
    g.add_edge("research", "write_short")
    chain(g, desk, [("write_short", short, LABELS[4])])
    g.add_node("look_at_report", node(desk, critic.second_look("the report", critic.REPORT, lambda d: f"They asked: {d.made['request']}\nThe short version: {d.made['short']['answer']}\nNext steps: {' '.join(d.made['short']['next'])}\nThe facts:\n{_found(d)[:5_000]}", again="write_short", onward="write_report"), LABELS[5]), destinations=("write_short", "write_report"))
    g.add_edge("write_short", "look_at_report")
    chain(g, desk, [("write_report", page, LABELS[6])], end=True)
    return g.compile(checkpointer=saver)
