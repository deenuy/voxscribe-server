"""How Career Scout gets better: by rows, and no model is trained (docs/career-scout.md).

    record(...)     the person saved, skipped, applied to or wants more like a find: one row, with how the find scored
    settle(...)     three such signals that say the same about one thing, and none that says the opposite, move its weight by one small step.
                    A new version of the profile says so in a sentence, and the person can go back
    after(...)      once for each time that was told: which sources and companies the finds came from

What a signal says about a thing: a find that was saved and has much of it, or was skipped and has little of it, says that it counts. The
other way round says that it counts less. A middling value says nothing. A signal is used for one change of a thing's weight and then no more.
"""
from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import replace

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from app.local import tenancy
from app.local.ask.routines import boards, roundup
from app.local.ask.scout import ID
from app.local.ask.scout import profile as p
from app.local.ask.scout.judge import NAMES, USUAL
from app.local.harness.tasks import Task, Tasks

log = logging.getLogger("app.local.ask.scout.learning")

SAVE, SKIP, APPLIED, MORE = "save", "skip", "applied", "more_like_this"
SIGNALS = (SAVE, SKIP, APPLIED, MORE)
NEEDED, STEP = 3, 0.1           # signals that agree; how far a weight moves for them
HIGH, LOW = 0.7, 0.3
LEARNS = tuple(k for k in USUAL if k not in ("liked",))        # what the person said they like is theirs alone to change


async def _rows(app, sql: str, params: Sequence = ()) -> list[dict]:
    async with app.state.store.pool.connection() as conn:
        conn.row_factory = dict_row
        done = await conn.execute(sql, params)
        rows = await done.fetchall() if done.description else []
        await conn.commit()
    return rows


async def find(app, key: str) -> dict | None:
    """A find of its work by its key, with how it scored: from the newest piece of work that has it."""
    return next((x for t in await Tasks.for_app(app).lately(ID) for x in (t.result or {}).get("items", ()) if x["key"] == key), None)


async def record(app, key: str, signal: str, reason: str = "") -> bool:
    """Kept once for each find and signal. A skip takes a save back, and the other way round. False: it is no find of this agent."""
    if signal not in SIGNALS or (item := await find(app, key)) is None:
        return False
    gone = {SAVE: SKIP, SKIP: SAVE, APPLIED: SKIP, MORE: SKIP}[signal]
    await _rows(app, "DELETE FROM scout_feedback WHERE item_key = %s AND signal = %s AND used_in IS NULL", (key, gone))
    new = await _rows(app, "INSERT INTO scout_feedback (tenant, item_key, signal, reason, features) VALUES (%s, %s, %s, %s, %s) ON CONFLICT (item_key, signal) DO NOTHING RETURNING id",
                      (tenancy.current_tenant(), key, signal, reason[:200], Jsonb(item.get("features") or {})))
    if new:
        if signal == SAVE:
            await _rows(app, "INSERT INTO source_stats (source, tenant, saved) VALUES (%s, %s, 1) ON CONFLICT (source) DO UPDATE SET saved = source_stats.saved + 1", (roundup.site(item["url"]), tenancy.current_tenant()))
        if signal != SKIP:
            await _rows(app, "UPDATE company_watch SET notes = 'saved' WHERE company = %s", (" ".join(str(item["fields"].get("company") or "").split())[:80],))
        await settle(app)
    return True


async def marked(app, key: str, what: str) -> None:
    """The mark of a find in the app or by voice: save, skip or clear. It never costs the mark itself anything."""
    try:
        if what == "clear":
            await _rows(app, "DELETE FROM scout_feedback WHERE item_key = %s AND signal IN ('save', 'skip') AND used_in IS NULL", (key,))
        else:
            await record(app, key, what)
    except Exception as exc:  # noqa: BLE001 - the mark is kept, and nothing is learned from it
        log.warning("scout: a mark was not learned from error=%s", type(exc).__name__)


def votes(rows: Sequence[Mapping], name: str) -> list[int]:
    """What each signal says about one thing: 1 it counts, -1 it counts less, 0 nothing. The newest first."""
    out = []
    for r in rows:
        had = (r["features"] or {}).get(name)
        liked = -1 if r["signal"] == SKIP else 1
        out.append(0 if had is None else liked if had >= HIGH else -liked if had <= LOW else 0)
    return out


