"""Long work and its pages (VOX-WRK). Invented people, products and pages of the web; the models are pretend ones."""
from __future__ import annotations

import asyncio
from datetime import date

import pytest

from app.local.ask import aims
from app.local.ask.work import blocks, evidence, facts, kinds, research, schema
from app.local.ask.work import store as s
from app.local.ask.work.desk import Desk
from app.local.ask.work.lane import Keeper, Lane
from tests.ask.conftest import frames, running  # noqa: F401 - a fixture
from tests.ask.test_goals import the_web  # noqa: F401 - a fixture

IDEAS = "Research and validate the top three startup ideas for me, with market size, competitors and recent funding. I have kept bees for 14 years and want to ship a product every two weeks."
PAGE = "The market for hive sensors reached $1.2 billion in 2026, says a study.\nCombly raised $14 million in March 2026 for its hive scale.\nMost keepers lose 30 percent of their hives in winter and find out too late."


@pytest.fixture
async def beekeeping(running, the_web, monkeypatch):  # noqa: F811
    from app.local.ask import web

    async def pages(urls):
        return [PAGE + "\n" + "More on keeping bees. " * 20 for _ in urls]
    the_web.rows = [("Hive sensors 2026", "https://hives.example/market", "The market for hive sensors."), ("Combly", "https://combly.example/news", "Combly raised money.")]
    monkeypatch.setattr(web, "read_all", pages)
    return running


async def asked(http, text: str, **more) -> dict:
    """The answer, over the wire."""
    r = await http.post("/v1/ask", json={"question": text, **more})
    assert r.status_code == 200, r.text
    return next(e for e in frames(r.text) if e["type"] == "done")


async def finished(http, thread: str) -> dict:
    for _ in range(600):
        works = (await http.get("/v1/works", params={"thread": thread})).json()["items"]
        if works and works[0]["state"] in ("done", "asking", "failed", "stopped"):
            return works[0]
        await asyncio.sleep(0.02)
    raise AssertionError(works)


@pytest.mark.parametrize(("said", "kind"), [
    (IDEAS, kinds.IDEAS), ("Write the PRD for Hivemind", kinds.PRD), ("Please make clickable mockups of the key screens", kinds.PROTOTYPE), ("I want to develop the LangGraph agent to show to hiring managers", kinds.SPEC),
    ("Prepare the launch kit", kinds.LAUNCH), ("Write a detailed report on moving bees between countries", kinds.REPORT), ("What is a PRD?", None), ("What did the report on bees say?", None), ("Draft a letter to the club", None),
    ("Research the rules for keeping bees in a city", None)])
def test_rules_tell_which_work_is_asked_for(said, kind):
    assert kinds.of(said) == kind
    assert (aims.of(said) == aims.WORK) is (kind is not None)


async def test_ideas_become_a_report_then_requirements_then_a_launch_kit(beekeeping):
    app, http = beekeeping
    began = await asked(http, IDEAS)
    assert began["intent"] == aims.WORK and began["workId"] and "ten minutes" in began["answer"]
    work = await finished(http, began["threadId"])
    assert work["state"] == "asking" and all(x["state"] == "done" for x in work["steps"]) and work["runId"] == began["id"]
    runs = (await http.get(f"/v1/ask/threads/{began['threadId']}")).json()["runs"]
    brought = runs[-1]
    assert [p["kind"] for p in brought["pages"]] == ["ideas"] and brought["workId"] is None and brought["card"]["options"]
    page = (await http.get(f"/v1/pages/{brought['pages'][0]['id']}")).json()
    assert page["contents"][:2] == ["In short", "Side by side"] and page["blocks"]

    picked = await asked(http, brought["card"]["options"][0]["text"], threadId=began["threadId"], picked={"run": brought["id"], "key": "A"})
    assert picked["intent"] == aims.WORK and "requirements" in picked["answer"] and picked["workId"] == began["workId"]      # the same work goes on with the choice
    assert (await finished(http, began["threadId"]))["state"] == "asking"
    brought = (await http.get(f"/v1/ask/threads/{began['threadId']}")).json()["runs"][-1]
    prd, prototype = [(await http.get(f"/v1/pages/{p['id']}")).json() for p in brought["pages"]]
    assert (prd["kind"], prototype["kind"]) == ("prd", "prototype")
    assert prototype["id"] in [p["id"] for p in prd["related"]] and page["id"] in [p["id"] for p in prd["related"]]
    screens = next(x for x in prototype["blocks"] if x["type"] == "screens")["screens"]
    ids = {x["id"] for x in screens}
    ways = [i["to"] for x in screens for p in x["parts"] if p["type"] == "actions" for i in p["items"]]
    assert len(screens) == 6 and ways and set(ways) <= ids

    changed = await asked(http, "Change the requirements: leave out the mail", threadId=began["threadId"])
    assert changed["workId"] == began["workId"]
    assert (await finished(http, began["threadId"]))["state"] == "asking"
    assert [p["id"] for p in (await http.get(f"/v1/ask/threads/{began['threadId']}")).json()["runs"][-1]["pages"]] == [prd["id"], prototype["id"]]     # new versions of the same pages

    await asked(http, "Now prepare the launch kit", threadId=began["threadId"])
    assert (await finished(http, began["threadId"]))["pages"][0]["kind"] == "launch"
    text = (await http.get(f"/v1/pages/{prd['id']}/markdown")).text
    assert text.startswith("# ") and "| No. | Who | Story |" in text
    assert (await http.delete(f"/v1/pages/{prd['id']}")).status_code == 204 and (await http.get(f"/v1/pages/{prd['id']}")).status_code == 404


