"""Something to be done in the world, asked for in Ask (VOX-ANS-005): an event for the calendar, a reminder. Nothing is done without a yes to exactly that.

    wanted(text)        which tool the words ask for, by the rules of the voice assistant
    prepare(...)        the card, or the one question that is missing ("At what time?")
    decide(...)         a yes, a no, or a yes to changed values

What will be done lies in `ask_actions`, checked against the record of the tool. The page sends an id and a yes. A second press finds the row taken and gets the
same outcome. The call goes through the tool runtime like every other, which writes its audit row, and with the id of the card as the approval.
"""
from __future__ import annotations

import logging
import re
import uuid
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from app.local import answer_blocks as ab
from app.local.ask.lists import flat, when
from app.local.errors import InvalidRequestError, NotFoundError
from app.local.tools import apple, audit, builtin
from app.local.tools import runtime as tools
from app.local.tools.runtime import CallContext, ToolResult
from app.local.tools.spec import ArgsError
from app.local.voice import apple_dialog, reminder_dialog
from app.local.voice import reminder_store as rs
from app.local.voice import spoken_time as st
from app.local.voice.adapters.gate_policy import passes

log = logging.getLogger("app.local.ask.actions")

EVENT, REMINDER, APPLE_REMINDER = builtin.APPLE_CREATE_EVENT, builtin.REMINDER_CREATE, builtin.APPLE_CREATE_REMINDER
_KIND = {EVENT: ("create_event", "Add this to your calendar?", "Add to calendar"), REMINDER: ("set_reminder", "Set this reminder?", "Set reminder"), APPLE_REMINDER: ("add_reminder", "Add this to Apple Reminders?", "Add reminder")}
WAITS = timedelta(hours=24)
STUCK = timedelta(minutes=2)
_AGAIN = "I can only do this once and not again and again. Ask me for one of them."
_PASSED = "That time has passed. Give me another one."
_REFUSED = "I can't add that."
_UNSURE = "I'm not sure that this was saved. Look before you ask again."
_NOTHING_DONE = "Nothing was added."


# "Book a dentist appointment on Tuesday at 10": on a screen the card shows where it would go, so the word calendar is not needed. With a day or a time only.
_MEETS = re.compile(r"^(?:(?:please|vox|hey|ok|okay|can you|could you|would you)[\s,]+)*(?P<verb>schedule|book|arrange|set up|plan|add|create|put)\s+(?:an?\s+|the\s+|my\s+|another\s+)?(?:[\w'-]+\s+){0,3}?(?:meeting|call|appointment|event|lunch|dinner|breakfast|coffee|interview|session|visit|check-?up|review|1:1)\b(?=.*\b(?:today|tonight|tomorrow|noon|(?:mon|tues|wednes|thurs|fri|satur|sun)day|next|at|on|from)\b)", re.I)


def wanted(text: str) -> str | None:
    found = apple_dialog.match(text)
    if found is not None:
        return found.tool if found.tool in (EVENT, APPLE_REMINDER) else None
    if _MEETS.match(text):
        return EVENT
    return REMINDER if reminder_dialog.match_intent(text) == reminder_dialog.SET_REMINDER else None


# ── from the words to what will be done ──────────────────────────────────────


def _utc(at: datetime) -> str:
    return at.astimezone(UTC).isoformat(timespec="seconds")


def _args(tool: str, title: str, start: datetime | date | None, end: datetime | date | None, zone: str, now: datetime) -> dict:
    """As the record of the tool has them. Its `when` is the moment in spoken words, because the voice assistant reads it out."""
    tz, whole = rs.zone(zone), not isinstance(start, datetime)
    if start is None:
        said = apple_dialog.NO_DUE
    else:
        said = st.say_moment(datetime.combine(start, time(12), tz) if whole else start, now=now, tz=tz)
        said = f"{said.removesuffix(' at noon')}, all day" if whole else said if end is None else f"{said}, for {st.say_duration(end - start)}"
    said = said[:1].upper() + said[1:]
    if tool == REMINDER:
        return {"text": title, "fire_at": _utc(start), "when": said, "time_zone": zone}
    if tool == APPLE_REMINDER:
        return {"title": title, "when": said, "time_zone": zone} | ({"due": _utc(start)} if start else {})
    return {"title": title, "start": start.isoformat() if whole else _utc(start), "end": end.isoformat() if whole else _utc(end), "when": said, "time_zone": zone}


