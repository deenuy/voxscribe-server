"""The to-do app Things on the person's own Mac, over the line in devices/link.py (docs/tools/things.md)."""
from __future__ import annotations

from functools import partial

from app.local.devices import link
from app.local.tool_pages.contracts import (
    Connection,
    Example,
    Health,
    Now,
    Part,
    PartState,
    Profile,
    Row,
    Step,
    Verified,
    used,
)
from app.local.tools import builtin as b
from app.local.tools import runtime, things
from app.local.tools.runtime import CallContext, ToolOutcome
from app.local.voice.things_dialog import card_of

_NOBODY = CallContext(session_id=None, turn_id=None)
_STATE: dict[str, PartState] = {"ready": "allowed", "not_installed": "not_installed", "too_old": "outdated", "off": "off", "not_trusted": "untrusted"}
_NEXT = {
    link.AWAY: Step("Open VoxScribe", "Open VoxScribe on your Mac",
                    "Things is on your own Mac, so Vox can read it only while the VoxScribe app is open there. In a browser it is not enough."),
    "not_installed": Step("Install Things", "Install Things on your Mac", "Vox works with Things 3.26 or later. It is sold in the Mac App Store."),
    "too_old": Step("Update Things", "Update Things on your Mac", "Vox needs Things 3.26 or later, the first one that lets other apps in."),
    "off": Step("Allow in Things", "Let other apps use Things",
                "On your Mac, open Things, then Settings, then Advanced, and turn on \"Allow AI apps on this Mac to use Things\"."),
}


async def _health(app, row: Row) -> Health:
    if row["state"] == "not_available":
        return Health([Part("Things", "not_available")])
    state, name = link.links_of(app).state(things.SERVICE)
    near = state != link.AWAY
    return Health([Part(name or "Your Mac", "running" if near else "not_answering"), Part("Things", _STATE.get(state, "unknown"))], _NEXT.get(state))


async def _read(app, args: dict) -> ToolOutcome:
    return await runtime.call(app, b.THINGS_LIST, args, _NOBODY, things.executor(app, b.THINGS_LIST))


async def _now(app) -> list[Now]:
    found = []
    for label, args, empty in (("Today", {"list": "today"}, "Nothing is planned for today in Things."),
                               ("Coming up", {"list": "upcoming"}, "Nothing is coming up in Things.")):
        out = await _read(app, args)
        found.append(Now(label, card_of(app, out) if out.executed else None, empty, out.error_code))
    return found


def _count(what: str, out: ToolOutcome) -> str:
    return f"{out.result['result_count']} {what}"


async def _verify(app) -> list[Verified]:
    return [await used("Things", _read(app, {"list": "today"}), partial(_count, "for today"))]


PROFILES = (
    Profile("things", {b.THINGS_LIST: "Read a list", b.THINGS_FIND: "Find a to-do", b.THINGS_ADD: "Add a to-do"},
            "Vox can't change, complete or delete a to-do. Your lists go from your Mac to your own engine and to nobody else; notes stay on your Mac.",
            (Example("What's in Things today?", icon="list"), Example("What are my subscriptions?", icon="list"), Example("How much do my subscriptions cost?", icon="sum"),
             Example("Add buy milk to Things for tomorrow", "ask")),
            connection=lambda _app: Connection("mcp", "stdio", "Things, by Cultured Code", None, "Things on your own Mac", "somebody_else"),
            health=_health, now=_now, verify=_verify, asks="How many to-dos you have for today",
            placeholder="Ask about your to-dos..."),
)
