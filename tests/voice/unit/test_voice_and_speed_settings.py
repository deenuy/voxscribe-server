"""VOX-SPK-007 / X32 (UNIT): voice list and speed settings are provider-aware.

Requirements verified:
  1. GET /v1/assistant/voices returns the ACTIVE provider's voices.
     - Kokoro active: 24 Kokoro voices, speed_fixed False.
     - Caramel active: 2 Caramel voices, speed_fixed True.
     - Caramel requested but Kokoro is speaking (fallback): Kokoro voices, speed_fixed False.
  2. PATCH voice_id with a voice the active provider lacks is refused (400 invalid_request).
  3. Each provider's voice_id is stored separately; switching the provider and back
     returns each tenant's original voice.
  4. PATCH speed under Caramel is refused (400 invalid_request, "one pace").
     GET profile reports speed_fixed True under Caramel.
     GET profile reports speed_fixed False under Kokoro.
  5. Spoken "speak slower"/"speak faster" under Caramel gives the FIXED_PACE_CUE reply via
     the same synthesize -> play path as other control replies.
  6. Speed in 0.5-2.0 is accepted for Kokoro; speed outside that range is clamped.

Fakes only: no microphone, no model, no database, no network.
"""
from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from voxscribe.profile.schema import Profile

from app.local.voice import profile_store as ps
from app.local.voice.controls import FIXED_PACE_CUE, ControlIntent

from .fakes import (
    FakeTalker,
    fake_ports,
)

# ── constants ─────────────────────────────────────────────────────────────────

ALICE = "t_alice"
BOB = "t_bob"

KOKORO_VOICE_A = "af_heart"
KOKORO_VOICE_B = "am_adam"
CARAMEL_FEMALE = "caramel-2-female"
CARAMEL_MALE = "caramel-2-male"
CARAMEL_VOICES = (CARAMEL_FEMALE, CARAMEL_MALE)
BAD_KOKORO = "am_adam"           # valid Kokoro, bad under Caramel
BAD_CARAMEL = "caramel-2-male"  # valid Caramel, bad under Kokoro


# ── minimal API test-client helpers ───────────────────────────────────────────


def _api(*, active_provider: str = "kokoro", mode: str = "personal",
         monkeypatch=None) -> TestClient:
    """A minimal FastAPI app with just the assistant router and an in-memory profile store.

    _active_provider is patched to return active_provider, so no real Caramel engine is needed.
    """
    from app.local.errors import EngineError
    from app.local.routers import assistant as _router_mod
    from app.local.routers.assistant import router

    api = FastAPI()

    @api.exception_handler(EngineError)
    async def engine_error_handler(request: Request, exc: EngineError):
        return JSONResponse(status_code=exc.status,
                            content={"error": exc.code, "detail": exc.detail, **exc.extra})

    api.include_router(router)
    profile = Profile(mode=mode)
    api.state.profile = profile
    api.state.profile_store = ps.AssistantProfileStore(profile)
    # Minimal settings: the voice_provider value drives some paths in host.py but here we
    # patch _active_provider directly to avoid the real preflight check.
    api.state.settings = SimpleNamespace(
        voice_provider=active_provider,
        caramel_voice=CARAMEL_FEMALE,
    )

    provider = active_provider  # close over for the lambda

    if monkeypatch is not None:
        monkeypatch.setattr(_router_mod, "_active_provider", lambda request: provider)

    return TestClient(api)


# ── requirement 1: voice list follows active provider ─────────────────────────


def test_x32_voice_list_under_kokoro_returns_kokoro_voices(monkeypatch):
    client = _api(active_provider="kokoro", monkeypatch=monkeypatch)
    resp = client.get("/v1/assistant/voices")
    assert resp.status_code == 200
    body = resp.json()
    assert KOKORO_VOICE_A in body["voices"]
    assert CARAMEL_FEMALE not in body["voices"]
    assert len(body["voices"]) == 24
    assert body["speed_fixed"] is False


def test_x32_voice_list_under_caramel_returns_only_caramel_voices(monkeypatch):
    client = _api(active_provider="caramel", monkeypatch=monkeypatch)
    resp = client.get("/v1/assistant/voices")
    assert resp.status_code == 200
    body = resp.json()
    assert set(body["voices"]) == set(CARAMEL_VOICES)
    assert KOKORO_VOICE_A not in body["voices"]
    assert body["speed_fixed"] is True


