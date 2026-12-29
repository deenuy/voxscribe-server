"""The voice in one table: what a person notices, with how often it was measured and on what sound (VOX-OBS-009).

    uv run python -m app.local.observability.scorecard [--turns 1000] [--tenant <schema>] [--sound microphone]

Reads the engine's own records, like latency.py. A figure is never given without its count, and never mixes a real
microphone with a replay or a synthetic voice. What the records cannot tell is listed as not measured, with where it is.
The targets were proposed for engineering and are approved by nobody yet; the command judges nothing by them but says
where a figure stands. It ends with 0, and with 2 when there is nothing to look at.
"""
from __future__ import annotations

import argparse
import asyncio
import sys
from dataclasses import dataclass

import psycopg
from psycopg import sql

from app.local.config import Config
from app.local.observability.latency import percentile

SOUNDS = ("microphone", "replay", "synthetic", "not said")
ENOUGH = {50: 10, 95: 60, 99: 300}     # below these counts the percentile is one or two turns, and is not a figure
MANY = 100                             # for a share

# what cannot be told from the records, and where it is looked for
ELSEWHERE = (
    ("what is remembered after an interruption", "98 %", "uv run python -m evals.voice, conversation voice-017"),
    ("right tool for what was asked", "95 %", "uv run python -m evals.voice"),
    ("dictation succeeds", "98 %", "by ear: nothing about a dictation leaves the Mac, not even a count"),
    ("an action because of words sent early", "0", "tests/test_client_turns.py: a draft starts the model and nothing else"),
)


@dataclass(frozen=True)
class Row:
    name: str
    value: str
    target: str
    n: int
    note: str = ""


def _times(name: str, values: list[float], targets: dict[int, int | None]) -> list[Row]:
    rows = []
    for share, target in targets.items():
        few = len(values) < ENOUGH[share]
        rows.append(Row(f"{name}, {'median' if share == 50 else f'{share}th'}", f"{percentile(values, share):.0f} ms" if values else "-",
                        f"{target} ms" if target is not None else "", len(values), "too few to say" if values and few else ""))
    return rows


def _share(name: str, part: int, of: int, target: str, note: str = "") -> Row:
    return Row(name, f"{100 * part / of:.1f} %" if of else "-", target, of, note or ("too few to say" if 0 < of < MANY else ""))


async def look(conn, turns: int, sound: str) -> list[Row]:
    """The rows for the turns whose sound came from `sound`, among the newest `turns`."""
    own = "coalesce(w.attributes->>'sound', 'not said') = %(sound)s"
    with_ = ("WITH newest AS (SELECT trace_id FROM trace_records WHERE kind = 'turn' ORDER BY started_at DESC LIMIT %(turns)s),"
             f" t AS (SELECT DISTINCT w.trace_id FROM trace_records w JOIN newest USING (trace_id) WHERE w.kind IN ('wait', 'first_audio') AND {own}) ")
    args = {"turns": turns, "sound": sound}

    async def all_of(select: str) -> list[tuple]:
        return await (await conn.execute(with_ + select, args)).fetchall()

    async def times(kind: str) -> list[float]:
        return [float(v) for (v,) in await all_of(f"SELECT s.duration_ms FROM trace_records s JOIN t USING (trace_id) WHERE s.kind = '{kind}'")]

    [(replies,)] = await all_of("SELECT count(*) FROM t")
    [(cut, nobody, before)] = await all_of(
        "SELECT count(*) FILTER (WHERE s.status = 'ok'), count(*) FILTER (WHERE s.status = 'unfounded'),"
        " count(*) FILTER (WHERE s.status = 'ok' AND (s.attributes->>'found')::int = 0) FROM trace_records s JOIN t USING (trace_id)"
        " WHERE s.kind = 'interruption'")
    [(drafts, begun, taken)] = await all_of(
        "SELECT count(*), coalesce(sum((s.attributes->>'tries')::int), 0), count(*) FILTER (WHERE s.status = 'taken')"
        " FROM trace_records s JOIN t USING (trace_id) WHERE s.kind = 'draft'")
    [(pauses, went_on, sooner, wrong, held, saved)] = await all_of(
        "SELECT " + ", ".join(f"coalesce(sum((s.attributes->>'{k}')::int), 0)" for k in ("pauses", "went_on", "sooner", "wrong", "held"))
        + ", coalesce(sum(s.duration_ms), 0) FROM trace_records s JOIN t USING (trace_id) WHERE s.kind = 'turn_hint'")
    [(claims,)] = await all_of("SELECT count(*) FROM trace_records s JOIN t USING (trace_id) WHERE s.kind = 'gate' AND s.attributes->>'category' = 'no_receipt'")
    lead = await times("draft")
    good = sooner - wrong
    return [
        *_times("last word to first sound", await times("wait"), {50: 700, 95: 1500, 99: None}),
        *_times("interruption to the order to stop", await times("stop"), {95: 200}),
        _share("spoken over before the first clause was over", before, replies, "2 %", "a turn that ended too early looks like this, and so does a change of mind"),
        _share("stopped although nobody had spoken", nobody, replies, "2 %"),
        Row("replies that were interrupted", str(cut), "", replies),
        _share("a head start was used", taken, drafts, "", f"{begun} begun, {begun - taken} thrown away"),
        Row("lead of a head start, median", f"{percentile([v for v in lead if v], 50):.0f} ms" if any(lead) else "-", "", taken),
        Row("the audio model: pauses it judged", str(pauses), "", pauses, f"the person went on after {went_on}"),
        _share("  would have ended the turn sooner", sooner, pauses, "", f"by {saved // good} ms on average" if good > 0 else ""),
        _share("  and would have cut the person off", wrong, sooner, "2 %"),
        _share("  would have waited where the rules did not", held, pauses, ""),
        Row("a claim with no receipt, stopped by the gate", str(claims), "", replies, "none of these was said"),
    ]


