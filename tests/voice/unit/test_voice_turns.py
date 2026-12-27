"""Unit tests for POST /v1/voice/turns: the engine decides what a voice client may speak.

Fakes only: no database, no audio, no model. The reply source is replaced, the gate is the real one.
Covers: sentences the gate passes are returned as they are; a sentence the gate refuses (an action claim with
no receipt) is replaced with the fixed phrase and the model's words are not returned; a failing reply is
replaced with the fail-closed line; an empty request is refused; the number of sentences is bounded; the
words heard and the words spoken are never logged.
"""
from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.local.errors import EngineError
from app.local.routers import voice_turns
from app.local.routers.voice_turns import router

HEARD = "Hey Vox, set a reminder for my pills at nine"
CLAIM = "I've set a reminder for your pills at nine."
PLAIN = "Sure, I can help with that."


def _app(profile=None):
    from fastapi import Request
    from fastapi.responses import JSONResponse

    app = FastAPI()

    @app.exception_handler(EngineError)
    async def engine_error_handler(request: Request, exc: EngineError):
        return JSONResponse(status_code=exc.status, content={"error": exc.code, "detail": exc.detail})

    app.include_router(router)
    app.state.profile = profile
    app.state.settings = SimpleNamespace(voice_reply_model="llama3.2")
    return app


def _reply(monkeypatch, sentences=None, error=None):
    def fake_talker_sentences(app, meeting_id, user_text, **_kw):
        assert meeting_id is None
        if error is not None:
            raise error

        async def stream():
            for s in sentences:
                yield s
        return SimpleNamespace(sentences=stream(), source="fake")

    monkeypatch.setattr(voice_turns, "talker_sentences", fake_talker_sentences)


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


def test_an_action_claim_without_a_receipt_is_replaced_and_the_claim_is_not_returned(client, monkeypatch):
    _reply(monkeypatch, [CLAIM])
    r = client.post("/v1/voice/turns", json={"text": HEARD})
    assert r.status_code == 200, r.text
    [only] = r.json()["sentences"]
    assert only["decision"] == "replace"
    assert only["text"] != CLAIM
    assert "reminder" not in only["text"].lower()
    assert only["category"] != "ok"


def test_a_failing_reply_gives_the_fail_closed_line_and_no_model_text(client, monkeypatch):
    _reply(monkeypatch, error=RuntimeError("model went away with a secret phrase"))
    r = client.post("/v1/voice/turns", json={"text": HEARD})
    assert r.status_code == 200, r.text
    sentences = r.json()["sentences"]
    assert len(sentences) == 1
    assert sentences[0]["decision"] == "replace"
    assert "secret phrase" not in r.text


def test_an_empty_request_is_refused(client, monkeypatch):
    _reply(monkeypatch, [PLAIN])
    r = client.post("/v1/voice/turns", json={"text": "   "})
    assert r.status_code == 400
    assert r.json()["error"] == "invalid_request"
    assert client.post("/v1/voice/turns", json={"text": ""}).status_code == 422


def test_the_number_of_sentences_is_bounded(client, monkeypatch):
    many = [f"Sentence number {i} is fine." for i in range(voice_turns.MAX_SENTENCES + 8)]
    _reply(monkeypatch, many)
    body = client.post("/v1/voice/turns", json={"text": "tell me a lot"}).json()
    assert len(body["sentences"]) == voice_turns.MAX_SENTENCES


def test_no_words_heard_or_spoken_are_logged(client, monkeypatch, caplog):
    _reply(monkeypatch, [CLAIM])
    with caplog.at_level(logging.DEBUG):
        client.post("/v1/voice/turns", json={"text": HEARD})
    logged = "\n".join(rec.getMessage() for rec in caplog.records)
    assert HEARD not in logged
    assert CLAIM not in logged
