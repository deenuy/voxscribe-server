"""Apple calendars and reminders on the engine's own Mac (VOX-TLS-011, VOX-TLS-017).

The engine never touches the calendar store. A small app, the VoxScribe Calendar Helper (helper/),
holds the permission and answers a fixed set of requests on a Unix socket in a folder only this user
can open. This module is its client, and the executors of the four `apple.*` records:

    apple.calendar_events         read     events between two instants
    apple.reminders               read     open entries of Apple Reminders
    apple.create_calendar_event   write    one event, only with a yes (confirm: ask)
    apple.create_reminder         write    one entry in Apple Reminders, only with a yes

    executor(app, name, key=)     what the tool runtime runs. A write needs `key`: the same key never
                                  makes a second entry
    status(folder), problem(app)  what the helper is allowed to do, and why it cannot be used now.
                                  Asking never causes a permission question
    python -m app.local.tools.apple    prints that status

Codes on the audit row, each a state a person can be told about (voice/apple_dialog.py has the lines):

    helper_absent      not installed, not running, or it went away before it answered
    helper_untrusted   its folder or token is not private to this user, or it refuses the token
    not_permitted      nobody has allowed calendars (or reminders) in the helper yet
    bad_answer         what came back is not an answer this module knows
    outcome_unknown    a write was sent and its answer did not come: it is never claimed
    not_this_person    tenant isolation is on and the caller is not the person the helper belongs to

Titles are the person's own data and untrusted text: they go back to the caller and nowhere else.
Nothing here logs one, and no error carries one.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import stat
import sys
import unicodedata
import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta, tzinfo
from pathlib import Path
from typing import Any

from app.local import tenancy
from app.local.tools import audit, builtin
from app.local.tools.runtime import Execute, ToolFailed, ToolRefused, ToolResult

PROTOCOL = 1
FOLDER = Path.home() / "Library" / "Application Support" / "VoxScribe Calendar Helper"
MAX_ANSWER_BYTES = 1024 * 1024
CONNECT_S = 1.0
STATUS_S = 2.0
MAX_ITEMS = 200                      # what the helper sends at most (helper/Core/Wire.swift)
MAX_TITLE = 200
ZONES_APART = timedelta(hours=14)    # an all-day event is a day in the Mac's zone, not in ours

ABSENT, UNTRUSTED = "helper_absent", "helper_untrusted"
NOT_PERMITTED, BAD_ANSWER = "not_permitted", "bad_answer"
OUTCOME_UNKNOWN, NOT_THIS_PERSON = "outcome_unknown", "not_this_person"
NO_DEFAULT_LIST = "no_default_list"
_UNAUTHORIZED = "unauthorized"
# The helper's codes that are passed on as they are. Any other is bad_answer.
_CODES = frozenset({NOT_PERMITTED, OUTCOME_UNKNOWN, NO_DEFAULT_LIST, _UNAUTHORIZED, "failed",
                    "bad_request", "too_large", "unsupported_version", "unknown_op",
                    "window_too_wide"})
GRANTED = "granted"
_ACCESS = frozenset({GRANTED, "denied", "restricted", "not_asked", "write_only"})


class HelperGone(ToolFailed):
    """No answer came. For a read that is the unreachable line; for a write that had been sent it is
    "I'm not sure", never "done" and never "not done"."""

    status = audit.TIMED_OUT


# ── the socket ──────────────────────────────────────────────────────────────


def _token(folder: Path) -> str:
    """The helper's token. Refused unless the folder and the file are this user's alone, so another
    account on the Mac cannot stand in for the helper."""
    try:
        about = os.lstat(folder)
        fd = os.open(folder / "token", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        raise HelperGone(ABSENT) from None
    try:
        mine = os.fstat(fd)
        if not (stat.S_ISDIR(about.st_mode) and stat.S_ISREG(mine.st_mode)
                and all(s.st_uid == os.getuid() and not s.st_mode & 0o077 for s in (about, mine))):
            raise ToolFailed(UNTRUSTED)
        return os.read(fd, 256).decode("ascii", "replace").strip()
    finally:
        os.close(fd)


async def request(op: str, args: Mapping[str, Any] | None = None, *, folder: Path,
                  writes: bool = False) -> Mapping[str, Any]:
    """One request and its result. Raises ToolFailed with a code; the caller bounds the time."""
    for attempt in (1, 2):
        try:
            return await _once(op, dict(args or {}), folder, writes)
        except ToolFailed as exc:
            if exc.code != _UNAUTHORIZED:
                raise
            if attempt == 2:
                raise ToolFailed(UNTRUSTED) from None
            # The helper started again between reading its token and using it: read the new one.
            # It refused the request before looking at it, so nothing was done twice.
    raise AssertionError("unreachable")


async def _once(op: str, args: dict, folder: Path, writes: bool) -> Mapping[str, Any]:
    token, call_id = _token(folder), uuid.uuid4().hex
    line = json.dumps({"v": PROTOCOL, "id": call_id, "token": token, "op": op, "args": args})
    try:
        async with asyncio.timeout(CONNECT_S):
            reader, writer = await asyncio.open_unix_connection(str(folder / "socket"),
                                                                limit=MAX_ANSWER_BYTES)
    except (OSError, TimeoutError):
        raise HelperGone(ABSENT) from None
    lost = HelperGone(OUTCOME_UNKNOWN if writes else ABSENT)
    unread = HelperGone(OUTCOME_UNKNOWN) if writes else ToolFailed(BAD_ANSWER)
    try:
        writer.write(line.encode() + b"\n")
        await writer.drain()
        answer = await reader.readline()
    except ValueError:                       # longer than MAX_ANSWER_BYTES
        raise unread from None
    except OSError:
        raise lost from None
    finally:
        writer.transport.abort()             # never waits for the other side
    if not answer.endswith(b"\n"):
        raise lost
    try:
        said = json.loads(answer)
    except (ValueError, RecursionError):
        raise unread from None
    if not isinstance(said, dict) or said.get("v") != PROTOCOL:
        raise unread
    if said.get("ok") is False:
        # Only a refusal that came before the request was read has no id to repeat.
        code = said.get("error")
        if code in _CODES and said.get("id") in (call_id, ""):
            raise (HelperGone if code == OUTCOME_UNKNOWN else ToolFailed)(code)
        raise unread
    if said.get("ok") is not True or said.get("id") != call_id or not isinstance(said.get("result"), dict):
        raise unread
    return said["result"]


async def status(folder: Path) -> dict[str, str]:
    """{"calendar": granted | denied | restricted | not_asked | write_only, "reminders": the same}."""
    try:
        async with asyncio.timeout(STATUS_S):
            said = await request("status", folder=folder)
    except TimeoutError:
        raise HelperGone("timeout") from None
    access = {kind: said.get(kind) for kind in ("calendar", "reminders")}
    if not all(isinstance(v, str) and v in _ACCESS for v in access.values()):
        raise ToolFailed(BAD_ANSWER)
    return access


async def problem(app, *kinds: str) -> str | None:
    """Why the helper cannot be used for `kinds` now (a code), or None when it can. Asks it."""
    if not allowed(app):
        return NOT_THIS_PERSON
    try:
        access = await status(folder_of(app))
    except ToolFailed as exc:
        return exc.code
    return None if all(access[k] == GRANTED for k in kinds) else NOT_PERMITTED


# ── what comes back ─────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Event:
    """`start` and `end` are aware instants, or for an all-day event the first day and the day after
    the last one."""

    id: str
    title: str
    calendar: str
    start: datetime | date
    end: datetime | date
    all_day: bool
    # Optional clues from the helper (an older helper sends none): a plain place, a meeting link in
    # the entry (the link itself is never sent), a repeat, and a tentative answer.
    place: str | None = None
    online: bool = False
    recurring: bool = False
    tentative: bool = False


@dataclass(frozen=True)
class Reminder:
    id: str
    title: str
    list: str
    due: datetime | date | None


def clean(text: Any) -> str:
    """Text from outside as one bounded line with nothing invisible in it."""
    if not isinstance(text, str):
        raise ToolFailed(BAD_ANSWER)
    plain = "".join(c if unicodedata.category(c)[0] not in "CZ" else " "
                    for c in unicodedata.normalize("NFC", text[:MAX_TITLE * 4])
                    if unicodedata.category(c) != "Cf")
    return " ".join(plain.split())[:MAX_TITLE].strip()


_DAY = re.compile(r"\d{4}-\d{2}-\d{2}", re.ASCII)


def _moment(text: Any) -> datetime | date:
    """A day or an instant. Raises ValueError."""
    if not isinstance(text, str) or len(text) > 40:
        raise ValueError
    if _DAY.fullmatch(text):
        return date.fromisoformat(text)
    found = datetime.fromisoformat(text.replace("Z", "+00:00"))
    if found.utcoffset() is None:
        raise ValueError
    return found


def _rows(result: Mapping, name: str) -> tuple[list[Mapping], bool]:
    rows, more = result.get(name), result.get("truncated")
    if (not isinstance(rows, list) or len(rows) > MAX_ITEMS or not isinstance(more, bool)
            or not all(isinstance(r, dict) and isinstance(r.get("id"), str) for r in rows)):
        raise ToolFailed(BAD_ANSWER)
    return rows, more


def _event(row: Mapping) -> Event:
    try:
        start, end = _moment(row.get("start")), _moment(row.get("end"))
        all_day = row.get("allDay")
        if isinstance(start, datetime) is all_day or type(start) is not type(end) or end < start:
            raise ValueError
    except (ValueError, OverflowError):
        raise ToolFailed(BAD_ANSWER) from None
    place = clean(row["place"]) if isinstance(row.get("place"), str) else ""
    return Event(row["id"], clean(row.get("title")), clean(row.get("calendar")), start, end, all_day,
                 place=place or None, online=row.get("online") is True,
                 recurring=row.get("recurring") is True, tentative=row.get("tentative") is True)


def _reminder(row: Mapping) -> Reminder:
    try:
        due = None if row.get("due") is None else _moment(row["due"])
    except (ValueError, OverflowError):
        raise ToolFailed(BAD_ANSWER) from None
    return Reminder(row["id"], clean(row.get("title")), clean(row.get("list")), due)


def _inside(event: Event, start: datetime, end: datetime, tz: tzinfo) -> bool:
    """Does the event touch [start, end)? An event with no length counts at its moment; an all-day
    event counts on its days as they are named in `tz`."""
    if event.all_day:
        last = (end.astimezone(tz) - timedelta(microseconds=1)).date()
        return event.start <= last and event.end > start.astimezone(tz).date()
    if event.start == event.end:
        return start <= event.start < end
    return event.start < end and event.end > start


def in_order(event: Event, start: datetime, tz: tzinfo) -> tuple:
    """Sort key: by day, all-day events first in their day, then by time. What began before `start`
    is taken to begin there."""
    if event.all_day:
        return max(event.start, start.astimezone(tz).date()), 0, 0.0, event.title
    begins = max(event.start, start)
    return begins.astimezone(tz).date(), 1, begins.timestamp(), event.title


# ── the executors ───────────────────────────────────────────────────────────


def allowed(app) -> bool:
    """The helper holds one person's calendars. With tenant isolation on, only the tenant that the
    operator named may use it; with none named, nobody may."""
    tenant = tenancy.current_tenant()
    named = getattr(getattr(app.state, "settings", None), "apple_helper_tenant", "") or None
    return tenant is None or tenant == named


def folder_of(app) -> Path:
    return getattr(app.state, "apple_helper_dir", None) or FOLDER


def write_key(*parts: str | None) -> str:
    """The idempotency key of one approved write: the same approval always gives the same key."""
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()[:32]


def executor(app, name: str, *, key: str | None = None) -> Execute:
    """What app/local/tools/runtime.py runs for one of the `apple.*` records."""
    from app.local.voice.reminder_store import device_zone, zone  # lazy: no import cycle

    settings, folder = getattr(app.state, "settings", None), folder_of(app)
    zone_name = device_zone(settings)
    tz = zone(zone_name)

    async def events(args: dict) -> ToolResult:
        start, end = datetime.fromisoformat(args["start"]), datetime.fromisoformat(args["end"])
        if start >= end:
            raise ToolFailed("bad_range")
        result = await request("events", {"start": _wire(start - ZONES_APART),
                                          "end": _wire(end + ZONES_APART)}, folder=folder)
        rows, more = _rows(result, "events")
        left_out = getattr(settings, "apple_calendars_exclude", ()) or ()
        found = sorted((e for e in map(_event, rows)
                        if _inside(e, start, end, tz) and e.calendar.casefold() not in left_out),
                       key=lambda e: in_order(e, start, tz))
        return _listed(found, more, lambda e: f"{_when(e, tz)}: {e.title or 'no title'} ({e.calendar})")

    async def reminders(_args: dict) -> ToolResult:
        rows, more = _rows(await request("reminders", folder=folder), "reminders")
        found = [_reminder(r) for r in rows]
        return _listed(found, more, lambda r: f"{r.title or 'no title'} ({r.list})"
                       + (f", due {_stamp(r.due, tz)}" if r.due else ""))

    async def create(args: dict) -> ToolResult:
        if name == builtin.APPLE_CREATE_EVENT:
            op, sent = "create_event", _new_event(args)
        else:
            op, sent = "create_reminder", {}
            if "due" in args:
                sent["due"] = _wire(datetime.fromisoformat(args["due"]))
        result = await request(op, {**sent, "key": key, "title": args["title"],
                                    "timeZone": args["time_zone"]}, folder=folder, writes=True)
        made = result.get("id")
        if not isinstance(made, str) or not made:
            raise HelperGone(OUTCOME_UNKNOWN)
        # The identifier is the store's own; the row keeps a digest that a retry gives again.
        ref = hashlib.sha256(made.encode()).hexdigest()[:32]
        return ToolResult(fields={"entry": ref}, ref=ref)

    run = {builtin.APPLE_EVENTS: events, builtin.APPLE_REMINDERS: reminders,
           builtin.APPLE_CREATE_EVENT: create, builtin.APPLE_CREATE_REMINDER: create}[name]
    if run is create and not key:
        raise ValueError("a write needs its idempotency key")

    async def guarded(args: dict) -> ToolResult:
        if not allowed(app):
            raise ToolRefused(NOT_THIS_PERSON)
        return await run(args)

    return guarded


# The first sentence of an answer that reads entries out (voice/apple_dialog.py fills it). It holds no
# title; everything after it may.
EVENTS_INTRO = "You have {count} {when}."
EVENTS_REST = "Here's the rest of your calendar."          # the same, for the others of a long answer (voice/calendar_rest.py)
REMINDERS_INTRO = "You have {count} open in Apple Reminders."
_READ_OUT = re.compile(r"\bYou have (?:at least )?[a-z][a-z -]* (?:events? [^.]*|reminders? open in Apple Reminders|to-dos? in [^.]*)\.|\bHere's the rest of your calendar\.")


def without_titles(history: Iterable[Mapping[str, Any]]) -> list[dict]:
    """A conversation as a model may see it. A title is text from outside that never reaches one
    (VOX-TLS-011 item 5), so what the assistant read out is cut after its first sentence."""
    kept = []
    for message in history:
        said = message.get("content")
        found = _READ_OUT.search(said) if message.get("role") == "assistant" and isinstance(said, str) else None
        kept.append({**message, "content": said[:found.end()]} if found else dict(message))
    return kept


def _wire(at: datetime) -> str:
    return at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _new_event(args: Mapping) -> dict:
    try:
        start, end = _moment(args["start"]), _moment(args["end"])
        if type(start) is not type(end) or start >= end:
            raise ValueError
    except (ValueError, OverflowError):
        raise ToolFailed("bad_time") from None
    if isinstance(start, datetime):
        return {"allDay": False, "start": _wire(start), "end": _wire(end)}
    return {"allDay": True, "start": start.isoformat(), "end": end.isoformat()}


def _stamp(at: datetime | date, tz: tzinfo) -> str:
    return at.astimezone(tz).strftime("%Y-%m-%d %H:%M") if isinstance(at, datetime) else at.isoformat()


def _when(event: Event, tz: tzinfo) -> str:
    if not event.all_day:
        return f"{_stamp(event.start, tz)} to {_stamp(event.end, tz)}"
    last = event.end - timedelta(days=1)
    return f"{event.start} all day" if last <= event.start else f"{event.start} to {last} all day"


def _listed(found: list, more: bool, line) -> ToolResult:
    """The entries for the caller to say, and as bounded text for a run."""
    text = "\n".join(map(line, found))
    return ToolResult(fields={"text": text[:builtin.MAX_RESULT_CHARS], "result_count": len(found),
                              "more": more}, items=tuple(found))


if __name__ == "__main__":
    try:
        print(json.dumps(asyncio.run(status(FOLDER))))
    except ToolFailed as exc:
        print(exc.code)
        sys.exit(1)