async def test_a_build_plan_and_a_report(beekeeping):
    _app, http = beekeeping
    for said, kind in (("I want to develop the agent that watches hives, to show to hiring managers", "spec"), ("Write a detailed report on winter losses of bees", "report")):
        began = await asked(http, said)
        work = await finished(http, began["threadId"])
        if kind == "spec":
            assert work["state"] == "done" and work["pages"][0]["kind"] == kind
        else:                                   # pretend words are backed by no page, and nothing is made up instead
            assert work["state"] in ("done", "failed") and (work["state"] == "done" or "No page" in work["reason"])


async def test_work_goes_on_after_a_restart_where_it_stopped(beekeeping, monkeypatch):
    app, http = beekeeping
    from app.local.ask.work.recipes import ideas
    seen, real, hold, look = [], ideas.generate, asyncio.Event(), ideas.signals

    async def think(d):
        seen.append("think")
        if seen.count("think") == 1:
            await hold.wait()
        await real(d)
    async def read(d):
        seen.append("read")
        await look(d)
    monkeypatch.setattr(ideas, "generate", think)
    monkeypatch.setattr(ideas, "signals", read)
    began = await asked(http, IDEAS)
    while "think" not in seen:
        await asyncio.sleep(0.01)
    await Lane.of(app).close()                  # the engine stops
    assert (await s.Store.for_app(app).get(began["workId"])).state == s.RUNNING
    app.state.work_lane = None
    await (await Keeper(app).due())()           # and starts again
    assert (await finished(http, began["threadId"]))["state"] == "asking"
    assert seen == ["read", "think", "think"]       # what was read is not read again


async def test_it_can_be_stopped_and_gone_on_with(beekeeping, monkeypatch):
    app, http = beekeeping
    from app.local.ask.work.recipes import ideas
    hold, real = asyncio.Event(), ideas.signals

    async def read(d):
        if not hold.is_set():
            await asyncio.sleep(30)
        await real(d)
    monkeypatch.setattr(ideas, "signals", read)
    began = await asked(http, IDEAS)
    assert (await http.post(f"/v1/works/{began['workId']}/stop")).json() == {"ok": True}
    assert (await http.get(f"/v1/works/{began['workId']}")).json()["state"] == "stopped"
    hold.set()
    assert (await http.post(f"/v1/works/{began['workId']}/again")).status_code == 200
    assert (await finished(http, began["threadId"]))["state"] == "asking"


async def test_a_statement_stays_only_when_its_page_says_it(beekeeping):
    app, _http = beekeeping
    desk = Desk(app, s.Work(id="w", thread_id="t", kind="ideas", title="", request="bees")).at({"sources": [{"n": 1, "title": "Hives", "url": "https://hives.example", "site": "hives.example", "opened": True, "text": PAGE, "date": None, "subjects": []}]})
    kept = await desk.backed([{"text": "The market was $1.2B in 2026.", "refs": [1]}, {"text": "The market was $1.9 billion in 2026.", "refs": [1]}, {"text": "Combly raised $14M.", "refs": [7]}, {"text": "Nobody knows.", "refs": []}])
    assert [x["text"] for x in kept] == ["The market was $1.2B in 2026."] and desk.checks()["leftOut"] == 3