async def settle(app) -> p.Profile | None:
    """A change, when enough signals agree. At most one thing at a time, the one with the most signals."""
    profiles = p.Profiles.for_app(app)
    now = await profiles.now()
    rows = await _rows(app, "SELECT id, signal, features FROM scout_feedback WHERE used_in IS NULL ORDER BY at DESC, id DESC LIMIT 30")
    if now is None or len(rows) < NEEDED:
        return None
    agreed = []
    for name in LEARNS:
        said = [v for v in votes(rows, name) if v]
        factor = float(now.weights.get(name, 1.0))
        if len(said) >= NEEDED and len(set(said)) == 1 and (factor < p.MOST if said[0] > 0 else factor > p.LEAST):
            agreed.append((len(said), name, said[0], factor))
    if not agreed:
        return None
    n, name, way, factor = max(agreed, key=lambda x: x[0])
    why = f"{n} finds that you saved or skipped agree: {NAMES[name]} counts {'more' if way > 0 else 'less'} now."
    made = await profiles.add(replace(now, weights={**now.weights, name: factor + way * STEP}, source=p.LEARNED, why=why))
    if made is None:
        return None
    used = [r["id"] for r, v in zip(rows, votes(rows, name), strict=True) if v]
    await _rows(app, "UPDATE scout_feedback SET used_in = %s WHERE id = ANY(%s)", (made.version, used))
    log.info("scout: learned version=%d what=%s way=%d from=%d", made.version, name, way, n)
    return made


async def after(app, task: Task) -> None:
    """Where the finds of a time came from. Called once for each time that was kept (ask/routines/research.py once)."""
    result, tenant = task.result or {}, tenancy.current_tenant()
    for source, n in ((result.get("more") or {}).get("sources") or {}).items():
        await _rows(app, "INSERT INTO source_stats (source, tenant, found) VALUES (%s, %s, %s) ON CONFLICT (source) DO UPDATE SET found = source_stats.found + excluded.found", (source, tenant, n))
    for item in result.get("items", ()):
        site, ref = roundup.site(item["url"]), boards.ref_of(item["url"])
        await _rows(app, "INSERT INTO source_stats (source, tenant, kept) VALUES (%s, %s, 1) ON CONFLICT (source) DO UPDATE SET kept = source_stats.kept + 1", (site, tenant))
        if company := " ".join(str(item["fields"].get("company") or "").split())[:80]:
            await _rows(app, "INSERT INTO company_watch (company, tenant, ats, board_url, last_checked, yield) VALUES (%s, %s, %s, %s, now(), 1) ON CONFLICT (company) DO UPDATE SET last_checked = now(), yield = company_watch.yield + 1,"
                             " ats = CASE excluded.ats WHEN '' THEN company_watch.ats ELSE excluded.ats END, board_url = CASE excluded.board_url WHEN '' THEN company_watch.board_url ELSE excluded.board_url END",
                        (company, tenant, ref.board if ref else "", f"https://{'boards.' if ref.board == boards.GREENHOUSE else ''}{boards.SITES[ref.board]}/{ref.org}" if ref else ""))


async def yields(app) -> dict[str, float]:
    """source -> the share of what was found there that was good enough to tell, between 0 and 1. For the order in which finds are opened."""
    return {r["source"]: (r["kept"] + r["saved"] + 1) / (r["found"] + r["saved"] + 2) for r in await _rows(app, "SELECT source, found, kept, saved FROM source_stats")}


async def watched(app, most: int = 3) -> list[str]:
    """The boards of companies whose role the person saved or applied to, as sources of a routine: "ashby:name". Only a company's own public name goes there."""
    rows = await _rows(app, "SELECT ats, board_url FROM company_watch WHERE ats IN ('ashby', 'greenhouse', 'lever') AND notes = 'saved' ORDER BY last_checked NULLS FIRST LIMIT %s", (most,))
    return [f"{r['ats']}:{r['board_url'].rsplit('/', 1)[-1]}" for r in rows]
