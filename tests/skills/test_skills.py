"""Skills (VOX-SKL): how one is written, which one a request asks for, and what comes of it. Invented companies; the models are pretend ones."""
from __future__ import annotations

import re
import sys
import types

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

PRD, COMPANY, SPEC = "startup-prd-and-ux-prototype", "company-research", "agentic-orchestration-and-evals-spec"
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
    ("/Agentic orchestration and evals spec for the hive agent", SPEC, "the hive agent"), ("Write an agentic spec for the agent that watches hives", SPEC, None),
    ("What is a company profile?", None, None), ("What does the startup PRD say?", None, None), ("/tmp/notes.txt is what?", None, None), ("When is the honey fair?", None, None), ("/", None, None)])
def test_a_request_finds_its_skill_by_rule(said, name, on):
    found = find(said, SKILLS)
    assert (found.skill.name if found else None) == name
    assert on is None or found.on == on


@pytest.mark.parametrize(("change", "told"), [
    (("---\ntitle: Club letter\n", "title: Club letter\n"), "head"), (("title: Club letter", "title:"), "title"), (("shape: text", "shape: film"), "film"), (("shape: text", "shape: table"), "columns"),
    (("shape: text", "facts: risks"), "looks nothing up"), (("shape: text", "shape: stories"), "research: product"), (("shape: text", "uses: To do"), "not written before"),
    (("when: [club letter]", "tools: [mail]"), "tools"), (("## The letter\nshape: text\nWrite what is new in the club.", ""), None), (("## To do", "## The letter"), "same heading"),
    (("shape: text\nWrite", "shape: as is\n```flow\na: x\na -> b\n```\nWrite"), "no such box"), (("shape: text", "shape: table\ncolumns: A | B\nfilter: C"), "none of its columns"),
    (("shape: text", "shape: table\ncolumns: A | B\n| one | two | three |"), "3 cells"),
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
    assert [(k["name"], k["active"]) for k in (await http.get("/v1/skills")).json()["items"]] == [(SPEC, True), ("code-review", True), (COMPANY, False), (PRD, True)]


class _Desk(Desk):
    """A desk whose model says what a test wrote down."""
    app = None              # no engine: nothing was chosen under Personalize Vox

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


def _skeletons() -> types.ModuleType:
    """The code of the skill, as somebody would copy it: the first two blocks, one after the other."""
    parts = {p.name: p.says for p in library()[SPEC][0].parts}
    code = "\n\n".join(re.search(r"```python\n(.*?)```", parts[n], re.S)[1] for n in ("State and contracts", "Wiring of the graph"))
    module = sys.modules["skeletons"] = types.ModuleType("skeletons")
    exec(compile(code, "skeletons", "exec"), module.__dict__)       # noqa: S102 - our own file
    return module


def test_the_code_of_the_specification_runs_and_its_loops_end():
    from langgraph.checkpoint.memory import InMemorySaver

    m, seen = _skeletons(), []
    verdicts, enough = [["a claim"], []], [False, True]
    def step(name, gives=lambda _s: {}):
        def run(state):
            seen.append(name)
            return gives(state)
        return run
    steps = {n: step(n) for n in ("input_guard", "query_understanding", "fuse_rerank_mmr", "finish")} | {
        "entity_resolution": step("entity_resolution", lambda _s: {"ambiguous": ["Turnbull", "Turnball"]}),
        "planner": step("planner", lambda s: {"rounds": s.get("rounds", 0) + 1, "sub_queries": s.get("sub_queries") or ["bees"], "tried_strategies": [m.LADDER[s.get("rounds", 0)]]}),
        "search_lane": step("search_lane", lambda s: {"hits": [{"lane": s["lane"], "scope": s["acl_scope"]}]}),
        "sufficiency_gate": step("sufficiency_gate", lambda _s: {"sufficient": enough.pop(0) if enough else False, "evidence": []}),
        "writer": step("writer", lambda _s: {"draft": "So it is [d:1]."}), "diagnostic_abstain": step("diagnostic_abstain", lambda _s: {"abstained": True})}
    graph = m.build_ask_graph(steps, lambda _d, _e: verdicts.pop(0) if verdicts else ["never"], checkpointer=InMemorySaver())
    at = {"configurable": {"thread_id": "1"}}
    asked = graph.invoke({"question": "Who?", "acl_scope": ["mine"]}, at)
    assert asked["__interrupt__"] and "planner" not in seen
    done = graph.invoke(m.Command(resume="Turnbull"), at)
    assert done["answer"] == "So it is [d:1]." and seen.count("writer") == 2 and seen.count("planner") == 2 and done["tried_strategies"] == ["scoped_hybrid", "metadata_broaden"]
    assert len(done["hits"]) == 8 and all(h["scope"] == ["mine"] for h in done["hits"])
    steps["entity_resolution"] = step("entity_resolution")
    never = m.build_ask_graph(steps, lambda _d, _e: ["never"], checkpointer=InMemorySaver()).invoke({"question": "Who?", "acl_scope": []}, at)
    assert never["abstained"] and never["rounds"] == m.MAX_ROUNDS
    with pytest.raises(ValueError, match="stopword"):
        m.SearchArgs(query="of the")


def test_every_other_code_of_the_specification_is_whole():
    import ast
    import json
    code = [(lang, words) for p in library()[SPEC][0].parts for lang, words in re.findall(r"```(\w+)\n(.*?)```", p.says, re.S)]
    assert sorted({lang for lang, _ in code}) == ["flow", "json", "python", "sql", "text"]
    for lang, words in code:
        ast.parse(words) if lang == "python" else json.loads(words) if lang == "json" else None


def test_the_fixed_words_of_the_skills_may_stand_on_a_page():
    for skill, _ in library().values():
        words = "\n".join(p.says for p in skill.parts if p.shape == "as is")
        assert quality._LEAKS.search(words) is None, skill.name


def test_exists_needs_a_word_that_stands_in_a_file():
    files = "graph.py:\nMAX_ROUNDS = 2\ndef build_graph(): ..."
    assert recipe._status("Exists", "`MAX_ROUNDS`", files) == "Exists (MAX_ROUNDS)"
    assert [recipe._status(*x) for x in (("Exists", "rerank", files), ("Partly exists", "MAX", files), ("Exists", "MAX_ROUNDS", ""), ("New", "", files))] == ["Check repo", "Check repo", "Check repo", "New"]


async def test_a_specification_has_its_sections_its_picture_and_is_changed_on_the_same_page(beekeeping):  # noqa: F811
    _app, http = beekeeping
    began = await asked(http, "/Agentic orchestration and evals spec for Hum, the agent that watches hives")
    assert "No file came with this" in began["answer"]
    work = await finished(http, began["threadId"])
    assert work["state"] == "asking", work["reason"]
    page = (await http.get(f"/v1/pages/{work['pages'][0]['id']}")).json()
    assert page["kind"] == "spec" and len(page["contents"]) == 15 and page["contents"][-1] == "Rollout plan, risks and interview talk track"
    cases = next(x for x in page["blocks"] if x["type"] == "table" and x["columns"][0] == "No.")
    assert [r[0] for r in cases["rows"]] == [f"EC-{n:02d}" for n in range(1, 17)] and cases["columns"][cases["filter"]] == "Domain"
    assert {r[cases["columns"].index("Status")] for r in cases["rows"]} <= {"Check repo", "New"} and all("?" not in r for r in cases["rows"])
    assert cases["rows"][15][4].startswith("retry, then keyword results only")
    assert len(next(x for x in page["blocks"] if x["type"] == "diagram")["nodes"]) == 12
    changed = await asked(http, "Change the spec: leave out fine-tuning", threadId=began["threadId"])
    assert changed["workId"] == began["workId"] and (await finished(http, began["threadId"]))["pages"][0]["id"] == page["id"]


async def test_rivals_and_the_name_of_the_market_come_from_pages(monkeypatch):
    says = {"searches": ["scales for hives"] * 3, "rivals": ["Combly", "Inventedly", "Hum"], "market": "hive monitoring", "search": "hive scale tools", "numbers": "no survey was found in the pages", "other": ""}
    d = _Desk(_found(why_you="", market="guessed", rivals=["Guessly"], numbers="winter losses", problem="They starve."), says)
    d.sources[0]["subjects"] = [recipe.SCOUT]
    async def look(*_a, **_k):
        return 1
    monkeypatch.setattr(d, "look", look, raising=False)
    await recipe.scout(d)
    assert d.made["idea"]["rivals"] == ["Combly"] and d.made["subjects"][0]["market"] == "hive monitoring" and d.made["idea"]["numbers"] == "winter losses"


async def test_a_product_that_no_page_names_says_so_and_has_no_price_and_ours_is_no_rival():
    part = next(p for p in library()[PRD][0].parts if p.title == "Side by side")
    row = {"c0": "Waxly", "c1": "Weighs", "c2": "Free", "c3": "Cheap", "c4": "Old", "refs": []}
    made, _ = await recipe._table(_Desk(_found(), {"rows": [row, row | {"c0": "Hum"}]}), part)
    assert [r[:3] for r in made[0]["rows"]] == [["Waxly (from general knowledge)", "Weighs", "unknown"]]


async def test_what_is_recommended_is_one_of_the_choices_and_the_one_that_was_meant():
    says = {"rows": [{"question": "Where does it run?", "answers": ["On a laptop", "On a small server"], "why": "It has to run at night.", "recommended": "a small server", "blocks": "yes"}]}
    d = _Desk(_found(), says)
    await recipe._decisions(d, library()[PRD][0].parts[-1])
    assert d.made["decisions"][0]["recommended"] == "On a small server"


def test_what_a_firm_is_worth_is_not_what_it_raised():
    from app.local.ask.work import research
    fact = {"type": "funded_firm", "name": "Combly", "when": "2026", "refs": [1]}
    assert not research._fits(fact | {"amount": "$188 billion", "text": "Combly announced a round that values the company at $188 billion."}, None)
    assert research._fits(fact | {"amount": "$222M", "text": "Combly raised $222M at a valuation of $4.2B."}, None)


async def test_a_finding_on_code_that_stands_in_no_file_is_dropped(monkeypatch):
    part = next(p for p in library()["code-review"][0].parts if p.section == "Findings")
    row = {"c0": "high", "c1": "return a / b", "c2": "b can be 0", "c3": "Check b first"}
    async def files(_d, _p):
        return "calc.py:\ndef f(a, b):\n    return a / b"
    monkeypatch.setattr(recipe, "_in_files", files)
    made, _ = await recipe._table(_Desk({"request": "x", "about": "", "frame": {"name": "", "what": "x"}}, {"rows": [row, row | {"c1": "eval(user_input)"}]}), part)
    assert [r[1] for r in made[0]["rows"]] == ["`return a / b`"]


async def test_another_product_with_the_same_name_is_no_rival():
    from app.local.ask.work import evidence, research
    needs = [n for n in evidence.requirements(evidence.STARTUP) if n.claim == "competitor"]
    rows = [{"type": "competitor", "name": "Combly", "text": t, "refs": [1]} for t in ("Combly weighs hives.", "Combly sells combs for hair.")]
    d = _Desk({}, {"statements": [{"n": 1, "about": "hives", "belongs": "this"}, {"n": 2, "about": "hair", "belongs": "something else"}], "firms": [{"firm": "Combly", "sells": "hive scales", "same_job": "yes"}]})
    d.offline = False
    assert [r["text"] for r in await research._on_the_subject(d, {"about": "Hum weighs hives.", "market": "hive scales"}, needs, rows)] == ["Combly weighs hives."]


async def test_what_the_skill_knows_no_model_writes_again_and_a_repeated_heading_is_no_answer():
    part = next(p for p in library()[SPEC][0].parts if p.section == "Edge cases catalogue")
    assert len(part.given) == 16 and part.given[0][3].startswith("resolved by the fuzzy tier")
    says = {f"r{n}": {"c2": "Trigger" if n == 1 else f"Question {n}", "c4": "New", "seen": ""} for n in range(16)}
    made, _ = await recipe._table(_Desk({"request": "x", "about": "", "frame": {"name": "", "what": "x"}}, says), part)
    rows = made[0]["rows"]
    assert rows[0][:5] == ["EC-01", "Misspelled entity", "entity", "Question 0", part.given[0][3]] and rows[1][3] == "to be decided" and made[0]["filter"] == 2


async def test_a_cell_that_only_repeats_its_row_is_asked_for_once_more():
    part = next(p for p in library()[SPEC][0].parts if p.section == "Edge cases catalogue")
    d, asked_for = _Desk({"request": "x", "about": "", "frame": {"name": "", "what": "x"}}, {}), []
    async def fill(_name, _told, _asked, shape, **_k):
        asked_for.append(sorted(shape["properties"]))
        copied = len(asked_for) <= 3                # the first time round every row repeats what is expected
        return {r: {"c2": part.given[int(r[1:])][3] if copied else f"A question about roses {r}", "c4": "New", "seen": ""} for r in shape["properties"]}
    d.fill = fill
    made, _ = await recipe._table(d, part)
    assert len(asked_for) == 6 and made[0]["rows"][0][3] == "A question about roses r0" and all(r[5] == "New" for r in made[0]["rows"])
