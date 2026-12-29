"""Skills (VOX-SKL): how one is written, which one a request asks for, and what comes of it. Invented companies; the models are pretend ones."""
from __future__ import annotations

import pytest

from app.local.ask import aims
from app.local.ask.skills.find import find
from app.local.ask.skills.format import SkillFault, parse
from app.local.ask.skills.store import library
from app.local.ask.work import quality
from app.local.ask.work.desk import Desk
from app.local.ask.work.recipes import skill as recipe
from tests.ask.conftest import running  # noqa: F401 - a fixture
from tests.ask.test_goals import the_web  # noqa: F401 - a fixture
from tests.work.test_work import asked, beekeeping, finished  # noqa: F401 - a fixture and two helpers

PRD, COMPANY = "startup-prd-and-ux-prototype", "company-research"
IDEA = "a scale under the hive that tells keepers which colony is starving"
OWN = """---
title: Club letter
description: A letter to the members of the bee club, with what is new.
when: [club letter]
---
Friendly and short.

## The letter
shape: text
Write what is new in the club.

## To do
shape: tasks
What the members should bring.
"""
SKILLS = [s for s, _ in library().values()]


def test_the_skills_that_come_with_it_can_be_done():
    prd, company = library()[PRD][0], library()[COMPANY][0]
    assert [p.shape for p in prd.parts if p.shape in ("people", "stories", "market", "days", "decisions")] == ["people", "market", "stories", "days", "decisions"]
    assert prd.prototype and prd.research == "product" and company.parts[-1].shape == "tasks"
    order = recipe.labels(prd)
    assert order.index("Planning the screens") == order.index("Writing: MVP scope, User stories") + 1 < order.index("Writing: Demo script")


@pytest.mark.parametrize(("said", "name", "on"), [
    (f"/Startup PRD and UX prototype {IDEA}", PRD, IDEA), (f"/startup-prd-and-ux-prototype: {IDEA}", PRD, IDEA), (f"/Startup PRD for {IDEA}", PRD, IDEA),
    (f"/[Startup PRD and UX prototype](sand-workflow:startup-prd-and-ux-prototype) {IDEA}", PRD, IDEA), ("/Company research", COMPANY, ""), ("/company research Combly", COMPANY, "Combly"),
    ("Use the Company research skill for Combly", COMPANY, "Combly"), ("Please research the company Combly", COMPANY, "Please research the company Combly"),
    (f"Write a PRD and a clickable prototype for {IDEA}", PRD, None),
    ("What is a company profile?", None, None), ("What does the startup PRD say?", None, None), ("/tmp/notes.txt is what?", None, None), ("When is the honey fair?", None, None), ("/", None, None)])
def test_a_request_finds_its_skill_by_rule(said, name, on):
    found = find(said, SKILLS)
    assert (found.skill.name if found else None) == name
    assert on is None or found.on == on


@pytest.mark.parametrize(("change", "told"), [
    (("---\ntitle: Club letter\n", "title: Club letter\n"), "head"), (("title: Club letter", "title:"), "title"), (("shape: text", "shape: film"), "film"), (("shape: text", "shape: table"), "columns"),
    (("shape: text", "facts: risks"), "looks nothing up"), (("shape: text", "shape: stories"), "research: product"), (("shape: text", "uses: To do"), "not written before"),
    (("when: [club letter]", "tools: [mail]"), "tools"), (("## The letter\nshape: text\nWrite what is new in the club.", ""), None), (("## To do", "## The letter"), "same heading"),
    (("when: [club letter]", "prototype: yes"), "stories"), (("when: [club letter]", "research: company"), "what to look up"), (("shape: text", "rows: 90"), "rows")])
def test_a_skill_that_cannot_be_done_is_refused_with_what_to_change(change, told):
    assert change[0] in OWN
    if told is None:
        assert len(parse(OWN.replace(*change)).parts) == 1
        return
    with pytest.raises(SkillFault, match=told):
        parse(OWN.replace(*change))


