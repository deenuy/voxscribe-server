"""Career Scout (docs/career-scout.md): leases, going on after a crash, telling once, learning in small steps, and versions. Invented companies;
no model, no search and no page of the web is asked."""
from __future__ import annotations

import asyncio
import uuid
from dataclasses import replace
from datetime import UTC, datetime

import pytest

from app.local.ask.routines import dialog, facts, research, roundup
from app.local.ask.routines import service as routines
from app.local.ask.routines import store as s
from app.local.ask.scout import ID, chat, desk, evidence, graph, handover, judge, learning, service
from app.local.ask.scout import profile as p
from app.local.harness import tasks as t
from app.local.harness.gate import Clock, Gate
from app.local.harness.worker import Worker
from tests.ask.conftest import do, fetch, frames, running  # noqa: F401 - a fixture
from tests.ask.test_goals import the_web  # noqa: F401 - a fixture

TASK = "Find founding engineer and head of engineering roles in Lisbon at startups that make robots. Skip junior roles. I have built robots for nine years."
COMPANIES = ("Copper Heron", "Tidewheel", "Mossgate")


def candidate(n: int) -> research.Candidate:
    return research.Candidate(f"key{n}", f"https://jobs.example/{n}", "Founding Engineer, Robots", None, 3 - n)


def examined(c: research.Candidate, n: int) -> research.Examined:
    fields = {"pay": f"pay ${200 + n}K", "equity": "equity not stated", "experience": "", "builds": "robots that sort parcels", "stage": "Seed", "location": "Lisbon (on site)", "visa": "visa sponsorship offered",
              "line": "a line", "posted": "posted 1 December", "company": COMPANIES[n]}
    source = f"{COMPANIES[n]} builds robots that sort parcels.\nSeed stage.\nPay is ${200 + n}K a year.\nLisbon (on site)\nWe sponsor visas."
    return research.Examined(item={"key": c.key, "title": c.title, "url": c.url, "fields": fields}, page={"posted_at": datetime.now(UTC)}, judged={"fits": True, "points": 9 - n}, source=source)


@pytest.fixture
async def scouting(running, the_web, monkeypatch):  # noqa: F811
    """An engine with the switch on, one routine that the agent looks after, and three postings. `opened`: every posting that was opened."""
    app, http = running
    app.state.settings = replace(app.state.settings, research_routines=True, scout_agent_enabled=True)
    opened: list[str] = []

    async def gather(_r, _reader, counts, _until, asked, *, search=None, lists=True):
        counts["searches"] += len(asked)
        return [candidate(n) for n in range(3)] if lists else []

    async def examine(_app, _r, _w, c, _reader, _judge, *, refuse=None):
        opened.append(c.key)
        return examined(c, int(c.key[-1]))
    monkeypatch.setattr(research, "gather", gather)
    monkeypatch.setattr(research, "examine", examine)
    monkeypatch.setattr(handover, "LOOK_S", 0.02)
    monkeypatch.setattr("app.local.harness.gate.QUIET_S", 0)
    r = await routines.create(app, title="Robot roles", task=TASK, searches=("founding engineer robots",), days=(1, 2, 3, 4, 5), at_minute=480, zone="UTC", sources=("web",), template="", max_items=3, dedupe=True,
                              quiet_if_empty=True, delivery={"item_word": "roles"}, budget={})
    await service.take(app, r.id, True)
    return app, http, await s.Store.for_app(app).get(r.id), opened


def worker(app) -> Worker:
    return Worker(app, {ID: (handover.SPEC, graph.do)}, version="test")


async def ended(app, routine: str, number: int) -> dict:
    for _ in range(500):
        run = await s.Store.for_app(app).run(routine, number)
        if run and run["ended_at"]:
            return run
        await asyncio.sleep(0.02)
    raise AssertionError(run)


# ── leases ───────────────────────────────────────────────────────────────────


