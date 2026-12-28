"""Records to the viewer, when the owner has it running (VOX-OBS-003, VOX-OBS-008).

The engine never starts, stops or waits for the viewer. Every half minute it looks: with a key stored and
the viewer answering, it does what is owed, in this order:

  1. an erase that found the viewer stopped. Before anything else is sent
  2. records of a request whose outcome nobody knows: the viewer is asked which it has, and the rest
     wait again. Only when it has had time to take in what it was given
  3. once a day, traces past the age limit are removed there too
  4. what waits, oldest first, a batch at a time

A record is marked before it is sent and once more when the viewer has said yes. So whatever breaks in
between, no record is sent a second time before the viewer was asked for it. Nothing is sent while a
reply is being made for a person.

The key is the connector secret `langfuse` (app/local/connector_secrets.py), read for each use. Logs carry
counts and codes.
"""
from __future__ import annotations

import asyncio
import contextlib
import contextvars
import logging
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from app.local import connector_secrets as secrets
from app.local.connector_secrets_keychain import KeychainUnavailable
from app.local.observability import langfuse, store
from app.local.observability.langfuse import Langfuse, ViewerError, owner_of
from app.local.observability.spans import EVALUATION
from app.local.observability.tracer import in_scope
from app.local.voice.replying import reply_in_progress

log = logging.getLogger("app.local.observability")

CONNECTOR = "langfuse"
RUNNING, STOPPED, NOT_CONFIGURED = "running", "stopped", "not_configured"
KEY_LOST, KEY_REFUSED, KEYCHAIN = "key_lost", "credential_refused", "keychain_unavailable"

EVERY_S = 30.0
LOOK_AGAIN_S = 15.0             # a look at the viewer is good for this long
SETTLE_S = 60.0                 # how long it may take in what it was given before it is asked for it
ERASE_S = 10.0                  # how long an erase waits for the viewer
BATCH = 100
QUIET_POLL_S = 0.05
NONE, REMOVED, OWED = "none", "removed", "owed"         # what an erase came to at the viewer


@dataclass
class _Seen:
    """What is known of the viewer for one tenant's key."""

    reason: str | None = None
    accepted: datetime | None = None            # when the key that it accepted was stored
    aged: float | None = None                   # when old traces were last removed there
    sent: float | None = None                   # when something was last given to it


