"""system_health in the database. The rows are about computers and about nobody, so they are the engine's own and stand in its schema, whoever talks."""
from __future__ import annotations

from collections.abc import Sequence

from app.local import tenancy

KEEP_DAYS = 30
COLUMNS = ("id", "sampled_at", "machine", "reason", "changed", "conversation_id", "mode", "cpu_pct", "gpu_pct", "ram_mb", "swap_mb", "ollama_queue", "model_load_ms", "audio_device", "link_up",
           "link_kind", "signal_dbm", "channel", "address_hash", "access_point", "router_ok", "internet_ok", "peer_rtt_ms")
_ADD = f"INSERT INTO system_health ({', '.join(COLUMNS)}) VALUES ({', '.join(f'%({c})s' for c in COLUMNS)}) ON CONFLICT (id) DO NOTHING"


async def keep(pool, lines: Sequence[dict]) -> None:
    """Sent twice, a line is there once."""
    with tenancy.system_scope():
        async with pool.connection() as conn, conn.transaction(), conn.cursor() as cur:
            await cur.executemany(_ADD, [{c: line.get(c) for c in COLUMNS} | {"changed": list(line.get("changed") or ())} for line in lines])


async def sweep(pool, *, days: int = KEEP_DAYS) -> int:
    with tenancy.system_scope():
        async with pool.connection() as conn:
            gone = await conn.execute("DELETE FROM system_health WHERE sampled_at < now() - make_interval(days => %s)", (days * 1000,))
            await conn.commit()
            return gone.rowcount
