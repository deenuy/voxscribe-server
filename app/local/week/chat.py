"""The week in chat (VOX-ANS-008): the same rule, the same read and the same facts as voice.

The Ask answer gets the spoken lines as its text, and one markdown block made by code: the whole week
grouped by day, with clashes marked and free times listed. Nothing here is written by a model.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime

from app.local import answer_blocks
from app.local.tools import builtin
from app.local.tools import runtime as tool_runtime
from app.local.tools.runtime import CallContext
from app.local.week import route
from app.local.week import travel as routing


@dataclass(frozen=True)
class Said:
    lines: list[str]
    blocks: list[dict]


def _hhmm(iso: str) -> str:
    at = datetime.fromisoformat(iso)
    return f"{at:%-I}{f':{at:%M}' if at.minute else ''} {at:%p}"


def _span(start: str, end: str) -> str:
    """"7 to 9 PM", "11 AM to 1 PM"."""
    a, b = _hhmm(start), _hhmm(end)
    return f"{a.rsplit(' ', 1)[0]} to {b}" if a[-2:] == b[-2:] else f"{a} to {b}"


def _heading(day: date) -> str:
    return f"### {day.strftime('%A')} {day.day} {day.strftime('%B')}"


def grouped(overview: dict) -> str:
    """The week by day, in markdown: entries and free times in order, clashes and trips marked."""
    clashed = {event_id for c in overview["conflicts"] for event_id in c["event_ids"]}
    out: list[str] = []
    quiet: list[str] = []
    if overview["status"] == "partial":
        out.append("*Part of the calendar could not be read, so this may be incomplete.*")
    if overview["status"] == "unavailable":
        return "I can't reach your calendar right now."
    for day in overview["days"]:
        timed = [e for e in day["events"] if not e["all_day"]]
        if not timed:                           # one line for a day that asks for nothing
            whole = ", ".join(e["title"] for e in day["events"])
            quiet.append(f"{date.fromisoformat(day['date']):%A}{f' ({whole})' if whole else ''}")
            continue
        out.append(_heading(date.fromisoformat(day["date"])))
        rows: list[tuple[str, str]] = []
        for event in day["events"]:
            when = "All day" if event["all_day"] else _span(event["start"], event["end"])
            note = " (clash)" if event["event_id"] in clashed else ""
            if event.get("tentative"):
                note += " (tentative)"
            if event.get("travel"):
                trip = event["travel"]
                note += f" ({trip['duration_min']} min from home, leave by {_hhmm(trip['leave_by'])})"
            rows.append((event["start"] if not event["all_day"] else "", f"- {when}: {event['title']}{note}"))
        for block in day["free_blocks"]:
            rows.append((block["start"], f"- Free {_span(block['start'], block['end'])}"))
        out.extend(line for _, line in sorted(rows, key=lambda r: r[0]))
    if quiet:
        out.append(f"### Nothing at a set time\n{', '.join(quiet)}")
    if overview["due"]:
        out.append("### Due")
        out.extend(f"- {_due_when(item['due'])}: {item['title']}" for item in overview["due"])
    if "reminders" in overview["sources_missing"]:
        out.append("*Reminders could not be read.*")
    return "\n".join(out)


def _due_when(iso: str) -> str:
    """A due time as "Tue 09:00", or the day alone for a reminder with no time."""
    if len(iso) == 10:
        return date.fromisoformat(iso).strftime("%a %d %b")
    return datetime.fromisoformat(iso).strftime("%a %H:%M")


async def answer(app, text: str, key: str | None = None) -> Said | None:
    """What the words ask about the week, or None when they are not that question. `key` is the conversation
    ("ask:<thread>"): the follow-ups go on only within it."""
    token = route.ASK.set(key)
    try:
        return await _answer(app, text)
    finally:
        route.ASK.reset(token)


def forget(app, key: str) -> None:
    """An earlier rule answered this turn: the week is no longer what this conversation goes on from."""
    route.forget(app, key)


async def _answer(app, text: str) -> Said | None:
    args = route.match(app, text)
    if args is None:
        return None
    outcome = await tool_runtime.call(app, builtin.APPLE_EVENTS, args, CallContext(session_id=None, turn_id=None),
                                      lambda valid: route.execute(app, valid))
    lines = route.say(app, text, outcome)
    blocks: list[dict] = []
    if outcome.executed and outcome.items and isinstance(outcome.items[0], route.Read):
        read = outcome.items[0]
        await routing.wait(read.tasks)          # the chat may wait a little for the trips; voice does not
        said = answer_blocks.Summary(text=" ".join(lines)[:600])
        blocks = answer_blocks.dumped([said] if route.only_words(app, text) else [said, answer_blocks.Markdown(text=grouped(route.overview_of(app, read)))])
    return Said(lines=lines, blocks=blocks)


__all__ = ["Said", "answer", "grouped"]