def _when(args: dict) -> str:
    """The same in digits, for a screen."""
    tz = rs.zone(args["time_zone"])
    start, end = (None if x is None else datetime.fromisoformat(x) if "T" in x else date.fromisoformat(x) for x in (args.get("start") or args.get("fire_at") or args.get("due"), args.get("end")))
    if start is None:
        return "No date"
    said = when(start, tz)
    if isinstance(end, datetime):
        return f"{said} to {end.astimezone(tz):%H:%M}" if end.astimezone(tz).date() == start.astimezone(tz).date() else f"{said} to {when(end, tz)}"
    if end is not None:
        return f"{said}, all day" if end - start <= timedelta(days=1) else f"{said} to {when(end - timedelta(days=1), tz)}, all day"
    return said


def _by_day(value: st.SpokenTime) -> st.SpokenTime:
    """"At nine" can be two times. The card shows one and lets it be changed, so nobody is asked: the one between seven and seven, which is most often meant."""
    both = (value, *value.alternatives)
    return next((v for v in both if 7 <= v.instant.astimezone(v.tz).hour < 19), value)


def _read(tool: str, text: str, now: datetime, zone: str) -> dict | str:
    """The arguments, or the question that is left."""
    tz = rs.zone(zone)
    if tool == EVENT and apple_dialog.match(text) is None:
        text = _MEETS.sub(lambda m: "add" + m[0][m.end("verb") - m.start():], text)        # the parser of voice knows this verb
    if tool == REMINDER:
        parsed = st.parse_when(text, now=now, tz=tz)
        subject = st.reminder_subject(parsed.remainder)
        if not parsed.ok:
            return parsed.question
        return _args(tool, flat(subject.text), _by_day(parsed.value).instant, None, zone, now) if subject.text else st.QUESTION_SUBJECT
    made = (apple_dialog.parse_event if tool == EVENT else apple_dialog.parse_reminder)(text, now=now, tz=tz)
    d = made.draft
    if made.need == "choice" and d.title:
        d = replace(d, value=_by_day(d.value))
    elif made.need is not None:
        return made.question
    if d.days is not None:
        return _args(tool, flat(d.title), *d.days, zone, now)
    if tool == APPLE_REMINDER:
        return _args(tool, flat(d.title), d.value.instant if d.value else None, None, zone, now)
    length = apple_dialog.length_from(d.value, d.until) if d.until else d.length or apple_dialog.DEFAULT_LENGTH
    if length is None or not timedelta(0) < length <= apple_dialog.MAX_LENGTH:
        return apple_dialog.QUESTION_LENGTH
    return _args(tool, flat(d.title), d.value.instant, d.value.instant + length, zone, now)


def _begins(tool: str, args: dict) -> datetime | None:
    value = args.get("fire_at") or args.get("due") or args.get("start")
    return datetime.fromisoformat(value) if value and "T" in value else None


# ── what the page gets ───────────────────────────────────────────────────────


def _field(value: str | None, tz) -> str | None:
    return None if value is None else datetime.fromisoformat(value).astimezone(tz).strftime("%Y-%m-%dT%H:%M") if "T" in value else value


def card(id_: str, tool: str, args: dict) -> ab.ActionCard:
    kind, title, approve = _KIND[tool]
    tz, name = rs.zone(args["time_zone"]), args.get("title") or args.get("text")
    begins, ends = args.get("start") or args.get("fire_at") or args.get("due"), args.get("end")
    if ends and "T" not in ends:                 # the last day, and not the one after it
        ends = (date.fromisoformat(ends) - timedelta(days=1)).isoformat()
    return ab.ActionCard(actionId=id_, actionType=kind, title=title, approve=approve, timeZone=args["time_zone"], fields=ab.ActionFields(title=name, start=_field(begins, tz), end=_field(ends, tz)),
                         preview=[ab.Row(name="What", value=name), ab.Row(name="When", value=_when(args)), ab.Row(name="Where", value={EVENT: "Apple Calendar", APPLE_REMINDER: "Apple Reminders"}.get(tool, "VoxScribe reminders"))])