async def test_one_worker_has_a_piece_of_work_and_one_that_lost_it_writes_nothing(scouting):
    app, _, r, _ = scouting
    store, first, second = t.Tasks.for_app(app), uuid.uuid4(), uuid.uuid4()
    task = await handover.hand_over(app, r, frozenset(), 1)
    assert (await handover.hand_over(app, r, frozenset(), 1)).id == task.id            # the same time is the same row
    assert (await store.claim([ID], first)).id == task.id and await store.claim([ID], second) is None
    assert not await store.withdraw(task.id, waited_s=0, gone_s=0)                     # it is being done, and its lease holds
    await do(app, "UPDATE agent_tasks SET lease_until = now() - interval '1 second'")
    assert (await store.claim([ID], second)).attempts == 2
    result = t.AgentResult(task.id, ID, t.OK)
    assert await store.beat(task.id, first) is None and not await store.finish(task.id, first, result)
    await do(app, "UPDATE agent_tasks SET lease_until = now() - interval '1 second'")
    assert await store.withdraw(task.id, waited_s=0, gone_s=0)                         # the engine takes it back, and from here on no worker has it
    assert not await store.finish(task.id, second, result) and await store.claim([ID], first) is None
    assert (await store.get(task.id)).state == t.WITHDRAWN


async def test_a_worker_that_was_killed_is_followed_by_one_that_goes_on_where_it_was(scouting, monkeypatch):
    app, _, r, opened = scouting
    hold, real = asyncio.Event(), research.examine

    async def slow(app_, r_, w, c, *more, **kw):
        if c.key == "key2" and opened.count("key2") == 0:
            opened.append("key2")
            await hold.wait()
        return await real(app_, r_, w, c, *more, **kw)
    monkeypatch.setattr(research, "examine", slow)
    task = await handover.hand_over(app, r, frozenset(), 1)
    killed = asyncio.create_task(worker(app).once())
    while "key2" not in opened or (await fetch(app, "SELECT count(DISTINCT task) FROM agent_writes WHERE channel = 'extracted'"))[0][0] < 2:
        await asyncio.sleep(0.02)
    await do(app, "UPDATE agent_tasks SET lease_until = now() - interval '1 second'")          # what a kill leaves behind: a row whose lease runs out
    assert await worker(app).once()
    now = await t.Tasks.for_app(app).get(task.id)
    assert (now.state, now.status, now.attempts, now.memory_version) == (t.DONE, t.OK, 2, 1)
    assert sorted(opened) == ["key0", "key1", "key2", "key2"]                          # what was done is not done again, and what was not is
    assert [x["title"] for x in now.result["items"]] == ["Founding Engineer, Robots"] * 3 and all(x["quotes"]["pay"] for x in now.result["items"])
    hold.set()
    await killed                                                                       # the first one comes back too late, and changes nothing
    assert (await t.Tasks.for_app(app).get(task.id)).ended_at == now.ended_at


async def test_each_posting_is_stored_when_it_was_read_and_not_after_those_that_wait(scouting, monkeypatch):
    app, _, r, _ = scouting
    opened, hold, now, most = [], asyncio.Event(), [0], [0]

    async def gather(_r, _reader, _counts, _until, _asked, *, search=None, lists=True):
        return [replace(candidate(n), score=9 - n) for n in range(9)] if lists else []

    async def examine(_app, _r, _w, c, _reader, _judge, *, refuse=None):
        opened.append(c.key)
        now[0] += 1
        most[0] = max(most[0], now[0])
        try:
            if len(opened) in (4, 5):                   # three were read, and two are under way, when the worker ends
                await hold.wait()
            await asyncio.sleep(0)
            return examined(c, int(c.key[-1]) % 3)
        finally:
            now[0] -= 1
    monkeypatch.setattr(research, "gather", gather)
    monkeypatch.setattr(research, "examine", examine)
    task = await handover.hand_over(app, r, frozenset(), 1)
    killed = asyncio.create_task(worker(app).once())
    while len(opened) < 5:
        await asyncio.sleep(0.02)
    for _ in range(100):                                # a moment for the writes, while four postings still wait for their turn
        if (stored := (await fetch(app, "SELECT count(DISTINCT task) FROM agent_writes WHERE channel = 'extracted'"))[0][0]) == 3:
            break
        await asyncio.sleep(0.02)
    assert stored == 3 and most[0] == 2
    await do(app, "UPDATE agent_tasks SET lease_until = now() - interval '1 second'")
    read = set(opened[:3])
    assert await worker(app).once()
    assert not read & set(opened[5:]) and set(opened) == {f"key{n}" for n in range(9)}         # what was read is not read again, and nothing is left out
    assert (await t.Tasks.for_app(app).get(task.id)).state == t.DONE
    hold.set()
    await killed


# ── telling ──────────────────────────────────────────────────────────────────


