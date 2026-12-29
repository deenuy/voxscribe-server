"""The reads behind the Quality page's Conversations tab (VOX-OBS-011). Ported from the owner's other project and adapted to the
engine's tables: ask_runs (one question each, its checks and the person's thumb), ai_usage (each model call, joined by the
trace identifier that a question and its calls share) and trace_records (the question's own trace, by its root step).

Its rules are kept: statements are added up and never averaged, a measure that did not apply is left out, a question with no
answer ten minutes after it began is stopped.

The statement selects identifiers, counts, codes, times, the question's own text and the names of models. The answer, the
unsupported statements and the comment of a thumb are never selected, so they never leave this module. The filter is one of
the fixed keys of SHOW; no request value goes into the text of the statement.
"""
from __future__ import annotations

import uuid
from typing import Any

from psycopg.rows import dict_row

PAGE = 20
SHOW = {
    "all": "true",
    "look": "bool_or(vote < 0 OR failure NOT IN ('none', 'running', 'not_checked'))",
    "down": "bool_or(vote < 0)",
}

# One question's outcome, by the first rule that holds. Only the code leaves the database.
_FAILURE = """CASE
    WHEN r.answer IS NULL THEN CASE WHEN r.created_at < now() - interval '10 minutes' THEN 'stopped' ELSE 'running' END
    WHEN r.checks->>'complete' IS NULL THEN 'not_checked'
    WHEN NOT (r.checks->>'complete')::boolean THEN 'not_finished'
    WHEN jsonb_typeof(r.checks->'unsupported') = 'array' AND jsonb_array_length(r.checks->'unsupported') > 0 THEN 'unsupported'
    ELSE 'none' END"""

_RUNS = f"""
WITH runs AS (
    SELECT r.id, r.thread_id, r.question, r.created_at, r.latency_ms AS ms, r.reasons, r.intent AS kind,
           r.routine_id IS NOT NULL AS routine, r.answer IS NULL AS unanswered, r.finished_at IS NOT NULL AS finished,
           replace(r.id::text, '-', '') AS trace,
           CASE WHEN r.good IS TRUE THEN 1 WHEN r.good IS FALSE THEN -1 ELSE 0 END AS vote,
           {_FAILURE} AS failure,
           CASE WHEN (r.checks->>'complete')::boolean THEN (r.checks->>'claims')::int END AS claims,
           CASE WHEN (r.checks->>'complete')::boolean THEN (r.checks->>'supported')::int END AS supported
    FROM ask_runs r
),
"""

# The page of conversations is chosen first (newest first, with the filter and the paging), then only its questions are read.
_PAGE = _RUNS + """
found AS (
    SELECT thread_id AS id, max(created_at) AS last_at, count(*) OVER ()::int AS n
    FROM runs
    WHERE %(run)s::uuid IS NULL OR thread_id = (SELECT thread_id FROM ask_runs WHERE id = %(run)s::uuid)
    GROUP BY thread_id
    HAVING {show}
    ORDER BY max(created_at) DESC, thread_id DESC
    LIMIT %(limit)s OFFSET %(offset)s
),
mine AS (
    SELECT runs.* FROM runs JOIN found ON found.id = runs.thread_id
),
calls AS (
    SELECT u.trace_id AS trace, count(*) AS calls, count(*) FILTER (WHERE u.status = 'failed') AS calls_failed,
           sum(u.tokens_in) AS tokens_in, sum(u.tokens_out) AS tokens_out, bool_or(u.estimated) AS estimated
    FROM ai_usage u
    JOIN mine ON mine.trace = u.trace_id
    GROUP BY u.trace_id
)
SELECT mine.thread_id::text AS conversation, found.n, mine.id::text AS id, mine.question, mine.created_at AS at,
       mine.ms, mine.kind, mine.routine, mine.unanswered, mine.finished, mine.failure, mine.vote, mine.reasons,
       mine.claims, mine.supported, mine.trace, t.status AS trace_status,
       coalesce(c.calls, 0) AS calls, coalesce(c.calls_failed, 0) AS calls_failed, c.tokens_in, c.tokens_out,
       coalesce(c.estimated, false) AS estimated,
       EXISTS (SELECT 1 FROM memory_uses m WHERE m.run_id = mine.id::text AND cardinality(m.item_ids) > 0) AS memory
FROM mine
JOIN found ON found.id = mine.thread_id
LEFT JOIN calls c ON c.trace = mine.trace
LEFT JOIN trace_records t ON t.trace_id = mine.trace AND t.span_id = left(mine.trace, 16)
ORDER BY found.last_at DESC, found.id DESC, mine.created_at, mine.id
"""


async def page(conn, *, show: str, offset: int, run: uuid.UUID | None) -> tuple[int, list[dict[str, Any]]]:
    """One page of conversations, newest first, and every question of each: one statement whatever the page holds.
    `total` counts all the conversations the filter chooses."""
    conn.row_factory = dict_row
    params = {"run": str(run) if run else None, "limit": PAGE, "offset": offset}
    rows = await (await conn.execute(_PAGE.replace("{show}", SHOW[show]), params)).fetchall()
    return (rows[0]["n"] if rows else 0), rows
