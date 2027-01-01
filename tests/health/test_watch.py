"""How a computer and its network do is written down when it changes, also when nobody can take it, and without the name of anything."""
from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime

import pytest

from app.local import retention
from app.local.health import look, store, watch
from tests.record.test_record import engine, model, rows, running  # noqa: F401 - fixtures, shared

FINE = {"name": "en1", "signal": -50, "channel": 44, "point": None}


@pytest.fixture
def computer(monkeypatch):
    """What the look at this computer finds. A test changes it."""
    now = {"address": "192.0.2.7", "router": True, "internet": True, "wifi": dict(FINE)}
    monkeypatch.setattr(look, "address", lambda: now["address"])
    monkeypatch.setattr(look, "route", lambda: ("192.0.2.1", "en1"))
    monkeypatch.setattr(look, "wifi", lambda: now["wifi"])
    monkeypatch.setattr(look, "answers", lambda host, *_ports, **_kw: now["internet"] if host == look.OUTSIDE[0] else now["router"])
    monkeypatch.setattr(look, "there_and_back", lambda *_: 3.2)
    monkeypatch.setattr(look, "graphics", lambda: 12.0)
    monkeypatch.setattr(look, "memory", lambda: (20_000, 400))
    return now


async def test_a_change_is_a_line_at_once_and_otherwise_there_is_one_a_minute(computer, tmp_path, monkeypatch):
    taken: list[dict] = []

    async def take(lines):
        taken.extend(lines)
        return True
    w = watch.Watch(watch.MACBOOK, tmp_path, take, peer=("engine.test", 443), beside=lambda: {"audio_name": "Ada's AirPods", "conversation_id": "t1", "mode": "voice"})
    await w.round()
    assert [(x["reason"], x["link_up"], x["link_kind"], x["channel"], x["peer_rtt_ms"], x["ram_mb"], x["conversation_id"]) for x in taken] == [("sample", True, "wifi", 44, 3.2, 20_000, "t1")]
    for _ in range(3):
        assert await w.round() is None                          # nothing changed, and the minute is not over
    computer |= {"address": None}
    await w.round()
    assert taken[-1]["reason"] == "change" and taken[-1]["changed"][0] == "link" and taken[-1]["link_up"] is False and taken[-1]["internet_ok"] is False
    computer |= {"address": "192.0.2.9", "wifi": FINE | {"channel": 6}}
    await w.round()
    assert taken[-1]["changed"][0] == "link" and taken[-1]["link_up"] is True and taken[-1]["address_hash"] != taken[0]["address_hash"]
    computer["router"] = False
    await w.round()
    assert taken[-1]["changed"] == ["router"]
    monkeypatch.setattr(watch, "MINUTE_S", 0.0)
    await w.round()
    assert taken[-1]["reason"] == "sample"
    kept = json.dumps(taken) + "".join(p.read_text(errors="ignore") for p in tmp_path.glob("health.jsonl"))
    for name in ("192.0.2", "AirPods", "Ada", "engine.test", "en1"):
        assert name not in kept, name
    assert taken[0]["audio_device"].startswith("bluetooth ")


async def test_what_nobody_takes_waits_on_the_computer_and_comes_once(computer, tmp_path, monkeypatch):
    taken: list[dict] = []
    there = False

    async def take(lines):
        if there:
            taken.extend(lines)
        return there
    first = watch.Watch(watch.MAC_MINI, tmp_path, take)
    await first.round()
    for router in (False, True, False):
        computer["router"] = router
        await first.round()
    with (tmp_path / "health.jsonl").open("a") as f:
        f.write('{"id": "cut o')                                # a line that a stop cut off
    there = True
    monkeypatch.setattr(watch, "MINUTE_S", 0.0)
    second = watch.Watch(watch.MAC_MINI, tmp_path, take)        # the program began again
    await second.round()
    await second.round()
    assert [x["router_ok"] for x in taken][:4] == [True, False, True, False] and len({x["id"] for x in taken}) == len(taken)
    assert (tmp_path / "health.jsonl").read_text() == ""


