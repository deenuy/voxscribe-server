"""Questions a rule recognises and one fast tool answers in the turn, with no model call
(VOX-TLS-001 item 8): the brief, commitments, the calculator, "remember that ...",
"forget that ...", what is on this Mac's calendars and in Apple Reminders, and the
to-dos in Things.

To add one, add a line to LOCAL_TOOLS. The first match wins, and the router asks them after
reminders, timers and the clock; one marked `first` is asked before them. The tool runtime checks
the arguments, bounds the call and writes its audit row. What is said is the record's own line, or
what `say` makes of the result, and the gate decides each sentence like any other.
"""
from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any

from app.local import cards
from app.local.chief_of_staff import voice as chief_of_staff
from app.local.memory_store import uses
from app.local.memory_store import voice as memory
from app.local.tools import apple, builtin, calc, things
from app.local.tools import runtime as tool_runtime
from app.local.tools.network import product_mode
from app.local.tools.registry import canonical_mode, tool_registry
from app.local.tools.runtime import CallContext, ToolOutcome, ToolResult
from app.local.voice import apple_dialog, things_dialog
from app.local.week import route as week


@dataclass(frozen=True)
class LocalTool:
    """route    what the turn's route is called, for the client and the log
    tool     the tool's record (app/local/tools/builtin.py): lane `fast`, and it does not ask first
    match    (app, the words) -> the tool's arguments, or None when they are not its question. It
             reads the app's clock and zone at most
    execute  (app, validated arguments) -> the result the record describes
    say      (app, the words, the outcome) -> the sentences; None: the outcome's own line"""

    route: str
    tool: str
    match: Callable[[Any, str], dict | None]
    execute: Callable[[Any, dict], Awaitable[Mapping[str, Any] | ToolResult]]
    say: Callable[[Any, str, ToolOutcome], list[str]] | None = None
    # Asked before the reminder dialog, for words that dialog would take: "remind me to follow up with
    # Sam" has no time to be reminded at, and is a commitment (VOX-AGT-015 item 4).
    first: bool = False


def _sum(_app, text: str) -> dict | None:
    expression = calc.match(text)
    return {"expression": expression} if expression is not None else None


def _worked_out(_app, text: str, outcome: ToolOutcome) -> list[str]:
    if outcome.executed:
        cards.show(calc.card(calc.match(text) or "", outcome.result))
    return [outcome.line]


LOCAL_TOOLS: tuple[LocalTool, ...] = (
    *(LocalTool(*route, say=chief_of_staff.sentences, first=True) for route in chief_of_staff.ROUTES),
    LocalTool(apple_dialog.ROUTE, builtin.APPLE_EVENTS, apple_dialog.reminded,
              lambda app, args: apple.executor(app, builtin.APPLE_EVENTS)(args), apple_dialog.answer, first=True),
    LocalTool("calculator", builtin.CALC, _sum, lambda _app, args: calc.execute(args), _worked_out),
    LocalTool("remember", builtin.MEMORY_REMEMBER, lambda _app, text: memory.match_remember(text),
              memory.remember),
    LocalTool("forget", builtin.MEMORY_FORGET, lambda _app, text: memory.match_forget(text), memory.forget),
    LocalTool(week.ROUTE, builtin.APPLE_EVENTS, week.match, week.execute, week.say),      # how the week looks (VOX-ANS-008)
    LocalTool(apple_dialog.ROUTE, builtin.APPLE_EVENTS, apple_dialog.events_asked,
              lambda app, args: apple.executor(app, builtin.APPLE_EVENTS)(args), apple_dialog.answer),
    LocalTool(apple_dialog.ROUTE, builtin.APPLE_REMINDERS, apple_dialog.reminders_asked,
              lambda app, args: apple.executor(app, builtin.APPLE_REMINDERS)(args), apple_dialog.answer),
    LocalTool(things_dialog.ROUTE, builtin.THINGS_LIST, things_dialog.list_asked,
              lambda app, args: things.executor(app, builtin.THINGS_LIST)(args), things_dialog.answer),
    LocalTool(things_dialog.ROUTE, builtin.THINGS_FIND, things_dialog.find_asked,
              lambda app, args: things.executor(app, builtin.THINGS_FIND)(args), things_dialog.answer),
)


def find(app, text: str, only: Callable[[str], bool] | None = None) -> tuple[LocalTool, dict] | None:
    """The first local tool whose question this is, with its arguments. A tool the product mode
    does not have is no route there, and the turn goes on as if it did not exist. `only` says of a
    record whether it may be thought of at all."""
    mode = canonical_mode(product_mode(app))
    for local in LOCAL_TOOLS:
        spec = tool_registry(app).get(local.tool)
        if spec is None or mode not in spec.modes or only is not None and not only(local.tool):
            continue
        args = local.match(app, text)
        if args is not None:
            return local, args
    return None


def goes_first(app, text: str) -> bool:
    """Do these words belong to a tool that is asked before the dialogs."""
    found = find(app, text)
    return found is not None and found[0].first


async def answer(app, local: LocalTool, args: dict, ctx: CallContext, text: str) -> list[str]:
    outcome = await tool_runtime.call(app, local.tool, args, ctx,
                                      lambda valid: local.execute(app, valid))
    if local.tool == builtin.MEMORY_REMEMBER and outcome.receipt is not None:
        uses.kept(ctx.turn_id, outcome.receipt.result_ref)
    return local.say(app, text, outcome) if local.say is not None else [outcome.line]
