"""How long each step of the recent turns took, against the budgets of a voice turn (VOX-OBS-009).

    uv run python -m app.local.observability.latency [--turns 200] [--tenant <schema>]

Reads the engine's own records only: it needs no viewer and no engine, and starts neither. It ends with 0 when
every budget is met, 1 when one is missed, and 2 when there is nothing to judge. The figures count only on the
machine that runs the engine, so it names the machine and the models that are loaded.
"""
from __future__ import annotations

import argparse
import asyncio
import math
import platform
import sys

import psycopg
from psycopg import sql

from app.local.config import Config
from app.local.runtime_status import probe_runtime

# step -> (its budget at the 95th percentile in ms, which spans it is: a condition on `s`, and on the turn `t`)
_BY_RULE = "t.attributes->>'route' <> 'llm'"
_BY_MODEL = "t.attributes->>'route' = 'llm'"
STEPS = {
    "heard, on record": (None, "s.kind = 'heard'"),
    "choosing who answers": (None, "s.kind = 'route'"),
    "a step of a tool's graph": (None, "s.kind = 'step'"),
    "gate, one clause": (1, "s.kind = 'gate'"),
    "local tool": (300, "s.kind = 'tool_call'"),
    "reply model, read into memory": (None, "s.kind = 'model_call' AND s.attributes ? 'load_ms'"),
    "reply model, first word": (600, "s.kind = 'model_call' AND s.attributes ? 'first_token_ms'"),
    "first sentence, by a rule": (400, f"s.kind = 'first_sentence' AND {_BY_RULE}"),
    "first sentence, by the reply model": (700, f"s.kind = 'first_sentence' AND {_BY_MODEL}"),
    # what only the machine with the microphone knows, and tells afterwards (app/local/turns/heard.py)
    "pause that ended the turn": (None, "s.kind = 'pause'"),
    "last words written down": (None, "s.kind = 'written'"),
    "network, there and back": (None, "s.kind = 'network'"),
    "voice: words here to first sound": (None, "s.kind = 'voice'"),
    "turn over to first sound, by a rule": (None, f"s.kind = 'first_audio' AND {_BY_RULE}"),
    "turn over to first sound, by the model": (None, f"s.kind = 'first_audio' AND {_BY_MODEL}"),
    "LAST WORD TO FIRST SOUND, by a rule": (None, f"s.kind = 'wait' AND {_BY_RULE}"),
    "LAST WORD TO FIRST SOUND, by the model": (None, f"s.kind = 'wait' AND {_BY_MODEL}"),
    "interruption to the order to stop": (None, "s.kind = 'stop'"),
}
LOADING = "reply model, read into memory"
_VALUE = ("CASE s.kind WHEN 'model_call' THEN (s.attributes->>'first_token_ms')::float8"
          " WHEN 'gate' THEN (s.attributes->>'cost_us')::float8 / 1000 ELSE s.duration_ms::float8 END")


def percentile(values: list[float], share: int) -> float:
    """Nearest rank: a time that was measured."""
    return sorted(values)[max(0, math.ceil(len(values) * share / 100) - 1)]


async def measure(conn, turns: int) -> dict[str, list[float]]:
    """step -> its times in the newest `turns` turns."""
    out = {}
    for step, (_, condition) in STEPS.items():
        value = "(s.attributes->>'load_ms')::float8" if step == LOADING else _VALUE
        rows = await (await conn.execute(
            f"WITH t AS (SELECT trace_id, attributes FROM trace_records WHERE kind = 'turn'"
            f" ORDER BY started_at DESC LIMIT %s) SELECT {value} FROM trace_records s JOIN t USING (trace_id)"
            f" WHERE {condition}", (turns,))).fetchall()
        out[step] = [v for (v,) in rows if v is not None]
    return out


def report(times: dict[str, list[float]]) -> tuple[list[str], list[str]]:
    """(the lines to print, the steps over their budget)."""
    lines, over = [f"{'step':<42}{'n':>6}{'median':>10}{'95th':>10}{'99th':>10}{'budget':>10}"], []
    for step, values in times.items():
        budget = STEPS[step][0]
        if not values:
            lines.append(f"{step:<42}{0:>6}")
            continue
        p50, p95, p99 = (percentile(values, share) for share in (50, 95, 99))
        missed = budget is not None and p95 > budget
        over += [step] * missed
        lines.append(f"{step:<42}{len(values):>6}{p50:>10.1f}{p95:>10.1f}{p99:>10.1f}{budget or '':>10}{'  OVER' if missed else ''}")
    return lines, over


async def interruptions(conn, turns: int) -> tuple[int, int]:
    """(replies that were cut short, those of them where nobody had spoken) in the newest `turns` turns."""
    row = await (await conn.execute(
        "WITH t AS (SELECT trace_id FROM trace_records WHERE kind = 'turn' ORDER BY started_at DESC LIMIT %s)"
        " SELECT count(*) FILTER (WHERE s.status = 'ok'), count(*) FILTER (WHERE s.status = 'unfounded')"
        " FROM trace_records s JOIN t USING (trace_id) WHERE s.kind = 'interruption'", (turns,))).fetchone()
    return row[0], row[1]


async def sources(conn, turns: int) -> list[tuple[str, int]]:
    """Where the sound of these turns came from, as the client said it: (source, turns)."""
    return await (await conn.execute(
        "WITH t AS (SELECT trace_id FROM trace_records WHERE kind = 'turn' ORDER BY started_at DESC LIMIT %s)"
        " SELECT coalesce(s.attributes->>'sound', 'not said'), count(DISTINCT s.trace_id) FROM trace_records s JOIN t USING (trace_id)"
        " WHERE s.kind = 'wait' GROUP BY 1 ORDER BY 2 DESC", (turns,))).fetchall()


async def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="latency", description="The steps of recent voice turns against their budgets.")
    parser.add_argument("--turns", type=int, default=200, help="how many of the newest turns")
    parser.add_argument("--tenant", help="the tenant's schema; without it the shared one")
    args = parser.parse_args(argv)
    settings = Config.from_env()
    async with await psycopg.AsyncConnection.connect(settings.database_url) as conn:
        await conn.set_read_only(True)
        if args.tenant:
            await conn.execute(sql.SQL("SET search_path TO {}, public").format(sql.Identifier(args.tenant)))
        times = await measure(conn, args.turns)
        cut, unfounded = await interruptions(conn, args.turns)
        sounds = await sources(conn, args.turns)
    probe = await probe_runtime(settings.ollama_host)
    loaded = ", ".join(sorted(m.get("name", "") for m in (probe or {}).get("loaded", []))) or "none"
    print(f"machine {platform.node()} ({platform.machine()}), models loaded now: {loaded}\n")
    if not any(times.values()):
        print("no turn has been traced")
        return 2
    lines, over = report(times)
    print("\n".join(lines))
    print(f"\ninterruptions: {cut}, of them {unfounded} where nobody had spoken")
    print("what the client reported came from: " + (", ".join(f"{n} {name}" for name, n in sounds) or "nothing yet"))
    print("The first sentence is not the first sound: only LAST WORD TO FIRST SOUND is what a person waits.")
    print("\nMET" if not over else f"\nMISSED: {', '.join(over)}")
    return 1 if over else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