async def test_a_time_is_told_once_by_the_agent_and_the_way_back_loses_nothing(scouting):
    app, http, r, _ = scouting
    agent = next(a for a in (await http.get("/v1/personal-agents")).json()["items"] if a["preset"] == ID)
    assert r.owner == "Career Scout" and r.agent_id == agent["id"]
    number = await routines.research_now(app, r.id, announce=True)
    while not await worker(app).once():
        await asyncio.sleep(0.02)
    run = await ended(app, r.id, number)
    assert (run["outcome"], run["shown"]) == ("new", 3)
    assert await research.once(app, r, number, run["id"]) is True                      # once more, as after a stop: nothing is told again
    told = await fetch(app, "SELECT id::text, agent_id::text, thread_id::text FROM ask_runs WHERE routine_id = %s", r.id)
    assert len(told) == 1 and told[0][1] == agent["id"]
    assert await fetch(app, "SELECT source, kept FROM source_stats") == [("web", 3)]
    waits = await s.Store.for_app(app).to_prompt(datetime(2020, 1, 1, tzinfo=UTC))
    assert [x["owner"] for x in waits] == ["Career Scout"]
    app.state.settings = replace(app.state.settings, scout_agent_enabled=False)        # the way back is the switch alone
    before = await s.Store.for_app(app).get(r.id)
    assert before.owner is None and before.agent_id is None and before.thread_id != told[0][2]
    assert len(await s.Store.for_app(app).seen(r.id)) == 3 and len(await s.Store.for_app(app).history(r.id)) == 1
    assert ID not in [a["preset"] for a in (await http.get("/v1/personal-agents")).json()["items"]] and (await http.get("/v1/scout")).json()["on"] is False


async def test_without_a_worker_the_engine_does_it_and_only_the_engine(scouting, monkeypatch):
    app, _, r, _ = scouting
    monkeypatch.setattr(handover, "NO_WORKER_S", 0)
    looked = []

    async def look(_app, r_, seen, **_):
        looked.append(r_.title)
        return research.Looked([{**examined(candidate(0), 0).item}], "- one", {"opened": 1}, ["key0"])
    monkeypatch.setattr(research, "look", look)
    number = await routines.research_now(app, r.id)
    assert (await ended(app, r.id, number))["shown"] == 1 and looked == ["Robot roles"]
    assert await worker(app).once() is False and (await t.Tasks.for_app(app).lately(ID))[0].state == t.WITHDRAWN


async def test_what_was_found_last_is_told_with_its_finder_its_day_and_what_is_known_since(scouting, monkeypatch):
    app, http, r, _ = scouting

    async def ask(**more) -> dict:
        return next(e for e in frames((await http.post("/v1/ask", json={"question": "Any new roles for me?", **more})).text) if e["type"] == "done")
    old = {**(item := examined(candidate(0), 0).item), "fields": {**item["fields"], "visa": "visa not stated", "line": "$200K, robots that sort parcels, no visa details"}}
    finds = [research.Looked([old], "Here is one new role for this morning. I opened the posting and it is still up, though it shows no date.\n"
                                    f"- [{old['title']}]({old['url']}), {old['fields']['line']}\nNothing was left out.", {"opened": 1}, ["key0"]), research.Looked()]

    async def look(_app, _r, _seen, **_):
        return finds.pop(0)
    with monkeypatch.context() as no_worker:                        # the engine does it itself, and it finds one role
        no_worker.setattr(handover, "NO_WORKER_S", 0)
        no_worker.setattr(research, "look", look)
        await ended(app, r.id, await routines.research_now(app, r.id))
        first = await ask()
        assert first["answer"].startswith("I found one new role today at ") and "no visa details" in first["answer"]
        assert "this morning" not in first["answer"] and "still up" not in first["answer"] and "The posting was open when I read it, though it showed no date." in first["answer"]
        assert (await ended(app, r.id, await routines.research_now(app, r.id)))["outcome"] == s.NOTHING_NEW
    await http.post(f"/v1/scout/routines/{r.id}/shadow")            # the agent reads the same posting again
    assert await worker(app).once()
    then = await ask()
    assert then["answer"].startswith("The last look, today at ") and "found nothing new. Before that, I found one new role today at " in then["answer"]
    assert "will sponsor a visa" in then["answer"] and "no visa details" not in then["answer"] and "will sponsor a visa" in str(then["blocks"])
    assert "Before that, Vox found one new role" in (await ask(agentId=r.agent_id))["answer"]
    aloud = await dialog.PromptDialog(app).answered("Any new roles for me?")
    assert "Before that, I found one new role today at " in aloud[0] and "They sponsor visas." in " ".join(aloud)
    assert (await fetch(app, "SELECT fields->>'visa' FROM routine_items")) == [("visa not stated",)]       # what was stored stays