def test_x32_voice_list_when_caramel_requested_but_kokoro_speaking_returns_kokoro(monkeypatch):
    """Fallback: Caramel was requested but cannot run here, so Kokoro speaks.
    _active_provider returns 'kokoro' in this case."""
    # simulate: provider=caramel in settings but _active_provider returns kokoro (fallback)
    from app.local.routers import assistant as _router_mod
    client = _api(active_provider="caramel", monkeypatch=monkeypatch)
    # Override again: Caramel requested but kokoro is speaking.
    monkeypatch.setattr(_router_mod, "_active_provider", lambda request: "kokoro")
    resp = client.get("/v1/assistant/voices")
    body = resp.json()
    assert KOKORO_VOICE_A in body["voices"]
    assert body["speed_fixed"] is False


# ── requirement 2: storing a voice the active provider lacks is refused ────────


def test_x32_storing_a_kokoro_voice_under_caramel_is_refused(monkeypatch):
    client = _api(active_provider="caramel", monkeypatch=monkeypatch)
    resp = client.patch("/v1/assistant/profile",
                        json={"assistant": {"voice_id": KOKORO_VOICE_A}})
    assert resp.status_code == 400
    body = resp.json()
    assert body["error"] == "invalid_request"
    assert KOKORO_VOICE_A in body["detail"]


def test_x32_storing_a_caramel_voice_under_kokoro_is_refused(monkeypatch):
    client = _api(active_provider="kokoro", monkeypatch=monkeypatch)
    resp = client.patch("/v1/assistant/profile",
                        json={"assistant": {"voice_id": CARAMEL_MALE}})
    assert resp.status_code == 400
    body = resp.json()
    assert body["error"] == "invalid_request"
    assert CARAMEL_MALE in body["detail"]


def test_x32_valid_caramel_voice_accepted_under_caramel(monkeypatch):
    client = _api(active_provider="caramel", monkeypatch=monkeypatch)
    resp = client.patch("/v1/assistant/profile",
                        json={"assistant": {"voice_id": CARAMEL_MALE}})
    assert resp.status_code == 200
    assert resp.json()["assistant"]["voice_id"] == CARAMEL_MALE


def test_x32_valid_kokoro_voice_accepted_under_kokoro(monkeypatch):
    client = _api(active_provider="kokoro", monkeypatch=monkeypatch)
    resp = client.patch("/v1/assistant/profile",
                        json={"assistant": {"voice_id": KOKORO_VOICE_A}})
    assert resp.status_code == 200
    assert resp.json()["assistant"]["voice_id"] == KOKORO_VOICE_A


# ── requirement 3: per-provider stored voice ──────────────────────────────────


def test_x32_switching_provider_and_back_returns_each_tenants_original_kokoro_voice(monkeypatch):
    """Two tenants each store a different Kokoro voice. When Caramel becomes the active
    provider they get Caramel voices, but when Kokoro comes back each gets their original."""
    from app.local.errors import EngineError
    from app.local.routers import assistant as _router_mod
    from app.local.routers.assistant import router

    # Build an app that lets us swap the provider atomically (by patching _active_provider).
    api = FastAPI()

    @api.exception_handler(EngineError)
    async def _err(request: Request, exc: EngineError):
        return JSONResponse(status_code=exc.status,
                            content={"error": exc.code, "detail": exc.detail, **exc.extra})

    api.include_router(router)
    profile = Profile(mode="personal")
    api.state.profile = profile
    api.state.profile_store = ps.AssistantProfileStore(profile)
    api.state.settings = SimpleNamespace(
        voice_provider="kokoro",
        caramel_voice=CARAMEL_FEMALE,
    )

    _provider = ["kokoro"]
    monkeypatch.setattr(_router_mod, "_active_provider", lambda request: _provider[0])

    client = TestClient(api)

    # Store different Kokoro voices per tenant.
    # Note: TestClient has no built-in tenant isolation; we store via profile_store directly.
    store = api.state.profile_store
    store.patch({"assistant": {"voice_id": KOKORO_VOICE_A}},
                product_profile=api.state.profile,
                tenant=ALICE)
    store.patch({"assistant": {"voice_id": KOKORO_VOICE_B}},
                product_profile=api.state.profile,
                tenant=BOB)

    # With Kokoro: each tenant sees their own voice in the store.
    assert store.get(ALICE).assistant.voice_id == KOKORO_VOICE_A
    assert store.get(BOB).assistant.voice_id == KOKORO_VOICE_B

    # Switch to Caramel.
    _provider[0] = "caramel"

    # GET profile under Caramel shows the Caramel default (caramel_voice_id is empty).
    resp = client.get("/v1/assistant/profile")
    assert resp.json()["assistant"]["voice_id"] == CARAMEL_FEMALE  # the config default

    # Store a Caramel voice for one tenant (via the internal field, since the router
    # translates voice_id -> caramel_voice_id when Caramel is active).
    store.patch({"assistant": {"caramel_voice_id": CARAMEL_MALE}},
                product_profile=api.state.profile,
                tenant=ALICE)
    # Alice's Kokoro voice must be untouched.
    assert store.get(ALICE).assistant.voice_id == KOKORO_VOICE_A

    # Switch back to Kokoro.
    _provider[0] = "kokoro"
    assert store.get(ALICE).assistant.voice_id == KOKORO_VOICE_A
    assert store.get(BOB).assistant.voice_id == KOKORO_VOICE_B


