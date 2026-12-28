"""The ledger's queue and writer, and the question whether a limit is passed (docs/usage.md).

A call puts its row on a bounded queue and goes on; a background task writes it (the writer that the traces have too).
Only a call to a model outside the owner's own machine waits for anything: it asks whether a limit that the person set
to "stop" is passed, which is one short look into the database before a call that takes a hundred times longer.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import threading
from typing import Any

from app.local import events, tenancy
from app.local.context import device_zone
from app.local.observability.tracer import OFF, Writer, in_scope
from app.local.usage import limits, store
from app.local.usage.answers import WAITING, WRITING, Answer, Answers
from app.local.usage.meter import Row
from app.local.usage.rates import Card, Price

log = logging.getLogger("app.local.usage")

ANSWER_S = 3.0                  # how long a call waits to hear whether it may go


class NoLedger:
    """Senior care and classroom keep no ledger, as they keep no traces."""

    state, dropped, card, answers = OFF, 0, Card(), Answers()


_NONE = NoLedger()


def ledger(app) -> NoLedger | Ledger:
    return getattr(getattr(app, "state", None), "usage", None) or _NONE


class Ledger(Writer):
    keeps = "usage"

    def __init__(self, app, card: Card, **options: Any) -> None:
        super().__init__(app, **options)
        self.card = card
        self.answers = Answers()            # in memory only
        # The last answer for each person and feature. It stands in when the database cannot be asked: what was
        # stopped stays stopped, and somebody without a limit is not held up.
        self._allowed: dict[tuple[str | None, str], bool] = {}

    # ── what the meter calls ─────────────────────────────────────────────────

    def price(self, **call: Any) -> Price:
        return self.card.price(**call)

    def add(self, row: Row) -> None:
        self.put(row)

    def follow(self, tenant: str | None, answer: Answer) -> None:
        """This answer is the person's newest from now on. Whoever shows it hears when it begins, when its first word
        came and when it is over."""
        def tell(answer: Answer) -> None:
            if answer.state not in (WAITING, WRITING):
                self.answers.end(tenant, answer)
            try:
                with in_scope(tenant):
                    events.publish("runtime.activity", {"of": "reply", "id": answer.id, "state": answer.state})
            except Exception as exc:  # noqa: BLE001 - a reply does not fail because a screen could not be told
                log.warning("usage: nobody was told about a reply error=%s", type(exc).__name__)

        answer.changed = tell
        self.answers.begin(tenant, answer)
        tell(answer)

    @contextlib.asynccontextmanager
    async def erasing(self, tenant: str | None):
        async with super().erasing(tenant):
            self.answers.forget(tenant)
            yield

    async def allows(self, tenant: str | None, feature: str) -> bool:
        key = (tenant, feature)
        try:
            async with asyncio.timeout(ANSWER_S):
                await self.flush()              # the call before this one counts too
                with in_scope(tenant):
                    async with self._app.state.store.pool.connection() as conn:
                        stands = await limits.standing(conn, device_zone(self._app.state.settings))
            self._allowed[key] = not any(s.stops(feature) for s in stands)
        except Exception as exc:  # noqa: BLE001 - the last answer stands
            log.warning("usage: the limits could not be read error=%s", type(exc).__name__)
        return self._allowed.get(key, True)

    def allows_from_a_thread(self, tenant: str | None, feature: str) -> bool:
        """For a call made on a worker thread. On the event loop itself nothing may wait: the last answer is used."""
        if self._loop is not None and threading.get_ident() != self._thread:
            try:
                return asyncio.run_coroutine_threadsafe(self.allows(tenant, feature), self._loop).result(ANSWER_S + 1)
            except Exception as exc:  # noqa: BLE001
                log.warning("usage: the limits could not be asked for error=%s", type(exc).__name__)
        return self._allowed.get((tenant, feature), True)

    # ── the writer ───────────────────────────────────────────────────────────

    async def write(self, batch: list[Row]) -> None:
        await store.add(self._app.state.store.pool, batch)

    def forget_answers(self) -> None:
        """The limits changed: what was answered before says nothing any more."""
        tenant = tenancy.current_tenant()
        self._allowed = {k: v for k, v in self._allowed.items() if k[0] != tenant}
