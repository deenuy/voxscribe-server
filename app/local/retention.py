"""Retention sweep: delete old wake candidate rows and tool-call records per tenant.

What left this machine is kept for a year (app/local/egress/). Trace records are always bounded, by age and by size, and so are single calls of an AI model, whose days are summed up
before they go (app/local/usage/store.py). What the assistant told loses its words after 30 days and its rows after 90. For the others retention is off by default
(days = 0 means keep forever). When a positive number is
configured, the sweep deletes rows older than that many days. A file the person added is kept until they remove it; only a file
without a source, left by a stop, is taken away (app/local/kept_files.py). The sweep runs once a day
(`sweep(app)`; app/local/heartbeat/ says when, and does a missed day once).

The sweep can also be called directly:
    from app.local.retention import run_sweep_once
    await run_sweep_once(pool, wake_days=7, tool_call_days=30)
"""
from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from app.local import kept_files
from app.local.context import device_zone
from app.local.egress import book as egress
from app.local.observability import langfuse, store
from app.local.outbox import store as outbox
from app.local.responsibilities import store as responsibilities
from app.local.usage import store as usage_store

if TYPE_CHECKING:
    from app.local.tenancy import TenantPool

log = logging.getLogger(__name__)



async def sweep_tenant(conn, wake_days: int, tool_call_days: int, trace_days: int = 0,
                       trace_bytes: int = 0, *, usage_days: int = 0, usage_sums_days: int = 0,
                       zone: str = "UTC", told: bool = False, egress_days: int = 0, langfuse_too: bool = False) -> dict[str, int]:
    """Delete rows older than the configured retention inside the connection's current schema.

    Returns a dict of {table: rows_deleted} for logging.
    """
    deleted: dict[str, int] = {}

    if wake_days > 0:
        cur = await conn.execute(
            "DELETE FROM wake_events WHERE triggered_at < NOW() - (%s || ' days')::interval",
            (str(wake_days),),
        )
        deleted["wake_events"] = cur.rowcount

    if tool_call_days > 0:
        # called_at is TEXT (migration 014); cast to timestamptz for comparison
        cur = await conn.execute(
            "DELETE FROM tool_calls WHERE called_at::timestamptz < NOW() - (%s || ' days')::interval",
            (str(tool_call_days),),
        )
        deleted["tool_calls"] = cur.rowcount

    if trace_days > 0:
        if langfuse_too:
            await langfuse.aged(conn, days=trace_days)
        deleted["trace_records"] = await store.sweep(conn, days=trace_days, max_bytes=trace_bytes)

    if usage_days > 0:
        deleted["ai_usage"] = await usage_store.sweep(conn, days=usage_days, sums_days=usage_sums_days, fallback_zone=zone)

    if egress_days > 0:
        deleted["egress_log"] = await egress.sweep(conn, days=egress_days)

    if told:
        deleted["notifications"] = await outbox.sweep(conn)
        deleted["responsibilities"] = await responsibilities.sweep(conn)

    return deleted


async def run_sweep_once(pool: TenantPool, wake_days: int, tool_call_days: int, trace_days: int = 0,
                         trace_bytes: int = 0, **usage) -> bool:
    """Run the retention sweep across every tenant schema (or the shared schema when isolation is off). `usage`: the
    limits of the ledger of AI usage, as sweep_tenant takes them. Whether everything was swept."""
    ok = True
    if not (wake_days or tool_call_days or trace_days or usage.get("usage_days") or usage.get("told") or usage.get("egress_days")):
        return True

    from app.local import tenancy

    if pool.enforced:
        # Isolation on: sweep each known tenant schema in its own scope.
        for key in await pool.provisioner.known_tenants():
            with tenancy.tenant_scope(key):
                try:
                    async with pool.connection() as conn:
                        deleted = await sweep_tenant(conn, wake_days, tool_call_days, trace_days, trace_bytes, **usage)
                    if any(deleted.values()):
                        log.info("retention sweep tenant=%s deleted=%s", key, deleted)
                except Exception:
                    ok = False
                    log.warning("retention sweep failed for tenant=%s", key, exc_info=True)
    else:
        # Isolation off: one shared schema.
        with tenancy.system_scope():
            try:
                async with pool.connection() as conn:
                    deleted = await sweep_tenant(conn, wake_days, tool_call_days, trace_days, trace_bytes, **usage)
                if any(deleted.values()):
                    log.info("retention sweep (shared) deleted=%s", deleted)
            except Exception:
                ok = False
                log.warning("retention sweep failed (shared schema)", exc_info=True)
    return ok


class SweepFailed(Exception):
    """Something was not swept. The log says for whom."""


async def sweep(app) -> None:
    """Once a day (app/local/heartbeat/ says when)."""
    settings = app.state.settings
    ok = await run_sweep_once(
        app.state.store.pool,
        wake_days=settings.wake_candidate_retention_days,
        tool_call_days=settings.tool_call_retention_days,
        trace_days=settings.trace_retention_days,
        trace_bytes=settings.trace_max_mb * 1024 * 1024,
        usage_days=settings.usage_retention_days,
        usage_sums_days=settings.usage_sums_retention_days,
        zone=device_zone(settings),
        told=True,
        egress_days=settings.egress_retention_days,
        langfuse_too=langfuse.configured(settings),
    )
    await kept_files.sweep(app)
    if not ok:
        raise SweepFailed