def test_what_is_not_known_is_no_change():
    before = {"link_up": True, "access_point": None, "channel": 44, "router_ok": None}
    assert watch.changed(None, before) == [] and watch.changed(before, before | {"access_point": "ab", "router_ok": True}) == []
    assert watch.changed(before, before | {"channel": 6}) == ["channel"] and watch.changed(before, before | {"link_up": False}) == ["link"]


def test_a_look_at_this_computer_fails_softly(tmp_path):
    """Whatever this runs on: nothing raises, and a salted digest says nothing but that it is the same."""
    look.wifi(), look.memory(), look.graphics(), look.route(), look.Processor().busy()
    assert look.there_and_back("127.0.0.1", 9) is None
    one, other = look.Salt(tmp_path / "a"), look.Salt(tmp_path / "b")
    assert one.of("x") == look.Salt(tmp_path / "a").of("x") != other.of("x") and one.of(None) is None and len(one.of("x")) == 8
    assert [look.kind_of(*pair) for pair in (("en1", "en1"), ("en0", "en1"), ("utun3", "en1"), (None, "en1"))] == ["wifi", "cable", "other", None]


def _line(**more) -> dict:
    return {"id": str(uuid.uuid4()), "sampled_at": datetime.now(UTC).isoformat(), "reason": "sample", "link_up": True, **more}


async def test_the_clients_lines_are_kept_once_and_for_thirty_days(running, throwaway_schema):  # noqa: F811
    app, http = running
    line = _line(reason="change", changed=["link"], peer_rtt_ms=4.5, machine="mac_mini")
    for _ in range(2):
        assert (await http.post("/v1/computers/health", json={"lines": [line]})).json() == {"kept": True}
    [row] = await rows(app, "SELECT * FROM system_health")
    assert (row["machine"], row["changed"], row["peer_rtt_ms"]) == ("macbook", ["link"], 4.5)       # whatever it calls itself
    assert (await http.post("/v1/computers/health", json={"lines": [_line(access_point="Ada's network!")]})).status_code == 400
    await store.keep(app.state.store.pool, [_line(machine="mac_mini") | {"sampled_at": "2026-01-01T00:00:00Z"}])
    await retention.sweep(app)
    assert [r["machine"] for r in await rows(app, "SELECT machine FROM system_health")] == ["macbook"]
    async with engine(throwaway_schema, conversation_record=False) as (off, other):
        assert (await other.post("/v1/computers/health", json={"lines": [_line()]})).json() == {"kept": False}
        assert len(await rows(off, "SELECT 1 FROM system_health")) == 1


async def test_the_engine_knows_which_conversation_was_open(running, model, monkeypatch, tmp_path):  # noqa: F811
    """The engine's own watch, with the conversation and the calls in line."""
    from tests.test_client_turns import say

    app, http = running
    made = {}
    monkeypatch.setattr("app.local.record.keeper.Watch", lambda machine, folder, take, **parts: made.update(machine=machine, take=take, **parts) or type("W", (), {"run": staticmethod(_nothing)})())
    app.state.record.watch()
    talk = (await say(http, "How are you?"))["sessionId"]
    assert made["machine"] == "mac_mini" and made["beside"]() == {"conversation_id": talk, "mode": "voice"}
    assert made["measured"]() == {"ollama_queue": 0, "model_load_ms": 0}
    assert await made["take"]([_line(machine="mac_mini")]) and len(await rows(app, "SELECT 1 FROM system_health")) == 1
    await http.post(f"/v1/voice/sessions/{talk}/over", json={"how": "user_closed"})
    assert made["beside"]() == {}                                # at once, and not when the engine's own wait is over
    again = (await say(http, "How are you?"))["sessionId"]
    await say(http, "goodbye", again)
    await app.state.client_sessions.settle()
    assert made["beside"]() == {}


async def _nothing() -> None: ...


def test_the_way_there_and_back_is_measured():
    import socket

    with socket.create_server(("127.0.0.1", 0)) as server:
        ms = look.there_and_back("127.0.0.1", server.getsockname()[1])
    assert ms is not None and 0 <= ms < 1000
