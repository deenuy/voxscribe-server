"""VoxScribe's own reminders that are still to come."""
from app.local.ask.lists import listed, when
from app.local.ask.tools.base import Call, Found, Look, Tool, through_the_runtime
from app.local.tools import builtin
from app.local.tools.runtime import ToolResult
from app.local.voice.reminder_store import ReminderStore


async def _read(look: Look) -> dict:
    async def read(_args: dict) -> ToolResult:
        found = await ReminderStore.for_pool(look.pool).list_scheduled("reminder")
        return ToolResult(fields={"count": len(found)}, items=tuple(found))
    items = (await through_the_runtime(look, builtin.REMINDER_LIST, {}, read)).items
    tz = look.now.tzinfo
    return listed("reminders", TOOL.source, "Reminders to come", [f"{when(i.fire_at, tz)}: {i.text or 'reminder'}" for i in items], ("reminder", "reminders"),
                  where="to come", days=[i.fire_at.astimezone(tz).date() for i in items], toolId=TOOL.source)


async def run(_c: Call, look: Look) -> Found:
    place = await _read(look)
    return [place], place["text"].splitlines()[0]


async def again(look: Look, _ref: dict) -> str:
    return (await _read(look))["text"]


TOOL = Tool("read_reminders", "read the reminders the person set with VoxScribe", run, "reminders", "Looking at your reminders", (builtin.REMINDER_LIST,))