class Sender:
    """app.state.trace_viewer. `viewer` is replaced in tests, or by an adapter for another one."""

    def __init__(self, app, viewer: Langfuse | None = None) -> None:
        settings = app.state.settings
        self._app, self._viewer = app, viewer or Langfuse(settings.trace_viewer_url)
        self._days = settings.trace_retention_days
        self._owed = Path(app.state.data_dir) / "viewer-erase-owed"
        self._seen: dict[str | None, _Seen] = {}
        self._up_since: float | None = None
        self._looked: float | None = None
        self.checked_at: datetime | None = None
        self._busy = asyncio.Lock()
        self._give_way = False
        self._task: asyncio.Task | None = None

    # ── how it stands ────────────────────────────────────────────────────────

    async def _answers(self) -> bool:
        now = time.monotonic()
        if self._looked is None or now - self._looked >= LOOK_AGAIN_S:
            up = await self._viewer.answers()
            self._looked, self.checked_at = time.monotonic(), datetime.now(UTC)
            self._up_since = (self._up_since or self._looked) if up else None
        return self._up_since is not None

    async def _key_saved_at(self) -> datetime | None:
        async with self._app.state.store.pool.connection() as conn:
            row = (await secrets.stored(conn)).get(CONNECTOR)
        return row.saved_at if row else None

    async def state(self) -> str:
        """For the tenant in scope."""
        if await self._key_saved_at() is None:
            return NOT_CONFIGURED
        return RUNNING if await self._answers() else STOPPED

    def reason(self, tenant: str | None) -> str | None:
        """Why nothing is sent although the viewer runs: a code, or None."""
        return self._seen.get(tenant, _Seen()).reason

    def erase_owed(self, tenant: str | None) -> bool:
        return (self._owed / owner_of(tenant)).exists()

    # ── at work ──────────────────────────────────────────────────────────────

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._keep_on(), name="trace-sender", context=contextvars.Context())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)

    async def _keep_on(self) -> None:
        while True:
            await self.look()
            await asyncio.sleep(EVERY_S)

    async def look(self) -> None:
        """One pass over the tenants. Never raises."""
        pool = self._app.state.store.pool
        try:
            # Reading never makes a schema: with isolation on, only those this process has opened.
            tenants = ([t for t in await pool.provisioner.known_tenants() if t in pool.provisioner._ready]
                       if pool.enforced else [None])
            for tenant in tenants:
                async with self._busy:
                    with in_scope(tenant):
                        await self._serve(tenant)
        except Exception as exc:  # noqa: BLE001 - tried again at the next pass
            log.warning("traces: the viewer was not served error=%s",
                        exc.code if isinstance(exc, ViewerError) else type(exc).__name__)

    async def _credential(self, tenant: str | None) -> secrets.Credential | None:
        """The key, once the viewer has accepted it. None, with the reason kept, when it is of no use."""
        seen, saved_at = self._seen.setdefault(tenant, _Seen()), await self._key_saved_at()
        seen.reason = None
        try:
            credential = await secrets.read_secret(self._app, CONNECTOR)
        except secrets.SecretUnreadable:
            seen.reason = KEY_LOST
            return None
        except KeychainUnavailable:
            seen.reason = KEYCHAIN
            return None
        if credential is not None and seen.accepted != saved_at:
            if not await self._viewer.accepts(credential):
                seen.reason = KEY_REFUSED
                return None
            seen.accepted = saved_at
        return credential

    async def _serve(self, tenant: str | None) -> None:
        if await self._key_saved_at() is None or not await self._answers():
            return
        pool, seen = self._app.state.store.pool, self._seen.setdefault(tenant, _Seen())
        waiting = (await store.counts(pool)).waiting
        old = seen.aged is None or time.monotonic() - seen.aged > 24 * 3600
        if not (waiting or old or self.erase_owed(tenant) or seen.reason):
            return                                          # the keychain is not asked for nothing
        credential = await self._credential(tenant)
        if credential is None:
            return
        await self._quiet()
        if self.erase_owed(tenant):
            await self._remove_all(credential, tenant)
            (self._owed / owner_of(tenant)).unlink(missing_ok=True)
        if not await self._settle_unknown(pool, credential):
            return
        if old:
            limit = datetime.now(UTC) - timedelta(days=self._days)
            for owner in (owner_of(tenant), EVALUATION):
                await self._viewer.remove(credential, owner, before=limit)
            seen.aged = time.monotonic()
        await self._send(pool, credential, seen)

    async def _quiet(self) -> None:
        while reply_in_progress(self._app):
            await asyncio.sleep(QUIET_POLL_S)

    async def _settle_unknown(self, pool, credential) -> bool:
        """False when the viewer has just come up and cannot be asked yet, so nothing may be sent again."""
        while unknown := await store.claimed(pool, older_than_s=SETTLE_S, limit=BATCH):
            if self._up_since is None or time.monotonic() - self._up_since < SETTLE_S:
                return False
            await self._quiet()
            there = await self._viewer.holds(credential, unknown)
            await store.sent(pool, there)
            await store.release(pool, {(s.trace_id, s.span_id) for s in unknown} - there)
        return True

    async def _send(self, pool, credential, seen: _Seen) -> None:
        total = 0
        while not self._give_way:
            await self._quiet()
            batch = await store.claim(pool, BATCH)
            if not batch:
                break
            keys = [(s.trace_id, s.span_id) for s in batch]
            seen.sent = time.monotonic()
            outcome = await self._viewer.send(credential, batch)
            if outcome == langfuse.SENT:
                await store.sent(pool, keys)
                total += len(batch)
                continue
            if outcome in (langfuse.REFUSED, langfuse.NOT_TAKEN):
                await store.release(pool, keys)
                if outcome == langfuse.REFUSED:
                    seen.reason, seen.accepted = KEY_REFUSED, None
            self._looked = None                             # look again before the next pass
            log.warning("traces: a batch was not taken outcome=%s", outcome)
            break
        if total:
            log.info("traces: %d records sent to the viewer", total)

    # ── erase ────────────────────────────────────────────────────────────────

    async def _remove_all(self, credential, tenant: str | None) -> int:
        return sum([await self._viewer.remove(credential, owner) for owner in (owner_of(tenant), EVALUATION)])

    @contextlib.asynccontextmanager
    async def erasing(self, tenant: str | None):
        """Hold sending while the tenant's data goes, in their scope. Yields what it came to at the viewer:
        `none` there, `removed`, or `owed`. An owed erase is a file named after the tenant's key and nothing
        more; the key to the viewer goes with the tenant's data, so it is carried out when they store one again."""
        self._give_way = True
        try:
            async with self._busy:
                yield await self._erase(tenant)
                self._seen.pop(tenant, None)
        finally:
            self._give_way = False

    async def _erase(self, tenant: str | None) -> str:
        pool, owed = self._app.state.store.pool, self._owed / owner_of(tenant)
        try:
            if not owed.exists() and not await store.any_left_here(pool):
                return NONE
            self._owed.mkdir(parents=True, exist_ok=True)
            owed.touch()                                    # first: a crash from here on forgets nothing
            async with asyncio.timeout(ERASE_S):
                credential = await self._credential(tenant) if await self._key_saved_at() and await self._answers() else None
                if credential is None:
                    return OWED
                count = await self._remove_all(credential, tenant)
            last = self._seen[tenant].sent
            if last is not None and time.monotonic() - last < SETTLE_S:
                return OWED                                 # it may still be taking in what it was just given
            owed.unlink()
            log.info("erase: %d traces removed at the viewer", count)
            return REMOVED
        except Exception as exc:  # noqa: BLE001 - the engine's own rows go all the same
            log.warning("erase: the viewer's part is owed error=%s", type(exc).__name__)
            return OWED


def sender(app) -> Sender | None:
    return getattr(getattr(app, "state", None), "trace_viewer", None)
