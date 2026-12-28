"""A spoken yes or no to a proposal, through the real voice route (VOX-AGT-006 items 2 to 4 and 8), and
the named state of a missing model."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import httpx
import pytest

from app.local.agents import approval_dialog, delivery, readiness, turns
from app.local.agents import records as r
from app.local.agents.approval_dialog import ApprovalDialog
from app.local.agents.verify import verify
from app.local.config import Config
from tests.agents.run_fakes import write_record
from tests.agents.test_run_approvals import _changes, _waiting

ASK = "what's waiting for me?"


@pytest.fixture
async def say(eng, monkeypatch):
    async def words(*_a, **_k):
        yield "I can talk about that."

    monkeypatch.setattr("app.local.llm_adapter.stream_reply", words)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=eng.app), base_url="http://test") as client:
        async def send(text: str, session: str | None = None) -> dict:
            res = await client.post("/v1/voice/turns", json={"text": text, **({"sessionId": session} if session else {})})
            assert res.status_code == 200, res.text
            return res.json()
        yield send


def _words(answer: dict) -> str:
    return " ".join(x["text"] for x in answer["sentences"])


async def test_a_change_is_read_out_and_a_yes_makes_it_once(eng, say):
    run, _ = await _waiting(eng)
    [p] = await eng.store.proposals()
    asked = await say(ASK)
    assert p.read_back in _words(asked) and asked["route"] == "approval" and _changes(eng) == []
    done = await say("yes", asked["sessionId"])
    assert _words(done) == "Those are archived now." and _changes(eng) == ["mail.archive"]
    p, run = await eng.store.proposal(p.id), await eng.store.run(run.id)
    assert (p.state, p.decided_by, p.decided_session, p.decided_turn) == (r.EXECUTED, "turn", asked["sessionId"], done["turnId"])
    assert run.state == r.DELIVERED
    assert await eng.rows("SELECT meeting_id, confirm_turn_id FROM tool_calls WHERE tool = 'mail.archive' AND status = 'executed'"
                          ) == [(asked["sessionId"], done["turnId"])]
    assert await verify(eng.app.state.store.pool, run.id) is None
    assert "can talk" in _words(await say("yes", asked["sessionId"])) and _changes(eng) == ["mail.archive"]


async def test_the_turn_that_said_yes_may_say_that_it_was_done(eng, say):
    """The gate lets an action be claimed only with a receipt of that turn, and this turn has it."""
    from tests.agents import run_fakes

    setter = write_record("reminder.create", {"message_ids": None}, "A reminder about {message_ids}. Shall I set it?", "Reminder set.")
    eng.tools(*run_fakes.MAIL_TOOLS, setter, results={"mail.search": "id m1", "reminder.create": "ok"})
    await eng.passed("researcher")
    eng.model({"hand_to": "researcher", "task": "x"}, {"tool": "mail.search", "args": {"query": "x"}},
              {"tool": "reminder.create", "args": {"message_ids": "m1"}})
    run = await eng.ask("set a reminder about the newest mail")
    assert run.state == r.WAITING_APPROVAL
    asked = await say(ASK)
    assert _words(await say("yes", asked["sessionId"])) == "Reminder set."


@pytest.mark.parametrize("answer, said", [
    ("no", "I left that as it was"), ("no thanks", "I left that as it was"), ("tell me about lamps", "I can talk about that."),
])
async def test_anything_but_a_yes_declines(eng, say, answer, said):
    run, _ = await _waiting(eng)
    asked = await say(ASK)
    assert said in _words(await say(answer, asked["sessionId"]))
    await eng.lane.settle()
    [p] = await eng.store.proposals()
    assert p.state == r.DECLINED and _changes(eng) == [] and (await eng.store.run(run.id)).state == r.DELIVERED


async def test_a_yes_that_was_not_asked_for_decides_nothing(eng, say):
    await _waiting(eng)
    first = await say("hello there")
    await say("yes", first["sessionId"])
    assert [p.state for p in await eng.store.proposals()] == [r.WAITING] and _changes(eng) == []


async def test_what_did_you_find_reads_the_change_that_waits(eng, say):
    await _waiting(eng)
    [p] = await eng.store.proposals()
    assert p.read_back in _words(await say("what did you find?"))
    assert _words(await say("is anything waiting for me?")).endswith(p.read_back)


async def test_with_nothing_waiting_it_says_so(eng, say):
    await eng.store.set_enabled(True)
    assert _words(await say(ASK)) == approval_dialog.NOTHING_WAITS


# ── the dialog by itself ─────────────────────────────────────────────────────


async def _read(eng):
    """(the dialog, the proposal, what the conversation holds after the read-back)"""
    await _waiting(eng)
    dialog = ApprovalDialog(eng.app)
    said = await dialog.offer("s1")
    [p] = await eng.store.proposals(state=r.WAITING)
    return dialog, p, [{"role": "assistant", "content": " ".join(said.sentences)}]


@pytest.mark.parametrize("why", ["cut off", "too late", "session closed"])
async def test_a_yes_to_a_read_back_that_was_not_heard_or_waited_too_long_is_no_yes(eng, why):
    dialog, p, history = await _read(eng)
    if why == "session closed":
        await dialog.session_closed("s1")
        assert not dialog.has_pending("s1")
    else:
        if why == "cut off":
            history[0]["content"] = p.read_back[:-15]
        else:
            eng.forward(seconds=9)
        out = await dialog.handle("yes", session_id="s1", turn_id="t1", history=history)
        assert out.sentences == (approval_dialog.STOPPED_WAITING,)
    await eng.lane.settle()
    assert (await eng.store.proposal(p.id)).state == r.DECLINED and _changes(eng) == []


async def test_the_yes_is_bound_to_what_was_read(eng):
    dialog, p, history = await _read(eng)
    async with eng.app.state.store.pool.connection() as conn:
        await conn.execute("UPDATE proposals SET args_digest = 'another'")
        await conn.commit()
    out = await dialog.handle("yes", session_id="s1", turn_id="t1", history=history)
    assert out.sentences == (approval_dialog.CLOSED[r.MISMATCH_CODE],) and _changes(eng) == []


@pytest.mark.parametrize("words, state", [("yes", r.EXECUTED), ("yeah", r.EXECUTED), ("yes please go ahead", r.DECLINED)])
async def test_a_strict_tool_takes_only_the_bare_word(eng, words, state):
    await _waiting(eng)
    async with eng.app.state.store.pool.connection() as conn:
        await conn.execute("UPDATE proposals SET confirm = 'ask_strict'")
        await conn.commit()
    dialog = ApprovalDialog(eng.app)
    said = await dialog.offer("s1")
    await dialog.handle(words, session_id="s1", turn_id="t1", history=[{"role": "assistant", "content": " ".join(said.sentences)}])
    [p] = await eng.store.proposals()
    assert p.state == state


async def test_a_viewer_decides_nothing(eng, monkeypatch):
    dialog, p, history = await _read(eng)
    monkeypatch.setattr(approval_dialog, "current_session", lambda: SimpleNamespace(binding=SimpleNamespace(role="viewer")))
    out = await dialog.handle("yes", session_id="s1", turn_id="t1", history=history)
    assert out.sentences == (approval_dialog.NOT_YOURS,)
    assert (await eng.store.proposal(p.id)).state == r.WAITING and _changes(eng) == []


async def test_a_correction_declines_and_asks_again(eng):
    dialog, p, history = await _read(eng)
    eng.model()
    eng.forward(seconds=1)
    out = await dialog.handle("no, only the ones from last month", session_id="s1", turn_id="t1", history=history)
    assert out.sentences == (approval_dialog.LOOKING_AGAIN,)
    await eng.lane.settle()
    newest = (await eng.store.runs())[0]
    assert (await eng.store.proposal(p.id)).state == r.DECLINED and newest.id != p.run_id
    assert newest.request.endswith("only the ones from last month") and _changes(eng) == []


async def test_a_change_that_waits_is_announced_without_its_words(eng):
    class Host:
        ports, said = None, []

        def snapshot(self):
            return {"meeting_id": "s1"}

        async def speak_initiated(self, u):
            self.said.append(u.line)
            return SimpleNamespace(spoken=True, reason="spoken")

    from tests.agents.run_fakes import MAIL_TOOLS
    from tests.agents.test_run_approvals import ARCHIVE, HAND, REQUEST, SEARCH

    host = eng.app.state.voice_host = Host()
    eng.tools(*MAIL_TOOLS, results={"mail.search": "id m1 and id m2"})
    await eng.passed("researcher")
    eng.model(HAND, SEARCH, ARCHIVE)
    run = await eng.ask(REQUEST, origin_kind="turn", session_id="s1")
    eng.app.state.voice_host = None
    assert run.state == r.WAITING_APPROVAL and host.said == [delivery.CHANGE_WAITS]


# ── a model that is not there ────────────────────────────────────────────────


def _models(monkeypatch, found):
    async def probe(_host):
        return found if found is None else {"loaded": [], "installed": [{"name": n} for n in found]}
    monkeypatch.setattr("app.local.runtime_status.probe_runtime", probe)


async def test_a_missing_model_is_named_with_the_roles_that_need_it(eng, monkeypatch):
    eng.app.state.settings = Config(providers="local", llm_model="lamp:12b")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=eng.app), base_url="http://test") as client:
        async def roster():
            eng.app.state.run_models = None
            return (await client.get("/v1/agents")).json()

        _models(monkeypatch, ["other:1b"])
        answer = await roster()
        assert not answer["available"]
        assert "lamp:12b is not installed" in answer["unavailableReason"] and "coordinator" in answer["unavailableReason"]
        _models(monkeypatch, None)
        assert (await roster())["unavailableReason"] == readiness.NO_ANSWER
        _models(monkeypatch, ["lamp:12b"])
        answer = await roster()
        assert answer["available"] and answer["unavailableReason"] is None


async def test_without_the_model_a_turn_is_told_at_once_and_what_needs_none_still_works(eng, monkeypatch):
    pytest.importorskip("mcp")
    _models(monkeypatch, [])
    eng.app.state.settings = Config(providers="local", llm_model="lamp:12b")
    await eng.store.set_enabled(True)
    async with eng.app.state.store.pool.connection() as conn:
        await conn.execute("INSERT INTO settings (key, value) VALUES ('privacyMode', '{\"value\": \"connectors\"}')"
                           " ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value")
        await conn.commit()
    taken = await turns.hand_over(eng.app, "search the web for lamps", session_id=None, turn_id=None)
    assert taken == turns.Taken(line=delivery.NO_MODEL_LINE)
    taken = await turns.hand_over(eng.app, "work out 18 percent of 240 and halve it", session_id=None, turn_id=None)
    await asyncio.wait_for(eng.lane.settle(), 30)
    assert "21.6" in (await eng.store.run(taken.run_id)).result


async def test_a_model_removed_while_a_run_needs_it_is_named_in_the_result(eng):
    from app.local.agents.models import LocalModel, ModelFailed

    client = LocalModel(Config())
    client.transport = httpx.MockTransport(lambda _req: httpx.Response(404, json={"error": "model not found"}))
    with pytest.raises(ModelFailed) as err:
        await client.complete("lamp:12b", [], max_tokens=5, timeout_s=5)
    eng.model(err.value)
    run = await eng.ask("a line about lamps")
    assert (run.state, run.error_code) == (r.FAILED, "model_not_installed")
    assert " ".join(x.text for x in (await delivery.result(eng.app, run)).sentences) == delivery.NO_MODEL_LINE