def test_the_sum_of_a_market_is_made_by_code_and_written_out():
    m = facts.market(1.2e9, 5, (40, 200), 900)
    assert m["reach"] == 60e6 and m["ours"] == [36_000, 180_000] and m["sum"] == "$1.2B x 5% = $60M. 40 to 200 customers x $900 a year = $36K to $180K"
    assert facts.numbers_stand_in("It raised $3B", "raised 3 billion dollars") and not facts.numbers_stand_in("It raised $4B", "raised 3 billion dollars")


def test_a_page_as_text():
    text = blocks.markdown({"title": "Hives", "summary": "Short.", "sources": [{"n": 1, "title": "A [b]", "url": "https://a.example", "site": "a.example"}], "checks": {"caveats": ["One page was closed."]},
                            "blocks": [blocks.section("One"), blocks.table(["a", "b"], [["1|2", "x\ny"]]), blocks.diagram([{"id": "n1", "title": "Read", "text": "", "kind": "step"}], [{"from": "n1", "to": "n9"}])]})
    assert "| 1/2 | x y |" in text and "n9" not in text and "1. [A (b)](https://a.example)" in text


# ── what is missing ──────────────────────────────────────────────────────────

TODAY = date(2026, 12, 29)
FUNDED = next(r for r in evidence.requirements(evidence.INVESTOR) if r.id == "validation.funded")


def firm(n: int, *, as_of: str = "2026-06-28", **more) -> dict:
    return {"type": "funded_firm", "refs": [n], "name": f"Firm {n}", "amount": "$5 million", "when": "June 2026", "as_of": as_of} | more


@pytest.mark.parametrize(("claims", "sources", "reason"), [
    ([firm(1), firm(2)], {1, 2}, None), ([firm(1)], {1, 2}, "1 of 2 found"), ([firm(1), firm(2, as_of="2021-05-28")], {1, 2}, "1 of 2 found, 1 too old"),
    ([firm(1), firm(2, amount="")], {1, 2}, "1 of 2 found, 1 without name or amount or when"), ([firm(1), firm(2)], {1}, "1 of 2 found, 1 without name or amount or when"), ([], {1}, "0 of 2 found")])
def test_code_says_what_is_missing_stale_or_incomplete(claims, sources, reason):
    found = evidence.gaps([FUNDED], claims, sources, TODAY)
    assert [g.reason for g in found] == ([reason] if reason else [])


def test_a_search_is_made_for_a_gap_and_the_words_change_with_the_round():
    gap = evidence.gaps([FUNDED], [], set(), TODAY)[0]
    words = [evidence.searches(gap, {"market": "hive sensors", "rivals": "Combly Hivewatch"}, n, 2026) for n in range(4)]
    assert words[0] == ["Combly Hivewatch startup raises million"] and len({str(w) for w in words[:3]}) == 3 and words[3] == []


def test_records_that_prove_nothing_cannot_be_made():
    with pytest.raises(ValueError, match="refs"):
        schema.Claim(id="x", type="competitor", subject="a", text="It is so.", refs=[], as_of="2026-12-29")
    with pytest.raises(ValueError, match="sum"):
        schema.Claim(id="x", type="market_size", subject="a", text="It is so.", refs=[1], kind="estimate", as_of="2026-12-29")


def test_parallel_steps_lose_nothing_and_a_page_keeps_its_number():
    page = {"title": "", "url": "https://a.example", "site": "a.example", "opened": True, "text": "long text", "subjects": ["one"], "n": 7}
    left = schema.join_sources([], [page])
    both = schema.join_sources(left, [page | {"subjects": ["two"], "text": "x"}, page | {"url": "https://b.example"}])
    assert [(s["n"], s["subjects"], s["text"]) for s in both] == [(1, ["one", "two"], "long text"), (2, ["one"], "long text")]
    assert schema.join({"a": 1, "b": 2}, {"b": None, "c": 3}) == {"a": 1, "c": 3} and schema.count({"n": 1}, {"n": 2}) == {"n": 3}


def test_money_that_was_raised_is_no_price():
    assert research.is_money("$14 million") and not research.is_money("$500/mo flat") and not research.is_money("20 per user")