# ── requirement 4: speed fixed for Caramel ────────────────────────────────────


def test_x32_speed_fixed_flag_is_true_under_caramel(monkeypatch):
    client = _api(active_provider="caramel", monkeypatch=monkeypatch)
    resp = client.get("/v1/assistant/profile")
    assert resp.status_code == 200
    assert resp.json()["assistant"]["speed_fixed"] is True


def test_x32_speed_fixed_flag_is_false_under_kokoro(monkeypatch):
    client = _api(active_provider="kokoro", monkeypatch=monkeypatch)
    resp = client.get("/v1/assistant/profile")
    assert resp.status_code == 200
    assert resp.json()["assistant"]["speed_fixed"] is False


def test_x32_patch_speed_under_caramel_is_refused_with_one_pace_message(monkeypatch):
    client = _api(active_provider="caramel", monkeypatch=monkeypatch)
    resp = client.patch("/v1/assistant/profile", json={"assistant": {"speed": 1.5}})
    assert resp.status_code == 400
    body = resp.json()
    assert body["error"] == "invalid_request"
    assert "one pace" in body["detail"].lower()


def test_x32_patch_speed_under_caramel_leaves_kokoro_speed_unchanged(monkeypatch):
    """The stored Kokoro speed is not touched by a refused Caramel speed attempt."""
    from app.local.routers import assistant as _router_mod

    # Set a Kokoro speed first.
    client_kokoro = _api(active_provider="kokoro", monkeypatch=monkeypatch)
    r = client_kokoro.patch("/v1/assistant/profile", json={"assistant": {"speed": 1.3}})
    assert r.status_code == 200

    # Retrieve the store from the first client's app to check state.
    store = client_kokoro.app.state.profile_store
    assert abs(store.get().assistant.speed - 1.3) < 0.001

    # Now simulate Caramel active on the same store.
    monkeypatch.setattr(_router_mod, "_active_provider", lambda request: "caramel")
    resp = client_kokoro.patch("/v1/assistant/profile", json={"assistant": {"speed": 2.0}})
    assert resp.status_code == 400
    # Speed in store is still the Kokoro speed.
    assert abs(store.get().assistant.speed - 1.3) < 0.001


# ── requirement 5: spoken one-pace reply for SLOWER/FASTER under Caramel ──────


class _FixedTalker(FakeTalker):
    """FakeTalker with speed_fixed = True, simulating CaramelTalker."""

    speed_fixed: bool = True


class _FreeSpeedTalker(FakeTalker):
    """FakeTalker with speed_fixed = False, simulating KokoroTalker."""

    speed_fixed: bool = False


class FakeAudioOut:
    """Records what was played."""

    def __init__(self) -> None:
        self.played: list[tuple] = []

    async def play(self, pcm: np.ndarray, rate: int) -> None:
        self.played.append((pcm, rate))

    async def play_file(self, path) -> None:
        self.played.append(("file", path))


async def _run_control(talker, intent_name: str):
    """Drive _handle_control with a fake talker and return the talker and audio-out."""
    from app.local.voice.controls import ControlState
    from app.local.voice.host import SessionBinding, VoiceConfig, VoiceHost

    audio_out = FakeAudioOut()

    # Build a minimal VoicePorts namespace with the talker and audio_out.
    p = SimpleNamespace(
        talker=talker,
        audio_out=audio_out,
    )

    intent = getattr(ControlIntent, intent_name)
    control_state = ControlState()

    # Instantiate a minimal VoiceHost just to call _handle_control.
    ports = fake_ports(talker=talker)
    host = VoiceHost(VoiceConfig(), ports=ports,
                     scope=SimpleNamespace(prepare=None, session=None),
                     binding=SessionBinding(tenant=None, product="personal", device="d"))

    await host._handle_control(p, intent, control_state, [""])  # noqa: SLF001
    return talker, audio_out, control_state


