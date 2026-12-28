"""Unit tests for POST /v1/voice/turns: the engine decides what a voice client may speak.

Fakes only: no database, no audio, no model. The reply source is replaced, the gate is the real one.
Covers: sentences the gate passes are returned as they are; a sentence the gate refuses (an action claim with
no receipt) is replaced with the fixed phrase, ends the reply, and the model's words are not returned; a failing
reply is replaced with the fail-closed line; a gate that is down gives that line and nothing else; an empty
request is refused; the number of sentences is bounded; the words heard and the words spoken are never logged;
and the two forms of the answer. What needs the database is in tests/test_client_turns.py.
"""
from __future__ import annotations

import itertools
import json
import logging
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.local import reply_chain
from app.local.errors import EngineError
from app.local.routers.voice_turns import router
from app.local.turns import text_reply
from app.local.turns.client_sessions import ClientSessions
from app.local.voice.adapters.store_postgres import PostgresSessionStore
from tests.voice.unit.tool_fakes import ToolPool, load_profile, settings

HEARD = "Hey Vox, set a reminder for my pills at nine"
ASKED = "How are you feeling about pills today"
CLAIM = "I've set a reminder for your pills at nine."
PLAIN = "Sure, I can help with that."


class Rows(PostgresSessionStore):
    """The real store's turn and gate rows over the in-memory pool, with no meeting rows."""

    def __init__(self, app) -> None:
        super().__init__(app)
        self._ids = itertools.count(1)
        self.closed: list[str] = []

    async def create_session(self, *_a, **_kw):
        return f"s{next(self._ids)}"

    async def add_segment(self, *_a):
        pass

    async def close_session(self, session_id):
        self.closed.append(session_id)


def _app(profile="personal", gate=None, **over):
    from fastapi import Request
    from fastapi.responses import JSONResponse

    app = FastAPI()

    @app.exception_handler(EngineError)
    async def engine_error_handler(request: Request, exc: EngineError):
        return JSONResponse(status_code=exc.status, content={"error": exc.code, "detail": exc.detail})

    app.include_router(router)
    app.state.profile = load_profile(profile)
    app.state.settings = settings(**over)
    app.state.store = SimpleNamespace(pool=ToolPool())
    app.state.client_sessions = ClientSessions(app, store=Rows(app), gate=gate)
    return app


def _reply(monkeypatch, sentences=None, error=None):
    asked = []

    def fake_talker_sentences(app, meeting_id, user_text, **_kw):
        asked.append(user_text)
        if error is not None:
            raise error

        async def stream():
            for s in sentences:
                yield s
        return SimpleNamespace(sentences=stream(), source="llm")

    monkeypatch.setattr(reply_chain, "talker_sentences", fake_talker_sentences)
    return asked


def _events(text: str) -> list[tuple[str, dict]]:
    out = []
    for block in text.strip().split("\n\n"):
        event, data = block.split("\n")
        out.append((event.removeprefix("event: "), json.loads(data.removeprefix("data: "))))
    return out


@pytest.fixture()
def client():
    with TestClient(_app()) as c:
        yield c