async def twice(conn, turns: int) -> tuple[int, int]:
    """(actions done twice for one turn with the same request, actions) among the newest turns, whatever their sound."""
    row = await (await conn.execute(
        "WITH newest AS (SELECT (attributes->>'turn') AS turn FROM trace_records WHERE kind = 'turn' ORDER BY started_at DESC LIMIT %s),"
        " done AS (SELECT count(*) AS n FROM tool_calls c JOIN newest ON newest.turn = c.turn_id::text"
        " WHERE c.status = 'executed' AND c.side_effect IN ('write', 'irreversible') GROUP BY c.turn_id, c.tool, c.args_hash)"
        " SELECT coalesce(sum(n - 1), 0), coalesce(sum(n), 0) FROM done", (turns,))).fetchone()
    return int(row[0]), int(row[1])


def lines(sound: str, rows: list[Row]) -> list[str]:
    out = [f"\nSOUND: {sound}", f"{'':<48}{'value':>12}{'proposed':>10}{'n':>7}"]
    return out + [f"{r.name:<48}{r.value:>12}{r.target:>10}{r.n:>7}  {r.note}".rstrip() for r in rows]


async def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="scorecard", description="What a person notices of the voice, with counts.")
    parser.add_argument("--turns", type=int, default=1000, help="how many of the newest turns")
    parser.add_argument("--tenant", help="the tenant's schema; without it the shared one")
    parser.add_argument("--sound", choices=SOUNDS[:3], help="only this one")
    args = parser.parse_args(argv)
    shown = False
    async with await psycopg.AsyncConnection.connect(Config.from_env().database_url) as conn:
        await conn.set_read_only(True)
        if args.tenant:
            await conn.execute(sql.SQL("SET search_path TO {}, public").format(sql.Identifier(args.tenant)))
        for sound in (args.sound,) if args.sound else SOUNDS:
            rows = await look(conn, args.turns, sound)
            if any(r.n for r in rows):
                shown = True
                print("\n".join(lines(sound, rows)))
        again, done = await twice(conn, args.turns)
    if not shown:
        print("no turn with a report of its sound has been traced")
        return 2
    print(f"\nWHATEVER THE SOUND\n{'actions done twice for one request':<48}{again:>12}{'0':>10}{done:>7}")
    print("\nNOT IN THE RECORDS")
    print("\n".join(f"{name:<48}{'':>12}{target:>10}{'':>7}  {where}" for name, target, where in ELSEWHERE))
    print("\nThe speaker's own delay is not in the first sound. The targets are proposals.")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