async def test_a_one_line_idea_becomes_requirements_and_a_prototype_and_a_change_keeps_the_pages(beekeeping):  # noqa: F811
    _app, http = beekeeping
    began = await asked(http, f"/Startup PRD and UX prototype {IDEA}")
    assert began["intent"] == aims.WORK and began["workId"] and "Startup PRD and UX prototype" in began["answer"]
    work = await finished(http, began["threadId"])
    assert (work["state"], work["kind"]) == ("asking", "skill"), work["reason"]
    assert all(x["state"] == "done" for x in work["steps"])
    brought = (await http.get(f"/v1/ask/threads/{began['threadId']}")).json()["runs"][-1]
    assert "Yours to decide" in brought["answer"] and "I recommend" in brought["answer"] and len(brought["card"]["options"]) == 2
    prd, prototype = [(await http.get(f"/v1/pages/{p['id']}")).json() for p in brought["pages"]]
    assert (prd["kind"], prototype["kind"]) == ("prd", "prototype") and prototype["id"] in [p["id"] for p in prd["related"]] and prd["id"] in [p["id"] for p in prototype["related"]]
    assert prd["contents"][:-1] == list(dict.fromkeys(p.section for p in library()[PRD][0].parts))
    assert all(v == 1 for k, v in prd["checks"]["measured"].items() if k in ("structure", "citations_exist", "ways_lead_somewhere"))
    screens = next(x for x in prototype["blocks"] if x["type"] == "screens")["screens"]
    assert all(set(s["states"]) == {"empty", "loading", "error", "success"} for s in screens)

    changed = await asked(http, "Change the requirements: leave out the mail", threadId=began["threadId"])
    assert changed["workId"] == began["workId"] and (await finished(http, began["threadId"]))["state"] == "asking"
    again = (await http.get(f"/v1/ask/threads/{began['threadId']}")).json()["runs"][-1]
    assert [p["id"] for p in again["pages"]] == [prd["id"], prototype["id"]] and "I changed" in again["answer"]


async def test_a_company_is_researched_and_tasks_come_back(beekeeping):  # noqa: F811
    _app, http = beekeeping
    asks = await asked(http, "/Company research")
    assert asks["answer"].endswith("?") and not asks["workId"]
    began = await asked(http, "Combly, they make hive scales", threadId=asks["threadId"])
    work = await finished(http, asks["threadId"])
    assert began["workId"] == work["id"] and work["state"] == "done", work["reason"]
    brought = (await http.get(f"/v1/ask/threads/{asks['threadId']}")).json()["runs"][-1]
    assert "What I would do next" in brought["answer"] and brought["pages"][0]["contents"][:2] == ["What it does", "Customers and pricing"]


async def test_skills_of_the_person_are_kept_changed_turned_off_and_deleted(beekeeping):  # noqa: F811
    _app, http = beekeeping
    made = await http.post("/v1/skills", json={"text": OWN})
    assert made.status_code == 201 and made.json()["own"] and made.json()["name"] == "club-letter"
    assert (await http.post("/v1/skills", json={"text": OWN})).status_code == 400
    bad = await http.post("/v1/skills", json={"text": OWN.replace("shape: text", "shape: film")})
    assert bad.status_code == 400 and "film" in bad.text
    assert (await http.post("/v1/skills", json={"text": OWN.replace("Club letter", "Company research")})).status_code == 400

    began = await asked(http, "Write the club letter for June")
    work = await finished(http, began["threadId"])
    assert work["kind"] == "skill" and work["state"] == "done" and work["title"] == "Club letter"

    moved = await http.put("/v1/skills/club-letter", json={"text": OWN.replace("title: Club letter", "title: Letter to the club")})
    assert moved.json()["name"] == "letter-to-the-club" and (await http.get("/v1/skills/club-letter")).status_code == 404
    assert (await http.put(f"/v1/skills/{COMPANY}", json={"text": OWN})).status_code == 400 and (await http.delete(f"/v1/skills/{COMPANY}")).status_code == 404
    assert not (await http.put(f"/v1/skills/{COMPANY}/active", json={"active": False})).json()["active"]
    assert not (await asked(http, "/Company research Combly"))["workId"]
    assert (await http.delete("/v1/skills/letter-to-the-club")).status_code == 204
    assert [(k["name"], k["active"]) for k in (await http.get("/v1/skills")).json()["items"]] == [(COMPANY, False), (PRD, True)]


