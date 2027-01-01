"""The outbox: one row for one occasion, a lease that runs out, receipts that mean what they say, and what stays private
(VOX-NTF-001 to 004). Real: the engine, its routes and Postgres. Invented words only."""
from __future__ import annotations

import asyncio
import io
import json
import logging
import tarfile
from datetime import UTC, datetime, timedelta

import pytest

from app.local import tenancy
from app.local.outbox import store as o
from app.local.outbox.store import Outbox
from app.local.voice import reminder_store as rs
from app.local.voice.due_scheduler import DueScheduler

SECRET = "marmalade for Ottoline"


class Hands:
    def __init__(self, clock) -> None:
        self.now = clock


@pytest.fixture
def outbox(app):
    return Outbox.for_app(app)


@pytest.fixture
def reminders(app):
    return rs.ReminderStore.for_pool(app.state.store.pool)


async def rows(app, sql: str, params=()) -> list[tuple]:
    async with app.state.store.pool.connection() as conn:
        return await (await conn.execute(sql, params)).fetchall()


async def put(outbox, clock, key="reminder:1", **change):
    given = dict(key=key, kind=o.REMINDER, ref="1", now=clock(), about_at=clock(), until_at=clock() + timedelta(hours=12))
    return (await outbox.put(**given | change))[0]


async def fire(app, clock, **kw) -> DueScheduler:
    scheduler = DueScheduler(app, clock=Hands(clock), **kw)
    await scheduler.fire_due(clock())
    await scheduler.settle()
    return scheduler


async def due(reminders, clock, text=SECRET) -> rs.Item:
    return await reminders.add(kind="reminder", text=text, fire_at=clock(), time_zone="UTC", created_at=clock())


# ── the rows ─────────────────────────────────────────────────────────────────


async def test_the_same_occasion_is_one_row_whoever_writes_it(outbox, clock, app):
    made = await asyncio.gather(*(outbox.put(key="k", kind=o.REMINDER, ref="1", now=clock(), about_at=clock(),
                                             until_at=clock() + timedelta(hours=1)) for _ in range(5)))
    assert len({n.id for n, _ in made}) == 1 and [new for _, new in made].count(True) == 1
    assert await rows(app, "SELECT count(*) FROM notifications") == [(1,)]


async def test_one_worker_has_it_and_a_lease_that_ran_out_gives_it_back(outbox, clock):
    notice = await put(outbox, clock)
    lease = timedelta(minutes=2)
    taken = [n for n in await asyncio.gather(*(outbox.take(notice.id, clock(), lease) for _ in range(4))) if n]
    assert len(taken) == 1 and taken[0].state == o.TAKEN
    clock.forward(minutes=1)
    assert await outbox.take(notice.id, clock(), lease) is None
    clock.forward(minutes=1)
    assert (await outbox.take(notice.id, clock(), lease)).attempts == 2     # the worker was killed: another one has it now
    clock.forward(minutes=2)
    assert await outbox.take(notice.id, clock(), lease, most=2) is None


async def test_let_go_until_a_time(outbox, clock):
    notice = await put(outbox, clock)
    await outbox.take(notice.id, clock(), timedelta(minutes=2))
    await outbox.let_go(notice.id, next_at=clock() + timedelta(seconds=30))
    assert await outbox.take(notice.id, clock(), timedelta(minutes=2)) is None
    clock.forward(seconds=30)
    assert await outbox.take(notice.id, clock(), timedelta(minutes=2)) is not None


async def test_a_channel_is_used_once_unless_it_is_known_not_to_have_told_it(outbox, clock):
    notice = await put(outbox, clock)
    assert await outbox.begin(notice.id, o.VOICE, clock()) and not await outbox.begin(notice.id, o.VOICE, clock())
    assert await outbox.give(notice.id, clock()) and not await outbox.give(notice.id, clock())
    await outbox.receipt(notice.id, o.VOICE, o.REFUSED, clock(), reason="person_speaking")
    assert (await outbox.get(notice.id)).state == o.OPEN
    assert await outbox.give(notice.id, clock())                            # it was not heard: once more is right
    clock.forward(minutes=2)
    await outbox.lapse(clock())
    assert (await outbox.tries(notice.id))[-1].state == o.UNKNOWN
    assert not await outbox.give(notice.id, clock())                        # nobody knows: never again by voice
    late = await outbox.receipt(notice.id, o.VOICE, o.SAID, clock())        # and a receipt that comes late is believed
    assert late.state == o.TOLD


