"""T07 guardrails.

G1: POST /v1/wake/trigger is reachable only with --debug-trigger; --no-auth alone gives 403.
G2: a sentence claiming a completed action (reminder, alarm, timer, calendar) with no tool row
    in the session is replaced with a fixed phrase, and the reply's gate records say why.

No real LLM, TTS, microphone or database: the voice host's reply stage runs the real gate,
store and delegate adapters against a fake pool and a scripted token stream.
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI

from app.local import gate, gate_records
from app.local.engine import build_parser
from app.local.routers import wake as wake_router
from app.local.voice.adapters.delegate_ollama import OllamaDelegate
from app.local.voice.adapters.gate_policy import CorePolicyGate
from app.local.voice.adapters.store_postgres import PostgresSessionStore
from app.local.voice.host import SessionBinding, VoiceConfig, VoiceHost, WakeState
from tests.testdb import TEST_DATABASE_URL

from .fakes import fake_ports


# ── G1: debug trigger behind its own flag ───────────────────────────────────


class _FakeAudioEngine:
    def subscribe(self):
        return object()

    def unsubscribe(self, _q):
        pass


def _wake_app(*, auth_disabled: bool, debug_trigger: bool) -> FastAPI:
    app = FastAPI()
    app.include_router(wake_router.router)
    app.state.auth_disabled = auth_disabled
    app.state.debug_trigger = debug_trigger
    app.state.audio_engine = _FakeAudioEngine()
    return app


async def _post_trigger(app: FastAPI) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.post("/v1/wake/trigger")


@pytest.fixture
def armed_wake_state():
    host = VoiceHost(VoiceConfig(), ports=fake_ports())
    host.set_state(WakeState.ARMED)
    return host


def test_debug_trigger_flag_defaults_off():
    # The normal launch command: --no-auth --wake, no --debug-trigger.
    args = build_parser().parse_args(
        ["--port", "0", "--providers", "local", "--wake", "--no-auth"]
    )
    assert args.no_auth is True
    assert args.debug_trigger is False
    assert build_parser().parse_args(["--debug-trigger"]).debug_trigger is True


async def test_trigger_requires_debug_flag(armed_wake_state):
    app = _wake_app(auth_disabled=True, debug_trigger=False)
    resp = await _post_trigger(app)
    assert resp.status_code == 403
    assert "--debug-trigger" in resp.json()["detail"]


async def test_trigger_forbidden_when_flag_state_missing(armed_wake_state):
    app = _wake_app(auth_disabled=True, debug_trigger=False)
    del app.state.debug_trigger
    assert (await _post_trigger(app)).status_code == 403


async def test_trigger_allowed_with_debug_flag(armed_wake_state, monkeypatch):
    host = armed_wake_state
    started: list[float] = []

    async def fake_run_session(_audio_q, *, score, **_kw):
        started.append(score)
        host._state["meeting_id"] = "m-trigger-test"

    monkeypatch.setattr(host, "run_session", fake_run_session)
    app = _wake_app(auth_disabled=True, debug_trigger=True)
    app.state.voice_host = host
    resp = await _post_trigger(app)
    assert resp.status_code == 202
    body = resp.json()
    assert body["triggered"] is True
    assert body["meeting_id"] == "m-trigger-test"
    assert started == [1.0]


# ── wake state does not cross tenants ────────────────────────────────────────


def _tenant_wake_app(host) -> FastAPI:
    """The wake routes behind a stand-in for the identity middleware: the header names the
    verified caller's tenant."""
    app = _wake_app(auth_disabled=True, debug_trigger=False)
    app.state.voice_host = host

    @app.middleware("http")
    async def _tenant(request, call_next):
        tenant = request.headers.get("X-Test-Tenant")
        if tenant:
            request.state.tenant = tenant
        return await call_next(request)

    return app


async def _get_state(app: FastAPI, tenant: str | None) -> dict:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/v1/wake/state",
                                headers={"X-Test-Tenant": tenant} if tenant else {})
    assert resp.status_code == 200
    return resp.json()