@pytest.mark.asyncio
async def test_x32_slower_under_caramel_speaks_fixed_pace_cue():
    talker = _FixedTalker()
    _, audio_out, control_state = await _run_control(talker, "SLOWER")
    # The fixed-pace cue was synthesized.
    assert FIXED_PACE_CUE in talker.synthesized
    # Audio was played.
    assert len(audio_out.played) >= 1
    # Control state speed was not changed (still the default 1.0).
    assert abs(control_state.speed - 1.0) < 0.001


@pytest.mark.asyncio
async def test_x32_faster_under_caramel_speaks_fixed_pace_cue():
    talker = _FixedTalker()
    _, audio_out, control_state = await _run_control(talker, "FASTER")
    assert FIXED_PACE_CUE in talker.synthesized
    assert abs(control_state.speed - 1.0) < 0.001


@pytest.mark.asyncio
async def test_x32_slower_under_kokoro_applies_speed_change_and_speaks_ack():
    from app.local.voice.controls import ACK_CUE

    talker = _FreeSpeedTalker()
    _, audio_out, control_state = await _run_control(talker, "SLOWER")
    # ACK cue, not the fixed-pace notice.
    assert ACK_CUE in talker.synthesized
    assert FIXED_PACE_CUE not in talker.synthesized
    # Speed was lowered.
    assert control_state.speed < 1.0


@pytest.mark.asyncio
async def test_x32_faster_under_kokoro_applies_speed_change_and_speaks_ack():
    from app.local.voice.controls import ACK_CUE

    talker = _FreeSpeedTalker()
    _, audio_out, control_state = await _run_control(talker, "FASTER")
    assert ACK_CUE in talker.synthesized
    assert FIXED_PACE_CUE not in talker.synthesized
    assert control_state.speed > 1.0


# ── requirement 6: speed 0.5-2.0 for Kokoro ──────────────────────────────────


def test_x32_speed_in_range_is_accepted_under_kokoro(monkeypatch):
    client = _api(active_provider="kokoro", monkeypatch=monkeypatch)
    for speed in (0.5, 1.0, 1.5, 2.0):
        resp = client.patch("/v1/assistant/profile", json={"assistant": {"speed": speed}})
        assert resp.status_code == 200, f"speed={speed} should be accepted"
        assert abs(resp.json()["assistant"]["speed"] - speed) < 0.001


def test_x32_speed_out_of_range_is_rejected_under_kokoro(monkeypatch):
    """Speed outside 0.5-2.0 is rejected with 400 for providers that have speed control."""
    client = _api(active_provider="kokoro", monkeypatch=monkeypatch)
    r = client.patch("/v1/assistant/profile", json={"assistant": {"speed": 3.0}})
    assert r.status_code == 400
    assert r.json()["error"] == "invalid_request"

    r = client.patch("/v1/assistant/profile", json={"assistant": {"speed": 0.1}})
    assert r.status_code == 400
    assert r.json()["error"] == "invalid_request"


# ── review fixes: persistence, active-provider rule, voice reaches talker ─────


def test_x32_caramel_voice_id_does_not_appear_in_api_response(monkeypatch):
    """The internal caramel_voice_id field must never leak into any API response."""
    for provider in ("kokoro", "caramel"):
        client = _api(active_provider=provider, monkeypatch=monkeypatch)
        shown = client.get("/v1/assistant/profile").json()["assistant"]
        assert "caramel_voice_id" not in shown, (
            f"caramel_voice_id leaked into profile response under provider={provider!r}"
        )
        patch_resp = client.patch("/v1/assistant/profile",
                                  json={"assistant": {"name": "aria"}}).json()
        if "assistant" in patch_resp:
            assert "caramel_voice_id" not in patch_resp["assistant"]


