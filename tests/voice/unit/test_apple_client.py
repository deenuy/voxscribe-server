"""The engine's client of the calendar helper (VOX-TLS-017, PL88), through the real tool runtime with the
audit rows in memory, against a fake helper that also misbehaves: absent, slow, too large, malformed,
wrong token, restarted. No calendar is read and no permission is asked for."""
from __future__ import annotations

import json
import logging
import os
import time
from types import SimpleNamespace

import pytest

from app.local import gate, tenancy
from app.local.config import Config
from app.local.tools import apple, audit, builtin, runtime
from app.local.tools.network import decide
from app.local.tools.registry import ToolRegistry, default_registry
from app.local.tools.runtime import CallContext, ToolFailed
from tests.voice.unit.apple_fakes import FakeHelper, event, reminder
from tests.voice.unit.tool_fakes import ToolPool, load_profile, make_app

ZONE = "America/Toronto"
DAY = {"start": "2026-11-20T05:00:00+00:00", "end": "2026-11-21T05:00:00+00:00"}
NEW_EVENT = {"title": "Dentist", "start": "2026-11-20T20:00:00+00:00", "end": "2026-11-20T21:00:00+00:00",
             "when": "Tomorrow at three in the afternoon, for an hour", "time_zone": ZONE}
CTX = CallContext(session_id="s1", turn_id="t1")
YES = CallContext(session_id="s1", turn_id="t2", confirm_turn_id="t2")
KEY = "a" * 32


@pytest.fixture
async def helper():
    made = await FakeHelper().start()
    yield made
    await made.close()


@pytest.fixture
def app(helper):
    made = make_app(ToolPool(), profile=load_profile("personal"), vox_timezone=ZONE)
    made.state.apple_helper_dir = helper.folder
    return made


def fast(app, name: str, timeout_ms: int = 150) -> None:
    """The same record with a time limit a test can wait for."""
    record = next(r for r in builtin.FIRST_PARTY if r["name"] == name)
    app.state.tool_registry = ToolRegistry([{**record, "timeout_ms": timeout_ms}])


async def read(app, name=builtin.APPLE_EVENTS, args=None):
    args = (DAY if name == builtin.APPLE_EVENTS else {}) if args is None else args
    return await runtime.call(app, name, args, CTX, apple.executor(app, name), connector="apple")


async def add(app, args=None, key=KEY, ctx=YES):
    name = builtin.APPLE_CREATE_EVENT
    return await runtime.call(app, name, args or NEW_EVENT, ctx, apple.executor(app, name, key=key))


def titles(outcome) -> list[str]:
    return [i.title for i in outcome.items]


# ── reading ─────────────────────────────────────────────────────────────────


async def test_events_come_back_in_order_and_only_a_count_is_kept(app, helper):
    helper.events = [event("Late", "2026-11-20T23:00:00Z", "2026-11-20T23:30:00Z"),
                     event("Holiday", "2026-11-20", "2026-11-21"),
                     event("Early", "2026-11-20T14:00:00Z", "2026-11-20T15:00:00Z")]
    outcome = await read(app)
    assert outcome.executed and titles(outcome) == ["Holiday", "Early", "Late"]
    assert outcome.result["text"].splitlines()[1] == "2026-11-20 09:00 to 2026-11-20 10:00: Early (Home)"
    (row,) = app.state.store.pool.tool_calls
    assert (row["status"], row["result_count"], row["connector"]) == (audit.EXECUTED, 3, "apple")
    assert "Early" not in json.dumps(row, default=str)


async def test_an_all_day_event_is_a_day_in_every_zone_and_midnight_is_crossed(app, helper):
    helper.events = [event("Yesterday", "2026-11-19", "2026-11-20"), event("Today", "2026-11-20", "2026-11-21"),
                     event("Trip", "2026-11-18", "2026-11-25"), event("Next", "2026-11-21", "2026-11-22"),
                     event("Night", "2026-11-20T03:00:00Z", "2026-11-20T07:00:00Z"),       # 22:00 to 02:00
                     event("Ended", "2026-11-20T04:00:00Z", "2026-11-20T05:00:00Z"),       # at midnight
                     event("Moment", "2026-11-20T05:00:00Z", "2026-11-20T05:00:00Z"),
                     event("After", "2026-11-21T05:00:00Z", "2026-11-21T06:00:00Z")]
    assert set(titles(await read(app))) == {"Today", "Trip", "Night", "Moment"}
    asked = helper.asked[-1]["args"]                     # a day in the Mac's zone may start sooner
    assert asked == {"start": "2026-11-19T15:00:00Z", "end": "2026-11-21T19:00:00Z"}