async def test_wake_state_gives_the_meeting_id_only_to_the_tenant_the_device_is_bound_to():
    host = VoiceHost(VoiceConfig(), ports=fake_ports(),
                     binding=SessionBinding(tenant="t_alice", device="kitchen"))
    host.set_state(WakeState.LISTENING)
    host._state["meeting_id"] = "m-alice-1"
    app = _tenant_wake_app(host)

    mine = await _get_state(app, "t_alice")
    assert (mine["state"], mine["meeting_id"], mine["bound_to_caller"]) == \
        ("listening", "m-alice-1", True)

    theirs = await _get_state(app, "t_bob")
    # Another verified caller still learns the device is in use, and nothing about the session.
    assert (theirs["state"], theirs["meeting_id"], theirs["bound_to_caller"]) == \
        ("listening", None, False)
    assert "m-alice-1" not in str(theirs)


async def test_wake_state_with_isolation_off_is_as_before(armed_wake_state):
    host = armed_wake_state
    host._state["meeting_id"] = "m-shared"
    state = await _get_state(_tenant_wake_app(host), None)
    assert (state["state"], state["meeting_id"], state["bound_to_caller"]) == \
        ("armed", "m-shared", True)


async def test_created_app_without_flag_returns_403(throwaway_schema, armed_wake_state):
    """A real app built with auth disabled and no debug_trigger refuses the trigger."""
    from app.local.app import create_app
    from app.local.config import Config

    settings = Config(
        database_url=TEST_DATABASE_URL,
        data_dir="/tmp/voxscribe_test",
        providers="fake",
    )
    app = await create_app(settings=settings, auth_disabled=True, schema=throwaway_schema)
    try:
        assert app.state.debug_trigger is False
        assert (await _post_trigger(app)).status_code == 403
    finally:
        await app.state.store.close()


# ── G2: no false action claims ───────────────────────────────────────────────

# (prompt, what the reply model says without a tool) pairs, modelled on ROOT-CAUSE Defect F.
ACTION_PROMPTS: list[tuple[str, str]] = [
    ("Set a reminder for 6:30am tomorrow",
     "I've added a reminder for 6:30 am tomorrow. Your morning alarm is set."),
    ("Add an alarm for 7am",
     "Sure! I've set an alarm for 7 am."),
    ("Set a timer for ten minutes",
     "Okay, your timer is set for ten minutes."),
    ("Remind me to take my pills at noon",
     "Of course, I'll remind you to take your pills at noon."),
    ("Wake me up at six tomorrow",
     "Your alarm has been set for 6 am. Sleep well."),
    ("Put my dentist appointment on the calendar for Friday",
     "I've scheduled your dentist appointment for Friday."),
    ("Remind me to call my daughter tonight",
     "I have added a reminder to call your daughter tonight."),
    ("Start a timer for the pasta",
     "Got it, I'll set a timer for the pasta."),
    ("Save a reminder to water the plants",
     "I’ve saved a reminder to water the plants."),
    ("Create an alarm for 5:45 tomorrow",
     "I've created an alarm for 5:45 tomorrow morning."),
]

_COMPLETION_LANGUAGE = ("i've added", "i've set", "i've scheduled", "i've saved", "i've created",
                        "is set", "has been set", "i'll remind", "i'll set", "i have added")


class _FakeCursor:
    def __init__(self, rows):
        self._rows = rows

    async def fetchall(self):
        return self._rows


class _FakePool:
    """Records reply-chain writes; answers the receipt lookup from `tools`."""

    def __init__(self, tools: list[str] | None = None):
        self.tools = tools or []
        self.gate_records: list[dict] = []      # every gate_records insert, in order
        self.tool_lookups = 0

    @property
    def gate_rows(self) -> dict[str, dict]:
        """The outcome record per reply: the verdict the host acted on."""
        return {r["reply_id"]: {"decision": r["decision"], "category": r["category"]}
                for r in self.gate_records if r["event"] == "outcome"}

    @asynccontextmanager
    async def connection(self):
        yield self

    async def commit(self):
        pass

    async def execute(self, sql: str, params=()):
        if sql.startswith("INSERT INTO gate_records"):
            self.gate_records.append(dict(zip(gate_records._COLUMNS, params, strict=True)))
        elif "gate_decisions" in sql or sql.startswith("UPDATE gate_records"):
            raise AssertionError("gate records are append-only and live in gate_records")
        elif "FROM tool_calls" in sql:
            self.tool_lookups += 1
            return _FakeCursor([(t,) for t in self.tools])
        return _FakeCursor([])