def outcome(row: dict) -> ab.ResultCard:
    name = row["args"].get("title") or row["args"].get("text")
    return ab.ResultCard(actionId=str(row["id"]), state=row["state"], title=f"{name}, {_when(row['args'])}", line=row["line"] or _UNSURE)


# ── the way of one action ────────────────────────────────────────────────────


def _pool(app):
    return app.state.store.pool


async def _one(app, sql: str, params: tuple) -> dict | None:
    async with _pool(app).connection() as conn:
        conn.row_factory = dict_row
        row = await (await conn.execute(sql, params)).fetchone()
        await conn.commit()
    return row


async def prepare(app, text: str, *, run: str, thread: str, now: datetime) -> tuple[str, ab.ActionCard | None]:
    """(what is said, the card). Without a card it says what is missing, or why it cannot be done here."""
    tool, ctx = wanted(text), CallContext(session_id=f"ask:{thread}", turn_id=run)
    refused = await tools.preflight(app, tool, ctx)
    if refused is not None:
        return refused.line, None
    if tool != REMINDER and (problem := await apple.problem(app, "calendar" if tool == EVENT else "reminders")) is not None:
        await tools.record(app, tool, ctx, status=audit.REFUSED, reason=problem)
        return apple_dialog.STATE_LINES.get(problem, _REFUSED), None
    if st.is_recurring(text):
        return _AGAIN, None
    args = _read(tool, text, now, rs.device_zone(app.state.settings))
    if isinstance(args, str):
        return args, None
    if (begins := _begins(tool, args)) is not None and begins <= now:
        return _PASSED, None
    if not passes(app, f"{args.get('title') or args.get('text')}."):
        await tools.record(app, tool, ctx, status=audit.REFUSED, reason="gate_refused", args=args)
        return _REFUSED, None
    offered = await tools.propose(app, tool, args, ctx)
    if offered.status != audit.PROPOSED:
        return offered.line, None
    id_ = str(uuid.uuid4())
    await _one(app, "INSERT INTO ask_actions (id, run_id, tool, args) VALUES (%s, %s, %s, %s) RETURNING id", (id_, run, tool, Jsonb(args)))
    log.info("ask: an action waits for a yes id=%s tool=%s", id_, tool)
    return f"{_KIND[tool][1]} {args.get('title') or args.get('text')}, {_when(args)}. Nothing happens before you say yes.", card(id_, tool, args)


_LOCAL = re.compile(r"^\d{4}-\d\d-\d\d(?:T\d\d:\d\d)?$")


def _changed(tool: str, args: dict, new: dict, now: datetime) -> dict:
    """The arguments with what the person changed. Raises InvalidRequestError with a sentence for them."""
    zone = args["time_zone"]
    tz, title, begins, ends = rs.zone(zone), flat(str(new.get("title") or "")).strip()[: builtin.MAX_SUBJECT], new.get("start") or None, new.get("end") or None
    if not title:
        raise InvalidRequestError("It needs a name.")
    if any(x is not None and not _LOCAL.match(str(x)) for x in (begins, ends)):
        raise InvalidRequestError("I could not read that time.")
    try:
        read = [None if x is None else datetime.fromisoformat(x).replace(tzinfo=tz) if "T" in x else date.fromisoformat(x) for x in (begins, ends)]
    except ValueError:
        raise InvalidRequestError("I could not read that time.") from None
    start, end = read
    if start is None and tool != APPLE_REMINDER or tool == REMINDER and not isinstance(start, datetime):
        raise InvalidRequestError("It needs a day and a time.")
    if tool == EVENT:
        if isinstance(start, datetime) != isinstance(end, datetime) or end is None:
            raise InvalidRequestError("It needs a beginning and an end.")
        if not isinstance(end, datetime):
            end += timedelta(days=1)
        if end <= start:
            raise InvalidRequestError("It ends before it begins.")
    return _args(tool, title, start, end if tool == EVENT else None, zone, now)