async def test_the_day_the_clocks_change_is_the_length_it_is(app, helper):
    helper.events = [event("In", "2026-11-02T04:30:00Z", "2026-11-02T04:45:00Z"),          # 23:30, the 25th hour
                     event("Out", "2026-11-02T05:00:00Z", "2026-11-02T06:00:00Z")]
    outcome = await read(app, args={"start": "2026-11-01T04:00:00+00:00", "end": "2026-11-02T05:00:00+00:00"})
    assert titles(outcome) == ["In"]


async def test_a_calendar_the_owner_left_out_is_not_read(app, helper):
    app.state.settings.apple_calendars_exclude = ("work",)
    helper.events = [event("A", "2026-11-20T14:00:00Z", "2026-11-20T15:00:00Z", calendar="Work"),
                     event("B", "2026-11-20T14:00:00Z", "2026-11-20T15:00:00Z")]
    outcome = await read(app)
    assert titles(outcome) == ["B"] and "Work" not in outcome.result["text"]


async def test_reminders_with_and_without_a_date(app, helper):
    helper.reminders = [reminder("Rent", "2026-12-01"), reminder("Call", "2026-11-20T22:00:00Z"), reminder("Milk")]
    helper.truncated = True
    outcome = await read(app, builtin.APPLE_REMINDERS)
    assert outcome.result["text"].splitlines() == [
        "Rent (Errands), due 2026-12-01", "Call (Errands), due 2026-11-20 17:00", "Milk (Errands)"]
    assert outcome.result["more"] is True


async def test_a_title_is_one_bounded_line(app, helper):
    helper.events = [event("A‮b\n\nc​\u0000d" + "x" * 900, "2026-11-20T14:00:00Z", "2026-11-20T15:00:00Z")]
    (title,) = titles(await read(app))
    assert title.startswith("Ab c dxxx") and len(title) == apple.MAX_TITLE and title.isprintable()


# ── the helper is not there, not allowed, or slow ───────────────────────────


async def test_absent_is_a_state_at_once(app, helper):
    await helper.stop()                                  # the folder and token stay behind
    began = time.monotonic()
    outcome = await read(app)
    assert (outcome.status, outcome.error_code) == (audit.TIMED_OUT, apple.ABSENT)
    app.state.apple_helper_dir = helper.folder / "nothing"
    assert (await read(app)).error_code == apple.ABSENT
    assert (await add(app)).error_code == apple.ABSENT
    assert time.monotonic() - began < 1


@pytest.mark.parametrize("access", ["not_asked", "denied", "restricted", "write_only"])
async def test_no_permission_is_a_state(app, helper, access):
    helper.access = {"calendar": access, "reminders": "granted"}
    outcome = await read(app)
    assert (outcome.status, outcome.error_code) == (audit.FAILED, apple.NOT_PERMITTED)
    assert await apple.problem(app, "calendar") == apple.NOT_PERMITTED
    assert await apple.problem(app, "reminders") is None


async def test_a_slow_helper_never_holds_the_turn(app, helper):
    helper.delay_s = 30
    fast(app, builtin.APPLE_EVENTS)
    began = time.monotonic()
    outcome = await read(app)
    assert outcome.status == audit.TIMED_OUT and outcome.line == "I couldn't reach your calendar in time."
    assert time.monotonic() - began < 2


async def test_a_helper_that_started_again_is_asked_with_its_new_token(app, helper, monkeypatch):
    real, reads = apple._token, []

    def stale_once(folder):
        reads.append(1)
        return "token-of-before" if len(reads) == 1 else real(folder)

    monkeypatch.setattr(apple, "_token", stale_once)
    assert (await add(app)).executed and len(reads) == 2 and len(helper.made) == 1


async def test_a_token_that_is_refused_twice_is_not_tried_again(app, helper):
    helper.token = "another"
    outcome = await read(app)
    assert outcome.error_code == apple.UNTRUSTED and helper.asked == []


async def test_a_folder_or_token_others_can_open_is_refused(app, helper):
    for path, mode in ((helper.folder / "token", 0o644), (helper.folder, 0o755)):
        before = os.stat(path).st_mode & 0o777
        path.chmod(mode)
        assert (await read(app)).error_code == apple.UNTRUSTED
        path.chmod(before)
    (helper.folder / "token").rename(helper.folder / "real")
    (helper.folder / "token").symlink_to(helper.folder / "real")
    assert (await read(app)).error_code == apple.ABSENT
    assert helper.asked == []


# ── a hostile helper ────────────────────────────────────────────────────────


def as_result(result):
    return lambda asked: json.dumps({"v": 1, "id": asked["id"], "ok": True, "result": result}).encode() + b"\n"