class _Desk(Desk):
    """A desk whose model says what a test wrote down."""

    def __init__(self, made: dict, says: dict) -> None:
        self.made, self._says, self.offline = made, says, True
        self.work = type("W", (), {"source": {"body": library()[PRD][1]}})()

    async def fill(self, *_a, **_k) -> dict:
        return self._says


def _found(**more) -> dict:
    claim = {"id": "a", "type": "pricing", "subject": "Hum", "text": "Combly costs $30 a month.", "refs": [1], "name": "Combly", "amount": "$30", "when": "", "as_of": "2026-12-01"}
    return {"request": "a hive scale", "about": "", "claims": {"a": claim}, "idea": {"name": "Hum", "line": "Weighs hives.", "buyer": "keepers", "problem": "They starve.", **more},
            "sources": [{"n": 1, "title": "Combly", "url": "https://combly.example", "site": "combly.example", "opened": True, "text": "Combly costs $30 a month.", "subjects": ["Hum"], "date": None}]}


async def test_a_price_that_no_page_says_becomes_unknown():
    part = next(p for p in library()[PRD][0].parts if p.title == "Side by side")
    row = {"c0": "Combly", "c1": "Weighs hives", "c2": "$30 a month", "c3": "Simple", "c4": "No alarm", "refs": [1]}
    made, _ = await recipe._table(_Desk(_found(), {"rows": [row, row | {"c0": "Waxly", "c2": "$99 a month"}]}), part)
    assert [r[2] for r in made[0]["rows"]] == ["$30 a month [1]", "unknown"]
    assert quality.numbers_in_source([{"kind": "prd", "blocks": made, "sources": [], "data": {"sources": _found()["sources"]}}])[0] == 1


async def test_an_amount_nobody_found_is_left_out_unless_it_is_a_proposal():
    parts = {p.name: p for p in library()[PRD][0].parts}
    says = {"rows": ["It is small. The market is worth $9 billion."]}
    left, _ = await recipe._free(_Desk(_found(), says), parts["Principles"])
    kept, _ = await recipe._free(_Desk(_found(), says), parts["Guardrails and cost"])
    assert "billion" not in left[0]["text"] and "billion" in kept[0]["text"]


async def test_without_a_size_none_is_given():
    made, told = await recipe._market(_Desk(_found(size=None), {}), library()[PRD][0].parts[4])
    assert made[0]["tone"] == "warn" and "$" not in told


async def test_what_every_section_found_reaches_the_judgement_and_what_nobody_says_is_named():
    parts = {p.name: p for p in library()[COMPANY][0].parts}
    claims = {f"{s}{n}": {"id": f"{s}{n}", "type": "statement", "subject": s, "text": f"{s} {n}", "refs": [1]} for s in ("What it does", "Rivals", "What is new") for n in range(12)}
    d = _Desk(_found() | {"claims": claims, "frame": {"name": "Combly", "what": "scales", "words": "Combly"}}, {"points": [{"text": "Rivals 3", "refs": [1]}], "unknown": ["who its customers are."]})
    assert {c["subject"] for c in recipe._claims(d, parts["Strong and weak points"])[:3]} == {"What it does", "Rivals", "What is new"}
    made, _ = await recipe._cited(d, parts["Rivals"])
    assert made[0]["text"].endswith("no page that I read says it: who its customers are.")


def test_words_between_us_and_the_model_are_found_on_a_page():
    page = {"kind": "report", "title": "Combly", "summary": "", "sources": [], "checks": {}, "blocks": [{"type": "text", "text": "The facts do not state a price."}], "data": {}}
    assert quality.says_nothing_of_the_making([page])[0] == 0