def test_x32_caramel_voice_persists_through_store_round_trip():
    """A stored Caramel voice survives a store reload (new store object reading the same row).

    This exercises the in-memory store's ability to hold the choice for the lifetime of the
    process. The DB persistence is covered by the pool tests (TenantRowsPool) since the row
    is stored in _upsert_profile_row and reloaded in _row_to_config.
    """
    profile = Profile(mode="personal")
    store1 = ps.AssistantProfileStore(profile)

    # Store a Caramel voice on the first store.
    store1.patch({"assistant": {"caramel_voice_id": CARAMEL_MALE}},
                 product_profile=profile)
    assert store1.get().assistant.caramel_voice_id == CARAMEL_MALE

    # Simulate what happens when the row is loaded from the pool into a new store.
    # _row_to_config reconstructs the config from the row; here we do the same manually.
    cfg_saved = store1.get().assistant
    # The row stored in DB would have caramel_voice_id. Build a new config as _row_to_config does.
    from app.local.voice.profile_store import AssistantConfig, apply_product_clamp
    reloaded = apply_product_clamp(
        AssistantConfig(
            name=cfg_saved.name,
            voice_id=cfg_saved.voice_id,
            caramel_voice_id=cfg_saved.caramel_voice_id,
            speed=cfg_saved.speed,
            system_prompt=cfg_saved.system_prompt,
            persona_label=cfg_saved.persona_label,
        ),
        profile,
    )
    assert reloaded.caramel_voice_id == CARAMEL_MALE


def test_x32_caramel_voice_pool_round_trip():
    """The TenantRowsPool (a fake of the DB INSERT/SELECT) stores and returns caramel_voice_id."""
    from app.local.voice.adapters.scope import _row_to_config
    from tests.voice.unit.test_assistant_settings import TenantRowsPool

    profile = Profile(mode="personal")
    store = ps.AssistantProfileStore(profile)
    pool = TenantRowsPool()

    # Pre-seed a row via store_row (simulates a row already in the DB).
    pool.store_row(None, caramel_voice_id=CARAMEL_MALE, voice_id=KOKORO_VOICE_A)

    row = pool.rows.get(None)
    assert row is not None
    cfg, revision = _row_to_config(row, store.startup, profile)
    assert cfg.caramel_voice_id == CARAMEL_MALE
    assert cfg.voice_id == KOKORO_VOICE_A


def test_x32_session_settings_uses_kokoro_voice_when_caramel_fell_back(monkeypatch):
    """When Caramel was requested but Kokoro is speaking (fallback), the session's voice_id
    must be a Kokoro voice (or empty), never a Caramel voice name.

    voice_provider.active_provider is the authority; we patch it to simulate the fallback.
    """
    from app.local.voice import voice_provider as _vp
    from app.local.voice.adapters.scope import _session_settings
    from app.local.voice.profile_store import AssistantConfig

    cfg = AssistantConfig(
        voice_id=KOKORO_VOICE_A,
        caramel_voice_id=CARAMEL_MALE,
    )

    # Simulate: Caramel was requested but cannot run, Kokoro is speaking.
    monkeypatch.setattr(_vp, "active_provider", lambda settings: "kokoro")

    app = SimpleNamespace(state=SimpleNamespace(
        settings=SimpleNamespace(voice_provider="caramel", caramel_voice=CARAMEL_FEMALE)
    ))
    result = _session_settings(cfg, revision=1, app=app)

    # Must be the Kokoro voice, not the Caramel one.
    assert result.voice_id == KOKORO_VOICE_A
    assert result.voice_id not in (CARAMEL_FEMALE, CARAMEL_MALE)


def test_x32_session_settings_uses_caramel_voice_when_caramel_active(monkeypatch):
    """When Caramel is active, the session gets the tenant's stored Caramel voice."""
    from app.local.voice import voice_provider as _vp
    from app.local.voice.adapters.scope import _session_settings
    from app.local.voice.profile_store import AssistantConfig

    cfg = AssistantConfig(
        voice_id=KOKORO_VOICE_A,
        caramel_voice_id=CARAMEL_MALE,
    )

    monkeypatch.setattr(_vp, "active_provider", lambda settings: "caramel")

    app = SimpleNamespace(state=SimpleNamespace(
        settings=SimpleNamespace(voice_provider="caramel", caramel_voice=CARAMEL_FEMALE)
    ))
    result = _session_settings(cfg, revision=1, app=app)

    assert result.voice_id == CARAMEL_MALE


def test_x32_session_settings_uses_caramel_default_when_no_stored_choice(monkeypatch):
    """When Caramel is active and no Caramel voice was stored, the config default is used."""
    from app.local.voice import voice_provider as _vp
    from app.local.voice.adapters.scope import _session_settings
    from app.local.voice.profile_store import AssistantConfig

    cfg = AssistantConfig(voice_id=KOKORO_VOICE_A, caramel_voice_id="")  # no choice stored
    monkeypatch.setattr(_vp, "active_provider", lambda settings: "caramel")

    app = SimpleNamespace(state=SimpleNamespace(
        settings=SimpleNamespace(voice_provider="caramel", caramel_voice=CARAMEL_FEMALE)
    ))
    result = _session_settings(cfg, revision=1, app=app)

    assert result.voice_id == CARAMEL_FEMALE  # the config default


