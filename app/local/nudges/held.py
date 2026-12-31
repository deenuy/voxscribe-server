"""What was noticed, matters little, and waits for the next brief (VOX-AGT-025 item 5, VOX-AGT-016 item 15).

    held(app)           [{"id", "kind", "message", "ref", "aboutAt"}], the most important first. Reading changes nothing
    briefed(app, ids)   the brief that was told had these: they do not come again

`message` is for a screen and names the entry or the promise; the caller puts it to the gate, as it does with every line of a brief. `ref` is the
commitment, else null. A promise stands in the brief already, so its line can be left out there by its `ref`.

chief_of_staff may not import this module: nudges read the promises there, and two folders that import each other cannot be told apart
(tests/test_code_shape.py). At the start of the engine it is put in reach as `app.state.held_nudges`, with `.held()` and `.briefed(ids)`.
"""
from __future__ import annotations

from collections.abc import Sequence

from app.local.nudges import store as s
from app.local.nudges.schedule import on
from app.local.occasions.look import LookAhead


async def held(app) -> list[dict]:
    if not on(app):
        return []
    now = LookAhead.of(app).now()
    return [{"id": n.id, "kind": n.kind, "message": n.payload["message"], "ref": n.payload.get("commitment"), "aboutAt": n.payload.get("aboutAt")}
            for n in await s.Nudges.for_app(app).in_state(s.BRIEFING) if n.expires_at > now and n.payload.get("message")]


async def briefed(app, ids: Sequence[str]) -> None:
    store = s.Nudges.for_app(app)
    for n in await store.in_state(s.BRIEFING):
        if n.id in ids:
            await store.move(n, s.BRIEFED)


class HeldNudges:
    """The same for one engine."""

    def __init__(self, app) -> None:
        self._app = app

    async def held(self) -> list[dict]:
        return await held(self._app)

    async def briefed(self, ids: Sequence[str]) -> None:
        await briefed(self._app, ids)