async def test_what_the_agent_found_itself_is_told_as_its_own(scouting):
    app, http, r, _ = scouting
    number = await routines.research_now(app, r.id)
    while not await worker(app).once():
        await asyncio.sleep(0.02)
    await ended(app, r.id, number)
    done = next(e for e in frames((await http.post("/v1/ask", json={"question": "Any new roles for me?"})).text) if e["type"] == "done")
    assert done["answer"].startswith("Career Scout found three new roles today at ")


@pytest.mark.parametrize(("n", "old", "undated", "late"), [(4, 4, 0, ", though all were more than three days old"), (4, 1, 2, ", though one was more than three days old and two showed no date"), (3, 0, 3, ", though none showed a date"), (2, 0, 0, "")])
def test_a_result_that_is_told_again_does_not_speak_of_then_as_of_now(n, old, undated, late):
    assert roundup.again(roundup.before(n, "roles", "this morning", old=old, undated=undated, days=3) + "\n- one") == f"Each posting was open when I read it{late}.\n- one"
    assert roundup.again("A form of its own, for this morning") == "A form of its own, for this morning"


async def test_a_time_in_the_shadow_is_told_to_nobody(scouting):
    app, http, r, _ = scouting
    task = (await http.post(f"/v1/scout/routines/{r.id}/shadow")).json()
    assert await worker(app).once()
    found = (await http.get(f"/v1/scout/tasks/{task['id']}")).json()
    assert found["state"] == "done" and len(found["items"]) == 3 and found["shadow"]
    assert not await s.Store.for_app(app).seen(r.id) and not await fetch(app, "SELECT 1 FROM ask_runs WHERE routine_id IS NOT NULL") and not await fetch(app, "SELECT 1 FROM notifications")


def test_what_a_site_prints_beside_the_offer_is_evidence_too():
    beside = facts.beside("Founding Engineer\nVisa Sponsorship\nAvailable\nAbout the job\nRobots that sort parcels.")
    fields = {"visa": beside["visa"][1], "builds": "robots that sort parcels"}
    source = f"Robots that sort parcels.\n{beside['visa_said']}"
    assert evidence.quotes(fields, source)["visa"] == "Visa Sponsorship Available" and not evidence.unsupported({"fields": fields, "quotes": evidence.quotes(fields, source)})
    assert evidence.unsupported({"fields": fields, "quotes": evidence.quotes(fields, "Robots that sort parcels.")}) == ["visa"]


@pytest.mark.parametrize(("words", "stage"), [
    ("We are an early-stage startup.", "Early-stage"), ("Tidewheel is a Series B company with offices in Lisbon.", "Series B"), ("We've raised 6.5M (including 5M seed round) from:", "Seed round"),
    ("Seed stage robotics company.", "Seed stage"), ("Stage: Series A", "Series A"), ("As an early-stage startup, we move fast.", "Early-stage"), ("Tidewheel just closed its Series A.", "Series A"),
    ("- You've shipped at an early-stage startup before.", ""), ("Have experience as a founder or an early-stage engineer.", ""), ("Experience taking an early-stage MVP to production.", ""),
    ("Our customers are seed-stage startups.", ""), ("We help Series A companies hire.", ""), ("We will raise our Series A this year.", ""), ("Our investors back early-stage founders.", ""),
    ("I built the first version at a Series C firm.", ""), ("You will join from an early-stage startup.", "")])
def test_a_stage_is_told_only_where_the_page_says_it_of_the_company(words, stage):
    assert facts.stage(f"Tidewheel makes robots.\n{words}\nCome and see.", "Tidewheel") == (stage or "stage not stated")


@pytest.mark.parametrize(("words", "pay"), [
    ("The base salary range for this role is $200,000 - $250,000.", "pay $200,000 - $250,000"), ("$160K - $200K", "pay $160K - $200K"), ("We grew from $500K to millions in revenue.\nSalary: $120k to $150k", "pay $120k to $150k"),
    ("Founder in Residence San Francisco $150,000.00-$200,000.00 3 weeks ago Oslo $60,000.00-$90,000.00 8 months ago", "pay not stated"), ("A customer saves $300,000 with our robots.", "pay not stated")])
def test_the_pay_is_that_of_this_offer(words, pay):
    assert facts.pay(f"Tidewheel makes robots.\n{words}") == pay