async def test_what_the_receipts_mean(outbox, clock, heard):
    shown, seen, failed = [await put(outbox, clock, key=k) for k in "abc"]
    for notice in (shown, seen, failed):
        await outbox.ask_banner(notice, clock())
    assert (await outbox.receipt(shown.id, o.BANNER, o.SHOWN, clock())).state == o.TOLD
    assert (await outbox.receipt(shown.id, o.BANNER, o.SHOWN, clock())).state == o.TOLD         # twice is once
    assert (await outbox.receipt(seen.id, o.LIST, o.SEEN, clock())).state == o.SEEN             # a list needs no asking
    assert (await outbox.receipt(failed.id, o.BANNER, o.FAILED, clock(), reason="not_allowed")).state == o.OPEN
    assert (await outbox.receipt(seen.id, o.BANNER, o.SHOWN, clock())).state == o.SEEN          # never back to less
    assert await outbox.banners(clock()) == []
    states = [d["state"] for k, d in heard if k == o.CHANGED and d["notificationId"] == shown.id]
    assert states == ["open", "told"]


async def test_what_the_mac_refused_to_show_is_wanted_once_more_when_the_app_starts(outbox, clock, client):
    refused, seen, shown, old = [await put(outbox, clock, key=k) for k in "abcd"]
    for notice in (refused, seen, shown, old):
        await outbox.ask_banner(notice, clock())
    for notice in (refused, seen, old):
        await outbox.receipt(notice.id, o.BANNER, o.FAILED, clock(), reason="not_allowed")
    await outbox.receipt(shown.id, o.BANNER, o.SHOWN, clock())
    await outbox.receipt(seen.id, o.LIST, o.SEEN, clock())                  # read in the app meanwhile
    async with outbox._transaction() as conn:
        await conn.execute("UPDATE notifications SET created_at = created_at - interval '2 days' WHERE id = %s", (old.id,))
    assert (await client.get("/v1/notifications/banners")).json()["items"] == []
    for _ in range(5):                                                      # an app that starts often asks three times in all
        assert (await client.post("/v1/notifications/banners/again")).status_code == 204
        for item in (wanted := (await client.get("/v1/notifications/banners")).json()["items"]):
            assert item["id"] == refused.id
            await outbox.receipt(item["id"], o.BANNER, o.FAILED, clock(), reason="not_signed")
    assert wanted == [] and len(await outbox.tries(refused.id)) == 3


async def test_past_its_time_it_is_listed_as_missed_and_not_told(outbox, clock):
    notice = await put(outbox, clock)
    await outbox.ask_banner(notice, clock())
    clock.forward(hours=12)
    assert [n.id for n in await outbox.lapse(clock())] == [notice.id]
    assert (await outbox.get(notice.id)).state == o.MISSED and await outbox.banners(clock()) == []
    assert [n.id for n in await outbox.unseen(clock())] == [notice.id]
    clock.forward(days=8)
    assert await outbox.unseen(clock()) == []


# ── a reminder ───────────────────────────────────────────────────────────────


async def test_a_reminder_nobody_received_is_there_for_the_app_that_comes_later(app, client, clock, reminders):
    item = await due(reminders, clock)
    await fire(app, clock)
    [open_] = (await client.get("/v1/notifications")).json()["items"]
    assert (open_["kind"], open_["ref"], open_["text"], open_["state"]) == ("reminder", item.id, SECRET, "open")
    [banner] = (await client.get("/v1/notifications/banners")).json()["items"]
    assert banner["words"] == {"title": "Reminder", "body": SECRET} and banner["silent"] is False
    assert SECRET not in json.dumps(banner["neutral"])                      # a locked screen shows none of it
    sent = await client.post(f"/v1/notifications/{banner['id']}/receipts", json={"channel": "banner", "state": "shown"})
    assert sent.json()["state"] == "told"
    assert (await client.get("/v1/notifications/banners")).json()["items"] == []
    after = await reminders.get(item.id)
    assert (after.speak_owed, after.spoken) == (False, False)               # they have it, and nobody said it


async def test_a_line_that_was_cut_short_is_owed_and_one_that_was_heard_is_not(app, clock, reminders):
    from app.local.voice.host import InitiatedResult

    class Voice:
        whole = False

        def on_session_open(self, _listener): ...

        async def speak_initiated(self, u):
            return InitiatedResult(True, False, "spoken", u.line, whole=self.whole)

    item, voice = await due(reminders, clock), Voice()
    scheduler = await fire(app, clock, speaker=voice)
    assert ((await reminders.get(item.id)).spoken, (await reminders.get(item.id)).speak_owed) == (False, True)
    voice.whole = True
    await scheduler._speak_owed(None)
    assert ((await reminders.get(item.id)).spoken, (await reminders.get(item.id)).speak_owed) == (True, False)