async def _shown(app, row: dict) -> dict:
    """The outcome takes the place of the card in the conversation, so that it is there when the page is opened again."""
    block = outcome(row).model_dump(mode="json")
    run = await _one(app, "SELECT blocks FROM ask_runs WHERE id = %s", (row["run_id"],))
    if run is not None:
        blocks = [block if b.get("actionId") == block["actionId"] else b for b in run["blocks"]]
        await _one(app, "UPDATE ask_runs SET blocks = %s WHERE id = %s RETURNING id", (Jsonb(blocks), row["run_id"]))
    return block


async def _end(app, id_: str, state: str, line: str) -> dict:
    row = await _one(app, "UPDATE ask_actions SET state = %s, line = %s, decided_at = now() WHERE id = %s RETURNING *", (state, line, id_))
    log.info("ask: an action ended id=%s tool=%s state=%s", id_, row["tool"], state)
    return await _shown(app, row)


async def decide(app, id_: str, yes: bool, changes: dict | None = None) -> dict:
    """The block that takes the card's place. Pressed twice, it is done once and told twice."""
    row = await _one(app, "SELECT *, now() - created_at AS age, now() - coalesce(decided_at, created_at) AS since FROM ask_actions WHERE id = %s", (id_,))
    if row is None:
        raise NotFoundError("there is no such action")
    if row["state"] == "doing" and row["since"] > STUCK:
        return await _end(app, id_, "unsure", _UNSURE)
    if row["state"] != "waiting":
        return outcome(row | {"state": "unsure" if row["state"] == "doing" else row["state"]}).model_dump(mode="json")
    tool, args = row["tool"], row["args"]
    ctx = CallContext(session_id=f"ask:{row['run_id']}", turn_id=str(row["run_id"]))
    clock = getattr(app.state, "clock", None)
    now = clock() if clock else datetime.now(UTC)
    if yes and changes:
        args = _changed(tool, args, changes, now)
        if not passes(app, f"{args.get('title') or args.get('text')}."):
            raise InvalidRequestError(_REFUSED)
        try:
            tools.tool_registry(app).get(tool).validate_args(args)
        except ArgsError:
            raise InvalidRequestError("I could not use these values.") from None
    late = (begins := _begins(tool, args)) is not None and begins <= now
    if yes and late and row["age"] <= WAITS:
        raise InvalidRequestError(_PASSED)              # the card stays, so that another time can be given
    taken = await _one(app, "UPDATE ask_actions SET state = 'doing', args = %s, decided_at = now() WHERE id = %s AND state = 'waiting' RETURNING id", (Jsonb(args), id_))
    if taken is None:                                   # the other press was faster
        return await decide(app, id_, yes)
    if not yes:
        await tools.decline(app, tool, args, ctx, "no")
        return await _end(app, id_, "cancelled", _NOTHING_DONE)
    if row["age"] > WAITS:
        await tools.decline(app, tool, args, ctx, "expired")
        return await _end(app, id_, "expired", "This is more than a day old, so I did not do it. Ask me again.")
    approved = CallContext(session_id=ctx.session_id, turn_id=ctx.turn_id, confirm_turn_id=id_)
    try:
        done = await tools.call(app, tool, args, approved, _reminder(app, ctx, now) if tool == REMINDER else apple.executor(app, tool, key=apple.write_key("ask", id_)))
    except Exception as exc:  # noqa: BLE001 - whatever went wrong, the row says that it is not known
        log.warning("ask: an action broke off id=%s tool=%s error=%s", id_, tool, type(exc).__name__)
        return await _end(app, id_, "unsure", _UNSURE)
    if done.executed and tool == REMINDER and (scheduler := getattr(app.state, "due_scheduler", None)) is not None:
        scheduler.notify()
    state = "done" if done.executed else "unsure" if done.status == audit.TIMED_OUT else "failed"
    return await _end(app, id_, state, done.line if state == "done" else apple_dialog.STATE_LINES.get(done.error_code or "", done.line))


def _reminder(app, ctx: CallContext, now: datetime):
    async def create(checked: dict) -> ToolResult:
        row = await rs.ReminderStore.for_pool(_pool(app)).add(kind=rs.KIND_REMINDER, text=checked["text"], fire_at=datetime.fromisoformat(checked["fire_at"]), time_zone=checked["time_zone"], created_at=now,
                                                              session_id=ctx.session_id, turn_id=ctx.turn_id)
        return ToolResult(fields={"reminder_id": row.id}, ref=row.id)
    return create
