"""What is open in Apple Reminders on the engine's own Mac."""
from app.local.ask.lists import iso, listed, when
from app.local.ask.tools.base import Call, Found, Look, Tool, through_the_runtime
from app.local.tools import apple, builtin


async def read(look: Look) -> dict:
    outcome = await through_the_runtime(look, builtin.APPLE_REMINDERS, {}, apple.executor(look.app, builtin.APPLE_REMINDERS))
    lines = [f"{r.title or 'a reminder without a title'} ({r.list}){f', due {when(r.due, look.now.tzinfo)}' if r.due else ''}" for r in outcome.items]
    return listed("apple_reminders", TOOL.source, "Open in Apple Reminders", lines, ("reminder", "reminders"),
                  some="You have {count} open in Apple Reminders.", none="You have nothing open in Apple Reminders.", more=outcome.result["more"], toolId=TOOL.source,
                  items=[{"id": r.id, "title": r.title or "a reminder without a title", "due": iso(r.due, look.now.tzinfo), "note": r.list} for r in outcome.items])


async def run(_c: Call, look: Look) -> Found:
    place = await read(look)
    return [place], place["text"].splitlines()[0]


async def again(look: Look, _ref: dict) -> str:
    return (await read(look))["full"]


TOOL = Tool("read_apple_reminders", "read the open entries of the person's Apple Reminders", run, "apple-calendar-and-reminders", "Looking in Apple Reminders",
            (builtin.APPLE_REMINDERS,), part="Apple Reminders")