async def test_a_line_that_was_going_out_when_the_engine_stopped_is_not_said_again(app, clock, reminders, outbox):
    """The rows a killed engine leaves: the item in delivery, the line out, no word of how far it got."""
    item = await due(reminders, clock)
    await reminders.claim_due(clock())
    notice = await put(outbox, clock, key=f"reminder:{item.id}", ref=item.id)
    await outbox.give(notice.id, clock())
    said = []

    class Voice:
        def on_session_open(self, _listener): ...

        async def speak_initiated(self, u):
            said.append(u.line)

    clock.forward(minutes=1)
    after = DueScheduler(app, clock=Hands(clock), speaker=Voice())
    await after.recover(clock())
    await after.settle()
    assert said == [] and (await outbox.get(notice.id)).state == o.OPEN     # on the screen, where it can be read
    assert [n.id for n, _sound in await outbox.banners(clock())] == [notice.id]


async def test_in_quiet_hours_the_banner_makes_no_sound_and_the_line_is_still_owed(app, client, clock, reminders, monkeypatch):
    from app.local.voice import due_scheduler

    monkeypatch.setattr(due_scheduler, "in_quiet_hours", lambda *_: True)
    item = await due(reminders, clock)
    await fire(app, clock)
    [banner] = (await client.get("/v1/notifications/banners")).json()["items"]
    assert banner["silent"] is True
    await client.post(f"/v1/notifications/{banner['id']}/receipts", json={"channel": "banner", "state": "shown"})
    assert (await reminders.get(item.id)).speak_owed is True                # VOX-TLS-008 item 5
    await client.post(f"/v1/notifications/{banner['id']}/receipts", json={"channel": "banner", "state": "seen"})
    assert (await reminders.get(item.id)).speak_owed is False


async def test_the_other_products_tell_as_they_did(app, clock, reminders, monkeypatch, heard):
    from app.local.voice import due_scheduler

    monkeypatch.setattr(due_scheduler, "product_mode", lambda _app: "senior_care")
    item = await due(reminders, clock)
    await fire(app, clock)
    after = await reminders.get(item.id)
    assert (after.status, after.speak_owed) == (rs.FIRED, False)
    assert await rows(app, "SELECT count(*) FROM notifications") == [(0,)] and not [k for k, _ in heard if k == o.CHANGED]


# ── the brief ────────────────────────────────────────────────────────────────


async def test_a_brief_stopped_after_it_was_made_is_not_made_twice(app, client, clock, monkeypatch):
    from app.local.chief_of_staff.schedule import LEASE, BriefSchedule
    from app.local.chief_of_staff.store import ChiefStore

    clock.forward(hours=-1)
    await client.put("/v1/chief-of-staff/settings", json={"enabled": True, "time": "07:00"})
    clock.forward(hours=1)

    async def stopped(*_a):
        raise ConnectionError

    with monkeypatch.context() as patch:
        patch.setattr(ChiefStore, "claim_day", stopped)
        with pytest.raises(ConnectionError):
            await (await BriefSchedule(app, missed_window=timedelta(hours=12)).due())()
    clock.forward(seconds=LEASE.total_seconds())
    again = BriefSchedule(app, missed_window=timedelta(hours=12))
    await (await again.due())()
    assert await rows(app, "SELECT count(*) FROM briefs") == [(1,)] and await again.due() is None
    [banner] = (await client.get("/v1/notifications/banners")).json()["items"]
    assert banner["kind"] == "brief" and banner["words"]["title"] == "Your brief is ready"
    await client.post(f"/v1/notifications/{banner['id']}/receipts", json={"channel": "banner", "state": "shown"})
    assert await again.greeting() is None                                   # told once is enough


async def test_a_brief_that_cannot_be_made_is_tried_three_times(app, client, clock, monkeypatch):
    from app.local.chief_of_staff import schedule as module

    clock.forward(hours=-1)
    await client.put("/v1/chief-of-staff/settings", json={"enabled": True, "time": "07:00"})
    clock.forward(hours=1)

    async def broken(*_a, **_k):
        raise RuntimeError

    monkeypatch.setattr(module.brief, "make", broken)
    schedule, tries = module.BriefSchedule(app, missed_window=timedelta(hours=12)), 0
    for _ in range(6):
        if (work := await schedule.due()) is not None:
            tries += 1
            with pytest.raises(RuntimeError):
                await work()
        clock.forward(minutes=5)
    assert tries == 3 and (await schedule.next_at()).date() > clock().date()


# ── the routes, and what stays private ───────────────────────────────────────


