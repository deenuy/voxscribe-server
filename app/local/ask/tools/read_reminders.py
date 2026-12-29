"""VoxScribe's own reminders that are still to come."""
import re

from app.local.ask.lists import Told, counted, iso, listed, told, when
from app.local.ask.tools import read_apple_reminders
from app.local.ask.tools.base import Call, Found, Look, Tool, Unavailable, through_the_runtime
from app.local.tools import apple, builtin
from app.local.tools.runtime import ToolResult
from app.local.voice.reminder_store import ReminderStore


async def _read(look: Look) -> dict:
    async def read(_args: dict) -> ToolResult:
        found = await ReminderStore.for_pool(look.pool).list_scheduled("reminder")
        return ToolResult(fields={"count": len(found)}, items=tuple(found))
    items = (await through_the_runtime(look, builtin.REMINDER_LIST, {}, read)).items
    tz = look.now.tzinfo
    return listed("reminders", TOOL.source, "Reminders to come", [f"{when(i.fire_at, tz)}: {i.text or 'reminder'}" for i in items], ("reminder", "reminders"),
                  some="You have {count} set.", none="You have no reminders set.", days=[i.fire_at.astimezone(tz).date() for i in items], toolId=TOOL.source,
                  items=[{"id": i.id, "title": i.text or "reminder", "due": iso(i.fire_at, tz)} for i in items])


async def _with_apple(look: Look) -> dict:
    """The question does not say which reminders. Where Apple's may be read too, both are named."""
    here = await _read(look)
    if re.search(r"\bapple\b|\bvox", look.question, re.I) or await apple.problem(look.app, "reminders") is not None:
        return here
    try:
        there = await read_apple_reminders.read(look)
    except Unavailable:
        return here
    counts = [p["counts"][-1] if p["counts"] else 1 for p in (here, there)]
    ours, theirs = ("no reminders" if not n else counted(n, "reminder", "reminders") for n in counts)
    head = "You have no reminders set, here or in Apple Reminders." if not any(counts) else f"You have {ours} set here, and {theirs.partition(' ')[0] if counts[1] else 'none'} in Apple Reminders."
    rows = [x.removeprefix("- ") for p in (here, there) for x in p["full"].splitlines() if x.startswith("- ")]
    both = told("reminders", TOOL.source, "Reminders to come", [Told(head, tuple(rows))], toolId=TOOL.source)
    records = [i | {"note": i.get("note") or ("Apple Reminders" if p is there else "")} for p in (here, there) for i in p["items"]]
    return both | {"items": records, "more": there["more"], "text": f"{here['text']}\n\n{there['text']}", "counts": sorted({*here["counts"], *there["counts"], sum(counts)})}


async def run(_c: Call, look: Look) -> Found:
    place = await _with_apple(look)
    return [place], place["text"].splitlines()[0]


async def again(look: Look, _ref: dict) -> str:
    return (await _with_apple(look))["full"]


TOOL = Tool("read_reminders", "read the reminders the person set with VoxScribe", run, "reminders", "Looking at your reminders", (builtin.REMINDER_LIST,))
