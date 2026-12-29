"""The to-do app Things on the person's own Mac: one of its lists when the words name it, else to-dos with these words."""
import re
from datetime import timedelta

from app.local.ask.lists import iso, listed, when
from app.local.ask.offline import terms
from app.local.ask.tools.base import Call, Found, Look, Tool, through_the_runtime
from app.local.tools import builtin, things

_NAMED = {"today": "for today", "tomorrow": "for tomorrow", "upcoming": "coming up", "anytime": "for any time", "someday": "for someday", "inbox": "in the inbox", "deadlines": "with a deadline",
          "repeating": "that repeat"}
_LISTS = re.compile(r"\b(" + "|".join(things.LISTS) + r")\b", re.I)


async def _read(look: Look, args: dict) -> dict:
    name = builtin.THINGS_LIST if "list" in args else builtin.THINGS_FIND
    outcome = await through_the_runtime(look, name, args, things.executor(look.app, name))
    tz, lines = look.now.tzinfo, []
    said = {"today": look.now.date(), "tomorrow": look.now.date() + timedelta(days=1)}.get(args.get("list", ""))     # the question said it
    for t in outcome.items:
        about = [f"for {when(t.when, tz)}" if t.when and t.when != said else "", f"due {when(t.deadline, tz)}" if t.deadline else "", f"in {t.project}" if t.project else "", ", ".join(t.tags)]
        lines.append("; ".join([t.title or "a to-do without a title", *filter(None, about)]))
    title = f"Things, {args['list']}" if "list" in args else f"Things, to-dos with {args['query']}"
    return listed("todos", TOOL.source, title, lines, ("to-do", "to-dos"),
                  some=f"You have {{count}} in Things {_NAMED[args['list']]}." if "list" in args else f"You have {{count}} in Things with {args['query']}.",
                  none=f"You have no to-dos in Things {_NAMED[args['list']]}." if "list" in args else f"You have no to-do in Things with {args['query']}.", more=outcome.result["more"], toolId=TOOL.source, args=args,
                  items=[{"id": None, "title": t.title or "a to-do without a title", "due": iso(t.deadline or t.when, tz), "note": t.project, "unnamed": not t.title} for t in outcome.items])


async def run(c: Call, look: Look) -> Found:
    named = _LISTS.search(c.query) or _LISTS.search(look.question)
    if named:
        place = await _read(look, {"list": named[1].lower()})
    else:
        # Things looks for the words as they stand, so the longest one is asked for before everything that is open.
        word = max(terms(c.query or look.question), key=len, default="")
        place = await _read(look, {"query": word}) if word else None
        if place is None or place["counts"] == [0]:
            place = await _read(look, {"list": "anytime"})
    return [place], place["text"].splitlines()[0]


async def again(look: Look, ref: dict) -> str:
    return (await _read(look, ref["args"]))["full"]


TOOL = Tool("read_things", "read the person's open to-dos in the app Things. Put today, tomorrow, upcoming, anytime, someday, inbox or deadlines in query for a list, or a word of a to-do", run,
            "things", "Looking in Things", (builtin.THINGS_LIST, builtin.THINGS_FIND))