ONE = event("X", "2026-11-20T14:00:00Z", "2026-11-20T15:00:00Z")
HOSTILE = {
    "not json": b"calendar\n", "an array": b"[]\n", "too deep": b"[" * 200_000 + b"\n",
    "not text": b"\xff\xfe\x00\n", "too large": b"x" * (apple.MAX_ANSWER_BYTES + 10) + b"\n",
    "another id": b'{"v":1,"id":"other","ok":true,"result":{"events":[],"truncated":false}}\n',
    "another version": lambda a: json.dumps({"v": 2, "id": a["id"], "ok": True, "result": {}}).encode() + b"\n",
    "an unknown code": lambda a: json.dumps({"v": 1, "id": a["id"], "ok": False, "error": "say this aloud"}).encode() + b"\n",
    "no events": as_result({}), "events not a list": as_result({"events": {}, "truncated": False}),
    "too many": as_result({"events": [ONE] * 201, "truncated": False}),
    "no title": as_result({"events": [{**ONE, "title": None}], "truncated": False}),
    "a title that is not text": as_result({"events": [{**ONE, "title": {"a": 1}}], "truncated": False}),
    "a bad date": as_result({"events": [{**ONE, "start": "soon"}], "truncated": False}),
    "a date out of range": as_result({"events": [{**ONE, "start": "2026-13-45"}], "truncated": False}),
    "a time with no zone": as_result({"events": [{**ONE, "start": "2026-11-20T14:00:00"}], "truncated": False}),
    "backwards": as_result({"events": [{**ONE, "end": "2020-01-01T00:00:00Z"}], "truncated": False}),
    "mixed kinds": as_result({"events": [{**ONE, "end": "2026-11-21"}], "truncated": False}),
}


@pytest.mark.parametrize("raw", HOSTILE.values(), ids=HOSTILE.keys())
async def test_an_answer_that_is_not_one_is_refused_without_its_words(app, helper, raw, caplog):
    helper.raw = raw
    with caplog.at_level(logging.DEBUG):
        outcome = await read(app)
    assert (outcome.status, outcome.error_code) == (audit.FAILED, apple.BAD_ANSWER)
    assert outcome.line == "I couldn't read your calendar just now." and outcome.items == ()
    assert "say this aloud" not in caplog.text + json.dumps(app.state.store.pool.tool_calls, default=str)


async def test_one_that_hangs_up_or_drips_is_gone(app, helper):
    for raw in (b"", b'{"v":1'):
        helper.raw = raw
        assert (await read(app)).error_code == apple.ABSENT
    with pytest.raises(ToolFailed) as err:
        helper.raw = b'{"v":1,"id":"","ok":false,"error":"unauthorized"}\n'
        await apple.status(helper.folder)
    assert err.value.code == apple.UNTRUSTED


# ── adding ──────────────────────────────────────────────────────────────────


async def test_a_write_needs_a_yes_and_a_key(app, helper):
    outcome = await add(app, ctx=CTX)
    assert (outcome.status, outcome.error_code) == (audit.REFUSED, "needs_confirmation")
    with pytest.raises(ValueError):
        apple.executor(app, builtin.APPLE_CREATE_EVENT)
    assert helper.asked == []


async def test_an_event_is_added_with_a_receipt(app, helper):
    outcome = await add(app)
    assert outcome.receipt is not None and outcome.line == "It's added to your calendar."
    assert helper.asked[-1]["args"] == {
        "key": KEY, "title": "Dentist", "allDay": False, "start": "2026-11-20T20:00:00Z",
        "end": "2026-11-20T21:00:00Z", "timeZone": ZONE}
    (row,) = app.state.store.pool.tool_calls
    assert "Dentist" not in str(row["args"]) and "made-0" not in str(row)
    assert (await add(app)).result == outcome.result and len(helper.made) == 1      # the same key


async def test_whole_days_and_a_reminder(app, helper):
    assert (await add(app, {**NEW_EVENT, "start": "2026-11-20", "end": "2026-11-22"})).executed
    assert helper.asked[-1]["args"]["allDay"] is True and helper.asked[-1]["args"]["end"] == "2026-11-22"
    name = builtin.APPLE_CREATE_REMINDER
    args = {"title": "Milk", "when": "With no due date", "time_zone": ZONE}
    outcome = await runtime.call(app, name, args, YES, apple.executor(app, name, key="b" * 32))
    assert outcome.executed and "due" not in helper.asked[-1]["args"]


@pytest.mark.parametrize("start,end", [("2026-11-20", "2026-11-20T20:00:00+00:00"), ("2026-11-21", "2026-11-20"),
                                       ("2026-11-20", "2026-11-20"), ("2026-02-30", "2026-03-02")])
