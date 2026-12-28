"""A configured model that is not installed is said by health and by the dashboard, by role and by name (PL87).
Before, both said ok while the model that answers a person did not exist."""
from __future__ import annotations

import dataclasses

import pytest

from app.local import runtime_status as rt
from app.local.config import Config

LOCAL = Config(providers="local")
ALL = [tag for _, tag in rt.configured_models(LOCAL)]


def having(*tags):
    return {"loaded": [], "installed": [{"name": t} for t in tags]}


def test_what_is_missing_by_role():
    assert rt.missing_models(LOCAL, having(*ALL)) == []
    assert rt.missing_models(LOCAL, having("llama3.2:latest", *ALL[1:])) == []
    assert rt.missing_models(LOCAL, having(*ALL[1:])) == [("reply", "llama3.2")]
    assert rt.missing_models(LOCAL, None) is None
    assert rt.missing_models(Config(providers="fake"), None) == []


@pytest.fixture
def local(client, monkeypatch):
    """An engine set up for local models; `local(tags)` is what its model server has (None: it does not answer)."""
    app = client._transport.app
    app.state.settings = dataclasses.replace(app.state.settings, providers="local")

    def has(*tags):
        async def probe(_host):
            return None if tags == (None,) else having(*tags)

        monkeypatch.setattr(rt, "probe_runtime", probe)

    return has


async def _states(client):
    health = (await client.get("/v1/health")).json()
    board = (await client.get("/v1/dashboard")).json()["health"]
    return health, board["models"], board["missingModels"]


async def test_a_deleted_reply_model_is_reported_everywhere(client, local):
    local(*ALL)
    health, models, missing = await _states(client)
    assert health["providers"]["reply"] == {"ok": True, "name": "ollama:llama3.2"}
    assert (models, missing) == ("ok", [])
    local(*ALL[1:])
    health, models, missing = await _states(client)
    assert health["status"] == "degraded"
    assert health["providers"]["reply"] == {"ok": False, "name": "ollama:llama3.2", "reason": "not_installed"}
    assert health["providers"]["llm"]["ok"] is True
    assert (models, missing) == ("degraded", [{"role": "reply", "model": "llama3.2"}])
    status = (await client.get("/v1/engine/status")).json()
    assert status["state"] == "error"
    assert {m["role"]: m["state"] for m in status["models"]}["reply"] == "not-downloaded"


async def test_a_model_server_that_is_down_is_another_reason(client, local):
    local(None)
    health, models, missing = await _states(client)
    assert {health["providers"][k]["reason"] for k in ("reply", "llm", "liveLlm", "embedding")} == {"runtime_down"}
    assert (models, missing) == ("unavailable", [])