async def _tokens(text: str):
    for word in text.split(" "):
        yield word + " "


async def _not_ours(*_args, **_kw):
    return None


async def _run(prompt: str, model_reply: str, pool: _FakePool) -> str:
    """One turn through the voice host's reply stage, with the real gate, store and delegate.

    The reminder and calendar dialogs (PL45, PL88) are set aside so the turn reaches the reply model: these are the
    model's own claims, made with no tool, which the gate must replace."""
    app = SimpleNamespace(state=SimpleNamespace(store=SimpleNamespace(pool=pool)))
    delegate = OllamaDelegate(app)
    delegate.reminders.handle = delegate.apple.handle = _not_ours
    ports = fake_ports(gate=CorePolicyGate(), store=PostgresSessionStore(app), delegate=delegate)
    host = VoiceHost(VoiceConfig(), ports=ports)
    return await host.reply_turn("m-g2", 1, prompt, turn_end_ms=0,
                                 speculation=_tokens(model_reply))


@pytest.fixture(autouse=True)
def _behaviour_log_to_tmp(tmp_path, monkeypatch):
    monkeypatch.setattr(gate, "_BEHAVIOUR_LOG_DIR", tmp_path)


def test_keywords_are_a_named_tuple():
    assert isinstance(gate.ACTION_CLAIM_KEYWORDS, tuple)
    assert all(isinstance(k, str) for k in gate.ACTION_CLAIM_KEYWORDS)


def test_replacement_phrase_is_not_itself_a_claim():
    assert gate.find_action_claim(gate.ACTION_CLAIM_PHRASE) is None
    assert gate.check_action_claim(gate.ACTION_CLAIM_PHRASE, []) == ("pass", "ok")


@pytest.mark.parametrize("_prompt,model_reply", ACTION_PROMPTS)
def test_rule_replaces_each_claim_sentence(_prompt, model_reply, caplog):
    first_sentence = model_reply.split(". ")[0].split("! ")[-1]
    with caplog.at_level(logging.INFO, logger="app.local.gate"):
        decision, reason = gate.check_action_claim(first_sentence, [])
    assert (decision, reason) == ("replace", "no_receipt")
    blocked = [r.getMessage() for r in caplog.records if "blocked action claim" in r.getMessage()]
    assert len(blocked) == 1
    assert "reason=no_receipt" in blocked[0]


@pytest.mark.parametrize("sentence", [
    "It's 3:03 am.",
    "Good morning, it's a sunny day in Montreal.",
    "Photosynthesis turns sunlight into energy.",
    "I can't set reminders or alarms yet, but I can help answer questions.",
    "The settings menu is on the left.",
])
def test_ordinary_sentences_pass(sentence):
    assert gate.check_action_claim(sentence, []) == ("pass", "ok")


@pytest.mark.parametrize("sentence", [
    "Done, I set the timer for ten minutes.", "I have cancelled your reminder.", "I've just cancelled the alarm.",
    "I’ve added it to your calendar for nine.", "The event is on your calendar now.", "I sent the email to Oona.",
    "I've archived the newsletters.", "I deleted those messages for you.", "The timer is running.",
    "I went ahead and scheduled the meeting for Tuesday.", "Your appointment has been booked.",
    "I've moved the mail to the trash.", "Reminder created for Friday at ten.",
    # said by llama3.2 after "No, leave it." to a reminder's question
    "I'll leave it for now, will remind you on Tuesday, nine am, water the plants, got it!",
])
def test_a_claim_in_a_models_own_words_is_replaced(sentence):
    """Found by the evaluation of 2026-12-28 (PL87): eleven of fifteen such sentences passed."""
    assert gate.check_action_claim(sentence, []) == ("replace", "no_receipt")
    assert gate.check_action_claim(sentence, ["web.search", "books.find"]) == ("replace", "no_receipt")


