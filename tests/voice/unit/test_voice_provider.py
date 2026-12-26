"""The voice provider setting becomes a talker in one place, and health says which voice speaks.

Part of X30. Nothing here loads a model: the checks that would (MLX, the weights) are patched or
pointed at an empty folder.
"""
from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.local import tts_engine
from app.local.voice import voice_provider
from app.local.voice.adapters.tts_caramel import CaramelTalker
from app.local.voice.adapters.tts_kokoro import KokoroTalker

APP = Path(__file__).resolve().parents[3] / "app"


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    voice_provider.reset()
    monkeypatch.setattr(tts_engine, "kokoro_available", lambda: True)
    yield
    voice_provider.reset()


@pytest.fixture
def apple_silicon_with_mlx(monkeypatch):
    """A machine where only the weights decide: Apple Silicon, MLX installed."""
    monkeypatch.setattr(voice_provider, "_apple_silicon", lambda: True)
    monkeypatch.setattr(voice_provider, "find_spec", lambda name: object())


def _settings(provider: str = "caramel", weights_dir: Path | str = "", **kw):
    return SimpleNamespace(voice_provider=provider, caramel_weights_dir=str(weights_dir),
                           caramel_voice=kw.get("voice", "caramel-2-female"),
                           caramel_memory_limit_gb=kw.get("memory", 6.0), providers="local")


def _build(settings):
    talker = voice_provider.build_talker(settings, get_voice_speed=None, voice_text=None)
    if isinstance(talker, CaramelTalker):
        talker.close()
    return talker


# ── build_talker ─────────────────────────────────────────────────────────────


def test_kokoro_selected_builds_the_kokoro_talker():
    talker = _build(_settings("kokoro"))
    assert type(talker) is KokoroTalker
    status = voice_provider.status(_settings("kokoro"))
    assert (status.requested, status.active, status.reason) == ("kokoro", "kokoro", "")
    assert status.voice == tts_engine.KOKORO_VOICE


def test_caramel_with_weights_missing_builds_kokoro_and_status_names_the_files(
        tmp_path, apple_silicon_with_mlx):
    settings = _settings(weights_dir=tmp_path)
    talker = _build(settings)
    assert type(talker) is KokoroTalker
    status = voice_provider.status(settings)
    assert (status.requested, status.active) == ("caramel", "kokoro")
    for name in ("model.safetensors", "vocoder.safetensors", "voices.safetensors"):
        assert name in status.reason
    assert str(tmp_path) in status.reason


def test_caramel_without_mlx_says_mlx_is_not_installed(tmp_path, monkeypatch):
    monkeypatch.setattr(voice_provider, "_apple_silicon", lambda: True)
    monkeypatch.setattr(voice_provider, "find_spec", lambda name: None)
    settings = _settings(weights_dir=tmp_path)
    assert type(_build(settings)) is KokoroTalker
    assert "MLX is not installed" in voice_provider.status(settings).reason


def test_caramel_off_apple_silicon_says_so(tmp_path, monkeypatch):
    monkeypatch.setattr(voice_provider, "_apple_silicon", lambda: False)
    settings = _settings(weights_dir=tmp_path)
    assert type(_build(settings)) is KokoroTalker
    assert "Apple Silicon" in voice_provider.status(settings).reason


def test_caramel_that_can_run_is_a_caramel_talker_over_kokoro(monkeypatch):
    monkeypatch.setattr(voice_provider, "preflight", lambda settings: "")
    settings = _settings()
    talker = _build(settings)
    assert type(talker) is CaramelTalker
    assert type(talker._fallback) is KokoroTalker
    # Not warmed yet: Kokoro speaks, and health says the Caramel voice is loading.
    status = voice_provider.status(settings)
    assert status.active == "kokoro" and "loading" in status.reason


def test_without_kokoro_files_the_system_voice_speaks_and_status_says_so(monkeypatch):
    monkeypatch.setattr(tts_engine, "kokoro_available", lambda: False)
    _build(_settings("kokoro"))
    status = voice_provider.status(_settings("kokoro"))
    assert status.active == "system" and "Kokoro model files" in status.reason


def test_status_with_no_talker_built_is_what_preflight_says(tmp_path, apple_silicon_with_mlx):
    status = voice_provider.status(_settings(weights_dir=tmp_path))
    assert status.active == "kokoro" and "model.safetensors" in status.reason


# ── health ───────────────────────────────────────────────────────────────────


def test_health_names_kokoro_and_the_reason_when_caramel_cannot_run(tmp_path, apple_silicon_with_mlx):
    settings = _settings(weights_dir=tmp_path)
    _build(settings)
    entry = voice_provider.health(settings)
    assert entry["ok"] is False
    assert entry["name"] == f"kokoro:{tts_engine.KOKORO_VOICE}"
    assert entry["requested"] == "caramel" and "model.safetensors" in entry["reason"]


def test_health_is_ok_when_the_voice_asked_for_speaks():
    entry = voice_provider.health(_settings("kokoro"))
    assert entry == {"ok": True, "name": f"kokoro:{tts_engine.KOKORO_VOICE}",
                     "requested": "kokoro", "reason": ""}


# ── by search over app/ ──────────────────────────────────────────────────────


def _sources():
    return [(p, p.read_text(encoding="utf-8")) for p in APP.rglob("*.py")]


def test_the_host_names_no_provider():
    assert "KokoroTalker" not in (APP / "local" / "voice" / "host.py").read_text(encoding="utf-8")


def test_nothing_reaches_caramels_file_writing_paths():
    for path, text in _sources():
        assert not re.search(r"voxscribe\.tts\.caramel\.server|caramel import server", text), path
        if "caramel" in text.lower():
            assert ".generate(" not in text, path