async def test_a_receipt_is_a_code_and_never_a_word(client, outbox, clock):
    notice = await put(outbox, clock)
    for wrong in ({"channel": "voice", "state": "refused", "reason": "Talking to Ottoline"}, {"channel": "phone", "state": "said"},
                  {"channel": "voice", "state": "heard"}):
        assert (await client.post(f"/v1/notifications/{notice.id}/receipts", json=wrong)).status_code == 400
    for unknown in ("nothing", "00000000-0000-0000-0000-000000000000"):
        got = await client.post(f"/v1/notifications/{unknown}/receipts", json={"channel": "voice", "state": "said"})
        assert got.status_code == 404


async def test_words_the_gate_refuses_are_neither_stored_nor_shown(app, client, clock, reminders, monkeypatch):
    monkeypatch.setattr(DueScheduler, "_passes", lambda *_: False)
    await due(reminders, clock)
    await fire(app, clock)
    assert await rows(app, "SELECT text FROM notifications") == [(None,)]
    [banner] = (await client.get("/v1/notifications/banners")).json()["items"]
    assert SECRET not in json.dumps(banner)


async def test_no_word_in_an_event_or_a_log(app, client, clock, reminders, heard, caplog):
    with caplog.at_level(logging.DEBUG):
        await due(reminders, clock)
        await fire(app, clock)
        [banner] = (await client.get("/v1/notifications/banners")).json()["items"]
        await client.post(f"/v1/notifications/{banner['id']}/receipts", json={"channel": "banner", "state": "seen"})
    assert SECRET not in caplog.text
    assert SECRET not in json.dumps([d for k, d in heard if k != "reminder.due"], default=str)     # the app's own event has it


async def test_export_has_it_erase_takes_it_and_time_takes_its_words(app, client, clock, reminders):
    from app.local.retention import run_sweep_once

    await due(reminders, clock)
    await fire(app, clock)
    archive = await client.get("/v1/data/export", headers={"X-Confirm": "export"})
    with tarfile.open(fileobj=io.BytesIO(archive.content)) as tar:
        kept = tar.extractfile("tables/notifications.jsonl").read().decode()
        assert SECRET in kept and "tables/notification_tries.jsonl" in tar.getnames()
    async with app.state.store.pool.connection() as conn:
        await conn.execute("UPDATE notifications SET created_at = now() - interval '31 days'")
    await run_sweep_once(app.state.store.pool, 0, 0, told=True)
    assert await rows(app, "SELECT text, state FROM notifications") == [(None, "open")]
    async with app.state.store.pool.connection() as conn:
        await conn.execute("UPDATE notifications SET created_at = now() - interval '91 days'")
    await run_sweep_once(app.state.store.pool, 0, 0, told=True)
    assert await rows(app, "SELECT count(*) FROM notification_tries") == [(0,)]
    await due(reminders, clock)
    await fire(app, clock)
    assert (await client.delete("/v1/data", headers={"X-Confirm": "delete-all"})).status_code == 204
    assert await rows(app, "SELECT count(*) FROM notifications") == [(0,)]


async def test_one_person_never_sees_what_another_was_told(tenant_engine):
    client, app, as_user = tenant_engine
    ada, ben = as_user("ada-uuid"), as_user("ben-uuid")
    for who in (ada, ben):
        await client.get("/v1/notifications", headers=who)
    now = datetime.now(UTC)
    with tenancy.tenant_scope(tenancy.tenant_key("ada-uuid")):
        notice, _ = await Outbox.for_app(app).put(key="k", kind=o.REMINDER, ref="1", now=now, about_at=now, text=SECRET,
                                                  until_at=now + timedelta(hours=1))
    assert len((await client.get("/v1/notifications", headers=ada)).json()["items"]) == 1
    assert (await client.get("/v1/notifications", headers=ben)).json()["items"] == []
    got = await client.post(f"/v1/notifications/{notice.id}/receipts", headers=ben, json={"channel": "list", "state": "seen"})
    assert got.status_code == 404


async def test_a_line_that_follows_a_reply_is_said_once_its_player_says_so(app, client, clock, reminders, monkeypatch):
    from app.local import llm_adapter

    async def talk(*_a, **_k):
        yield "Of course."

    monkeypatch.setattr(llm_adapter, "stream_reply", talk)
    item = await due(reminders, clock)
    await fire(app, clock)
    answer = (await client.post("/v1/voice/turns", json={"text": "how are you today"})).json()
    assert answer["sentences"][-1]["text"].startswith("Earlier, you had a reminder") and len(answer["told"]) == 1
    assert (await reminders.get(item.id)).spoken is False
    await client.post(f"/v1/notifications/{answer['told'][0]}/receipts", json={"channel": "voice", "state": "said"})
    assert (await reminders.get(item.id)).spoken is True