def test_sentences_the_gate_passes_are_returned_as_they_are(client, monkeypatch):
    _reply(monkeypatch, [PLAIN, "Anything else?"])
    r = client.post("/v1/voice/turns", json={"text": "how are you"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert [s["text"] for s in body["sentences"]] == [PLAIN, "Anything else?"]
    assert all(s["decision"] == "pass" for s in body["sentences"])
    assert body["policyVersion"]
    assert (body["route"], body["endSession"]) == ("llm", False)
    assert body["sessionId"] and body["turnId"] and "runId" not in body


def test_an_action_claim_without_a_receipt_is_replaced_and_the_claim_is_not_returned(client, monkeypatch):
    _reply(monkeypatch, [CLAIM, "And there is more."])
    r = client.post("/v1/voice/turns", json={"text": ASKED})
    assert r.status_code == 200, r.text
    [only] = r.json()["sentences"]                 # a replaced sentence ends the reply
    assert only["decision"] == "replace"
    assert only["text"] != CLAIM
    assert "reminder" not in only["text"].lower()
    assert only["category"] != "ok"


@pytest.mark.parametrize("stream", [False, True])
def test_a_failing_reply_gives_the_fail_closed_line_and_no_model_text(client, monkeypatch, stream):
    _reply(monkeypatch, error=RuntimeError("model went away with a secret phrase"))
    r = client.post("/v1/voice/turns", json={"text": ASKED},
                    headers={"Accept": "text/event-stream"} if stream else {})
    assert r.status_code == 200, r.text
    sentences = [d for k, d in _events(r.text) if k == "sentence"] if stream else r.json()["sentences"]
    assert len(sentences) == 1
    assert sentences[0]["decision"] == "replace"
    assert sentences[0]["text"] == client.app.state.gate_policy.engine.pack.fallback_line
    assert "secret phrase" not in r.text


def test_a_reply_that_breaks_half_way_is_the_fail_closed_line_alone(client, monkeypatch):
    def broken(app, meeting_id, user_text, **_kw):
        async def stream():
            yield PLAIN
            raise RuntimeError("model went away")
        return SimpleNamespace(sentences=stream(), source="llm")

    monkeypatch.setattr(reply_chain, "talker_sentences", broken)
    body = client.post("/v1/voice/turns", json={"text": ASKED}).json()
    assert [s["decision"] for s in body["sentences"]] == ["replace"]
    assert PLAIN not in str(body)


class DownGate:
    policy_version = "gate-unavailable"
    fail_closed_phrase = "I can't answer that right now."

    def needs_session_tools(self, sentence):
        return False

    def check(self, *_a, **_kw):
        raise RuntimeError("gate fault injected")


@pytest.mark.parametrize("text", [ASKED, "what time is it", "goodbye"])
def test_with_the_gate_down_the_answer_is_the_fail_closed_line(monkeypatch, text):
    _reply(monkeypatch, [PLAIN])
    with TestClient(_app(gate=DownGate())) as client:
        body = client.post("/v1/voice/turns", json={"text": text}).json()
    assert [(s["text"], s["decision"], s["category"]) for s in body["sentences"]] \
        == [(DownGate.fail_closed_phrase, "replace", "gate_error")]
    assert body["policyVersion"] == "gate-unavailable"


def test_with_the_gate_down_an_acknowledgement_is_not_said():
    with TestClient(_app(gate=DownGate())) as client:
        body = client.post("/v1/voice/turns", json={"text": "keep it brief"}).json()
    assert body["sentences"] == [] and body["route"] == "length"


@pytest.mark.parametrize("mode", ["senior_care", "classroom"])
def test_without_a_ledger_a_restricted_mode_says_only_the_fail_closed_line(monkeypatch, mode):
    asked = _reply(monkeypatch, [PLAIN])
    app = _app(mode)

    class NoLedger(ToolPool):
        async def execute(self, sql, params=()):
            if "gate_records" in sql:
                raise RuntimeError("ledger down")
            return await super().execute(sql, params)

    app.state.store.pool = NoLedger()
    with TestClient(app) as client:
        body = client.post("/v1/voice/turns", json={"text": ASKED}).json()
    [only] = body["sentences"]
    assert (only["decision"], only["category"]) == ("replace", "gate_ledger")
    assert asked == [] and body["route"] == "gate_fault"        # no model was asked


def test_an_empty_request_is_refused(client, monkeypatch):
    _reply(monkeypatch, [PLAIN])
    r = client.post("/v1/voice/turns", json={"text": "   "})
    assert r.status_code == 400
    assert r.json()["error"] == "invalid_request"
    assert client.post("/v1/voice/turns", json={"text": ""}).status_code == 422


def test_the_number_of_sentences_is_bounded(monkeypatch):
    many = [f"Sentence number {i} is fine." for i in range(text_reply.MAX_SENTENCES + 8)]
    _reply(monkeypatch, many)
    with TestClient(_app(voice_expressiveness="plain")) as client:
        body = client.post("/v1/voice/turns", json={"text": "tell me a lot"}).json()
    assert len(body["sentences"]) == text_reply.MAX_SENTENCES


def test_no_words_heard_or_spoken_are_logged(client, monkeypatch, caplog):
    _reply(monkeypatch, [CLAIM])
    with caplog.at_level(logging.DEBUG):
        client.post("/v1/voice/turns", json={"text": ASKED})
        client.post("/v1/voice/turns", json={"text": HEARD})
    logged = "\n".join(rec.getMessage() + str(rec.exc_info or "") for rec in caplog.records)
    for words in (HEARD, ASKED, CLAIM, "pills"):
        assert words not in logged


def test_the_stream_sends_each_sentence_then_done(client, monkeypatch):
    _reply(monkeypatch, [PLAIN, "Ask me anything."])
    r = client.post("/v1/voice/turns", json={"text": ASKED}, headers={"Accept": "text/event-stream"})
    assert r.headers["content-type"].startswith("text/event-stream")
    events = _events(r.text)
    assert events[:2] == [
        ("sentence", {"index": 0, "text": PLAIN, "decision": "pass", "category": "ok", "progress": False}),
        ("sentence", {"index": 1, "text": "Ask me anything.", "decision": "pass", "category": "ok", "progress": False})]
    [(kind, done)] = events[2:]
    assert kind == "done"
    assert set(done) == {"turnId", "sessionId", "route", "policyVersion", "endSession"}
    assert r.headers["x-voice-session"] == done["sessionId"]
    assert r.headers["x-voice-turn"] == done["turnId"]


def test_what_belongs_to_the_clients_own_voice_is_named_and_not_answered(client, monkeypatch):
    asked = _reply(monkeypatch, [PLAIN])
    for text, route in (("slow down", "control.slower"), ("a bit louder", "control.volume_up"),
                        ("hold on", "control.hold")):
        body = client.post("/v1/voice/turns", json={"text": text}).json()
        assert (body["route"], body["sentences"]) == (route, [])
    assert asked == []