@pytest.mark.parametrize(("words", "how"), [
    ("We follow a hybrid work model.", "hybrid"), ("This role is hybrid 3x a week.", "hybrid"), ("Hybrid - Lisbon", "hybrid"), ("Lisbon-based, 3 days/week in office.", "hybrid"), ("You are in the office about once a week.", "hybrid"),
    ("You'll work in person in Lisbon.", "on site"), ("Full-time, on-site in Lisbon.", "on site"), ("We are in the office 5 days a week.", "on site"), ("Lisbon · Full-time · In-person", "on site"),
    ("Hybrid skillset: data and engineering.", ""), ("Our engineers go onsite to warehouses.", ""), ("Commissioning systems on-site and fixing them.", ""), ("Clear both in-person and in writing.", ""), ("Lunch provided in-office", ""),
    ("We work in person. Remote is possible.", "")])
def test_how_one_works_is_read_from_what_is_said_of_the_work(words, how):
    assert facts.workplace(f"Tidewheel makes robots.\n{words}") == how


@pytest.mark.parametrize(("words", "share"), [
    ("Salary + 1-4% founding equity.", "equity 1% - 4%"), ("We offer 0.5% to 1.5% equity.", "equity 0.5% to 1.5%"), ("4% annual bonus and equity.", "equity offered, share not stated")])
def test_a_share_is_read_whole(words, share):
    assert facts.equity(words) == share


@pytest.mark.parametrize(("fact", "value", "words"), [
    ("stage", "Early-stage", "You've shipped at an early-stage startup before."), ("pay", "pay $500,000", "We grew from $500,000 to millions in revenue."),
    ("location", "Oslo", "Our customers in Oslo love it."), ("builds", "robots that sort parcels", "You will build robots that sort parcels.")])
def test_a_sentence_about_somebody_else_is_no_evidence(fact, value, words):
    assert evidence.unsupported({"fields": {fact: value}, "quotes": evidence.quotes({fact: value}, words, "Tidewheel")}) == [fact]


def test_one_job_on_two_sites_is_one_find():
    def find(title, company, pay, equity):
        return {"title": title, "fields": {"company": company, "pay": pay, "equity": equity}}
    own, other = find("Founding Engineer", "Tidewheelbrowser", "pay $180K - $250K", "equity 0.5% - 1.5%"), find("Founding Engineer", "Tidewheel", "pay USD 180,000 to 250,000 per year", "equity 0.5% - 1.5%")
    assert judge.twins(own, other) and not judge.twins(own, find("Founding Engineer", "Mossgate", "pay $160K - $200K", "equity 0.5% - 1.5%"))
    assert not judge.twins(own, find("Head of Engineering", "Tidewheel", "pay $180K - $250K", "equity 0.5% - 1.5%"))
    alike = find("Founding Engineer", "Mossgate", "pay $180K - $250K", "equity 0.5% - 1.5%")
    assert not judge.twins(own, alike) and judge.twins(own, find("Founding Engineer", "jobs.example", "pay $180K - $250K", "equity 0.5% - 1.5%"))      # another company, and a page of which only the site is known


# ── learning ─────────────────────────────────────────────────────────────────


async def signals(app, *said: tuple[str, float]) -> None:
    for signal, visa in said:
        await do(app, "INSERT INTO scout_feedback (item_key, signal, features) VALUES (%s, %s, jsonb_build_object('visa', %s::float8))", str(uuid.uuid4()), signal, visa)
    await learning.settle(app)


async def test_three_signals_that_agree_move_a_weight_by_one_step_and_never_too_far(scouting):
    app = scouting[0]
    profiles = p.Profiles.for_app(app)
    await signals(app, ("save", 1.0), ("save", 1.0))
    assert (await profiles.now()).version == 1                                         # two are not enough
    await signals(app, ("skip", 0.0))
    now = await profiles.now()
    assert (now.version, now.source, now.weights) == (2, p.LEARNED, {"visa": 1.1}) and "visa" in now.why
    await signals(app, ("save", 1.0))
    assert (await profiles.now()).version == 2                                         # a signal counts for one change
    await signals(app, ("save", 1.0), ("skip", 1.0))
    assert (await profiles.now()).version == 2                                         # they do not agree
    await do(app, "DELETE FROM scout_feedback")
    for _ in range(12):
        await signals(app, *[("save", 1.0)] * 3)
    assert (await profiles.now()).weights["visa"] == p.MOST