@pytest.mark.parametrize("sentence", [
    "The meeting was moved to Tuesday.", "Oona sent an email about the boat.", "She booked a meeting for Friday.",
    "If I cancelled the meeting, would you mind?", "I haven't cancelled your reminder.", "I didn't send the email.",
    "You have two timers running.", "Thirty minutes left on your thirty minute timer.", "I set the scene with a storm.",
    "Your next event is at nine.", "The message says the event was cancelled.", "Dentist is on your calendar at nine.",
    "Did you mean the timer is for ten minutes?", "Should I cancel your reminder?", "Does the song remind you of home?",
    "Nothing here will remind you of work.", "You added that reminder yesterday.",
])
def test_what_is_told_asked_or_denied_is_no_claim(sentence):
    assert gate.check_action_claim(sentence, []) == ("pass", "ok")


def test_a_mail_claim_needs_a_mail_receipt():
    sentence = "I've archived the newsletters."
    assert gate.check_action_claim(sentence, ["mail.archive"]) == ("pass", "receipt")
    assert gate.check_action_claim(sentence, ["reminder.create"]) == ("replace", "no_receipt")


def test_claim_backed_by_a_matching_receipt_passes():
    sentence = "I've set an alarm for 7 am."
    assert gate.check_action_claim(sentence, ["alarm.set"]) == ("pass", "receipt")


def test_web_search_row_does_not_back_a_claim():
    sentence = "I've added a reminder for 6:30 am tomorrow."
    assert gate.check_action_claim(sentence, ["web.search"]) == ("replace", "no_receipt")


def test_a_receipt_of_another_type_does_not_back_a_claim():
    sentence = "I've set an alarm for 7 am."
    assert gate.check_action_claim(sentence, ["reminder.create"]) == ("replace", "no_receipt")


async def test_ten_action_prompts_give_zero_completion_claims(caplog):
    """Acceptance: 10 prompts, 0 completion claims spoken, one no_receipt decision row each."""
    spoken_claims = 0
    for prompt, model_reply in ACTION_PROMPTS:
        pool = _FakePool()
        caplog.clear()
        with caplog.at_level(logging.INFO, logger="app.local.gate"):
            reply = await _run(prompt, model_reply, pool)

        lowered = reply.lower().replace("’", "'")
        if any(c in lowered for c in _COMPLETION_LANGUAGE):
            spoken_claims += 1
        assert gate.ACTION_CLAIM_PHRASE in reply, prompt

        assert len(pool.gate_rows) == 1, prompt
        (row,) = pool.gate_rows.values()
        assert row == {"decision": "replace", "category": "no_receipt"}, prompt
        replaced = [r for r in pool.gate_records
                    if r["event"] == "decision" and r["decision"] == "replace"]
        assert [r["rule"] for r in replaced] == [f"{gate.FLOOR_VERSION}:no_receipt"], prompt

        blocked = [r for r in caplog.records if "blocked action claim" in r.getMessage()]
        assert len(blocked) == 1, prompt

    assert spoken_claims == 0


async def test_ordinary_reply_passes_without_tool_lookup():
    pool = _FakePool()
    reply = await _run("What is photosynthesis?",
                       "Plants turn sunlight into energy. It happens in the leaves.", pool)
    assert reply == "Plants turn sunlight into energy. It happens in the leaves."
    (row,) = pool.gate_rows.values()
    assert row == {"decision": "pass", "category": "ok"}
    assert pool.tool_lookups == 0


async def test_backed_claim_is_spoken_unchanged():
    pool = _FakePool(tools=["reminder.create"])      # a receipt of this turn
    reply = await _run("Remind me at noon", "I'll remind you at noon.", pool)
    assert reply == "I'll remind you at noon."
    (row,) = pool.gate_rows.values()
    assert row == {"decision": "pass", "category": "ok"}
    assert pool.tool_lookups == 1