async def test_times_that_do_not_fit_send_nothing(app, helper, start, end):
    outcome = await add(app, {**NEW_EVENT, "start": start, "end": end})
    assert (outcome.status, outcome.error_code) == (audit.FAILED, "bad_time") and helper.asked == []


@pytest.mark.parametrize("raw", [b"", b"nonsense\n", as_result({}), as_result({"id": 7}),
                                 b"x" * (apple.MAX_ANSWER_BYTES + 10) + b"\n"])
async def test_a_write_whose_outcome_is_unknown_is_never_claimed_or_denied(app, helper, raw):
    helper.raw = raw
    outcome = await add(app)
    assert (outcome.status, outcome.error_code) == (audit.TIMED_OUT, apple.OUTCOME_UNKNOWN)
    assert outcome.line == "I'm not sure that event was saved." and outcome.receipt is None
    assert gate.find_action_claim(outcome.line) is None


async def test_the_helpers_own_word_for_unknown_and_for_no_default(app, helper):
    helper.error = "outcome_unknown"
    assert (await add(app)).status == audit.TIMED_OUT
    helper.error = "no_default_list"
    outcome = await add(app)
    assert (outcome.status, outcome.error_code) == (audit.FAILED, apple.NO_DEFAULT_LIST)


# ── who may ─────────────────────────────────────────────────────────────────


async def test_with_isolation_only_the_person_named_is_answered(app, helper):
    mine, theirs = tenancy.tenant_key("owner"), tenancy.tenant_key("someone else")
    for named, tenant, ok in ((None, mine, False), (mine, theirs, False), (mine, mine, True)):
        app.state.settings.apple_helper_tenant = named
        with tenancy.tenant_scope(tenant):
            outcome = await read(app)
            assert await apple.problem(app) == (None if ok else apple.NOT_THIS_PERSON)
        assert outcome.executed is ok
        if not ok:
            assert (outcome.status, outcome.error_code) == (audit.REFUSED, apple.NOT_THIS_PERSON)
    assert helper.ops["events"] == 1


def test_which_products_have_it_and_what_the_records_say():
    registry = default_registry()
    for mode, has in (("personal", True), ("ideascribe", True), ("senior_care", False), ("classroom", False)):
        offered = {s.name for s in registry.offered(
            mode, decide(mode=mode, profile_allowed=True, privacy_mode="offline"))}
        assert (set(builtin.APPLE_TOOLS) & offered) == (set(builtin.APPLE_TOOLS) if has else set())
    reads = [registry.get(n) for n in (builtin.APPLE_EVENTS, builtin.APPLE_REMINDERS)]
    writes = [registry.get(n) for n in (builtin.APPLE_CREATE_EVENT, builtin.APPLE_CREATE_REMINDER)]
    assert all(s.private_result and s.untrusted_result and s.confirm == "none" for s in reads)
    assert all(s.side_effect == "write" and s.confirm == "ask" for s in writes)


def test_a_success_line_needs_its_own_receipt():
    for line, own, other in (("It's added to your calendar.", builtin.APPLE_CREATE_EVENT, builtin.APPLE_CREATE_REMINDER),
                             ("It's added to your Apple Reminders.", builtin.APPLE_CREATE_REMINDER, builtin.APPLE_CREATE_EVENT)):
        assert gate.check_action_claim(line, [own])[0] == "pass"
        assert gate.check_action_claim(line, [other])[0] == "replace"
        assert gate.check_action_claim(line, [])[0] == "replace"


def test_the_settings_are_read(monkeypatch, tmp_path):
    empty = tmp_path / "env"
    empty.write_text("")
    monkeypatch.setenv("VOXSCRIBE_APPLE_CALENDARS_EXCLUDE", "Work, Bin Days ,")
    monkeypatch.setenv("VOXSCRIBE_APPLE_HELPER_TENANT", " t_1 ")
    config = Config.from_env(str(empty))
    assert config.apple_calendars_exclude == ("work", "bin days") and config.apple_helper_tenant == "t_1"


async def test_nothing_asked_or_answered_is_logged(app, helper, caplog):
    helper.events = [event("Secret lunch", "2026-11-20T14:00:00Z", "2026-11-20T15:00:00Z")]
    with caplog.at_level(logging.DEBUG):
        await read(app)
        await add(app)
        helper.raw = b"nonsense\n"
        await read(app)
    assert not any(w in caplog.text for w in ("Secret", "Dentist", "2026-11-20", helper.token))


def test_the_store_is_not_opened_for_an_app_without_settings():
    assert apple.allowed(SimpleNamespace(state=SimpleNamespace())) is True