async def test_a_change_is_a_version_and_so_is_going_back(scouting):
    app, http, _, _ = scouting
    profiles = p.Profiles.for_app(app)
    ruled = await profiles.change("dealbreakers", "Crypto", add=True, why="You said it.")
    assert (ruled.version, ruled.dealbreakers) == (2, ("crypto",))
    page = {"title": "Founding Engineer", "company": "Tidewheel", "about": "A blockchain for parcels", "text": "", "location": "Lisbon"}
    assert judge.refused(ruled.as_dict(), page) == "ruled_out" and judge.refused((await profiles.version(1)).as_dict(), page) == ""
    body = {"base": 1, "targets": {"likes": ["robots"]}, "weights": {"pay": 1.5}}
    assert (await http.put("/v1/scout/profile", json=body)).status_code == 409         # it was changed from an old version
    assert (await http.put("/v1/scout/profile", json=body | {"base": 2})).json()["version"] == 3
    assert (await http.put("/v1/scout/profile", json=body | {"base": 3, "weights": {"pay": 9}})).status_code == 400
    back = (await http.post("/v1/scout/profile/rollback", json={"version": 2})).json()
    assert (back["version"], back["source"], back["dealbreakers"]) == (4, "rolled_back", ["crypto"]) and len(await profiles.all()) == 4


async def test_a_preference_is_kept_after_a_yes_and_not_in_what_vox_remembers(scouting):
    app, http, r, _ = scouting

    async def say(text: str, **more) -> list[dict]:
        return frames((await http.post("/v1/ask", json={"question": text, "agentId": r.agent_id, **more})).text)
    events = await say("Remember that I don't want crypto companies")
    done, card = next(e for e in events if e["type"] == "done"), next(e for e in events if e["type"] == "card")["card"]
    assert done["agentId"] == r.agent_id and "crypto" in card["question"] and (await p.Profiles.for_app(app).now()).version == 1
    await say(card["options"][0]["text"], threadId=done["threadId"], picked={"run": done["id"], "key": "A"})
    assert (await p.Profiles.for_app(app).now()).dealbreakers == ("crypto",)
    assert not await fetch(app, "SELECT 1 FROM memory_items")


async def test_vox_hands_on_a_question_about_roles_and_nothing_else(scouting):
    _, http, r, _ = scouting
    done = next(e for e in frames((await http.post("/v1/ask", json={"question": "Look for new founding engineer roles again"})).text) if e["type"] == "done")
    assert "passed that to Career Scout" in done["answer"] and done["agentId"] is None and (await http.get(f"/v1/routines/{r.id}")).json()["working"]


@pytest.mark.parametrize(("said", "kind"), [
    ("Any new roles for me?", desk.RESULTS), ("What did Career Scout find?", desk.RESULTS), ("Find me founding engineer roles", desk.FIND), ("I have a new job", None), ("What is the role of the heart?", None),
    ("Remind me about the job interview", None), ("Every weekday morning find new founding roles", None), ("Draft a letter for the job", None), ("How was your day?", None)])
def test_what_vox_takes_for_a_question_about_roles(said, kind):
    assert (desk.wants(said) or (None,))[0] == kind


@pytest.mark.parametrize(("said", "change"), [
    ("No crypto companies", ("dealbreakers", "crypto", True)), ("I prefer robotics startups", ("likes", "robotics", True)), ("must sponsor visas", ("must_haves", "visa sponsorship", True)),
    ("Crypto is fine again", ("*", "crypto", False)), ("no thanks", None), ("never mind", None), ("no I meant the other one", None)])
def test_what_counts_as_a_preference(said, change):
    found = chat.change_in(said)
    assert (found and (found.list, found.term, found.add)) == change


# ── people first ─────────────────────────────────────────────────────────────


async def test_a_call_makes_way_for_a_person_and_the_wait_costs_no_time():
    class Room:
        talks = False

        async def busy(self):
            return self.talks

        async def quiet_for(self):
            return 0.0 if self.talks else 99.0
    room, begun, clock = Room(), [], Clock(1)

    async def call():
        begun.append(1)
        await asyncio.sleep(0 if len(begun) > 1 else 30)
        return "said"
    gate = Gate(room)
    asked = asyncio.create_task(gate.ask(call, clock))
    while not begun:
        await asyncio.sleep(0.01)
    room.talks = True
    await asyncio.sleep(0.6)
    assert not asked.done() and len(begun) == 1 and gate.made_way == 1                 # given up, and nothing new while somebody talks
    room.talks = False
    assert await asked == "said" and len(begun) == 2 and clock.left() > 59