@pytest.mark.asyncio
async def test_x32_caramel_talker_receives_stored_voice_per_clause():
    """The voice asked of the Caramel engine per clause is the tenant's stored Caramel voice.

    Uses a fake engine so no real model loads. Verifies that stream() passes the right
    voice to engine.stream(), which is cheap (no model reload; the engine looks up tensors
    keyed by voice name). A stored voice change takes effect at the next session open
    (the session's voice_id is fixed by prepare() at session start).
    """
    from pathlib import Path

    voices_seen: list[str] = []

    class FakeEngine:
        """Records which voice was used per clause."""
        voices = [CARAMEL_FEMALE, CARAMEL_MALE]

        def stream(self, text: str, voice: str):
            voices_seen.append(voice)
            return iter([])  # no audio; enough for our check

    # Build a minimal CaramelTalker with the fake engine.
    from app.local import tts_engine
    from app.local.voice.adapters.tts_caramel import CaramelTalker

    async def _empty_async_gen():
        return
        yield  # make it a generator

    class FakeKokoro:
        sample_rate = tts_engine.PLAYBACK_RATE_HZ

        def stream(self, text: str):
            return _empty_async_gen()

        async def synthesize(self, text: str):
            return np.zeros(0, dtype=np.float32)

        async def warm(self):
            pass

    # The session will return CARAMEL_MALE as the voice choice.
    def _get_voice_speed():
        return (CARAMEL_MALE, 1.0)

    talker = CaramelTalker(
        weights_dir=Path("/dev/null"),
        fallback=FakeKokoro(),
        voice=CARAMEL_FEMALE,       # the construction-time default
        memory_limit_gb=1.0,
        get_voice_speed=_get_voice_speed,
        load_engine=lambda path, mem: (FakeEngine(), 24000),
        check_weights=lambda path: [],
    )

    await talker.warm()
    # synthesize calls stream(), which calls get_voice_speed() and engine.stream(text, voice).
    await talker.synthesize("Hello.")
    await talker.synthesize("How are you?")
    talker.close()

    # warm() runs WARM_UP phrases using self._voice (the construction-time default);
    # the two synthesize() calls should use the session's voice (CARAMEL_MALE).
    # Warm-up calls come first; synthesis calls are the last two entries.
    from app.local.voice.adapters.tts_caramel import WARM_UP
    n_warmup = len(WARM_UP)
    assert len(voices_seen) == n_warmup + 2, (
        f"expected {n_warmup + 2} engine calls, got {voices_seen}"
    )
    warm_voices = voices_seen[:n_warmup]
    synth_voices = voices_seen[n_warmup:]
    # Warm-up used the construction default (CARAMEL_FEMALE).
    assert all(v == CARAMEL_FEMALE for v in warm_voices), (
        f"warm-up should use default voice {CARAMEL_FEMALE!r}, got {warm_voices}"
    )
    # Synthesis calls used the session's stored voice.
    assert all(v == CARAMEL_MALE for v in synth_voices), (
        f"synthesis calls should use stored voice {CARAMEL_MALE!r}, got {synth_voices}"
    )


def test_x32_a_save_that_repeats_the_stored_speed_is_accepted_under_caramel(monkeypatch):
    """The app's settings screen sends every field with each save. Under a voice with one pace
    that is a save of the name, not a speed change, and it must go through."""
    client = _api(active_provider="caramel", monkeypatch=monkeypatch)
    shown = client.get("/v1/assistant/profile").json()["assistant"]
    resp = client.patch("/v1/assistant/profile", json={"assistant": {
        "name": "nova", "wake_phrase": shown["wake_phrase"], "voice_id": shown["voice_id"],
        "speed": shown["speed"]}})
    assert resp.status_code == 200, resp.text
    saved = resp.json()["assistant"]
    assert saved["name"] == "nova" and saved["speed"] == shown["speed"]
    assert saved["speed_fixed"] is True
    # A different speed in the same kind of save is still refused, and nothing is saved.
    resp = client.patch("/v1/assistant/profile", json={"assistant": {
        "name": "aria", "speed": shown["speed"] + 0.2}})
    assert resp.status_code == 400 and "one pace" in resp.json()["detail"].lower()
    assert client.get("/v1/assistant/profile").json()["assistant"]["name"] == "nova"
