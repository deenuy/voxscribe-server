"""The same record for a conversation that took place before there was one, from what older tables kept of it. For a copy of the database, by hand:

    python -m app.local.record.backfill voice <meeting id> --database-url postgresql:///name_of_a_copy_replay

It writes into a database whose name ends in _replay and into no other. Nothing is made up: what was not kept then stays empty, and the row says that it
was filled in afterwards (replayed). How a conversation ended was not kept, except that it was closed: "unknown".
"""
from __future__ import annotations

import argparse
import re
import sys

COPY = "_replay"

_VOICE = """
INSERT INTO conversation_records (kind, ref, tenant, began_at, last_at, ended_at, end_reason, engine_version, client, models, prompt_version, replayed)
SELECT 'voice', m.id, m.tenant, m.started_at, coalesce(m.ended_at, x.last_at), coalesce(m.ended_at, x.last_at), 'unknown', NULL, '{}',
       jsonb_strip_nulls(jsonb_build_object('reply', (SELECT jsonb_build_object('name', r.attributes ->> 'model') FROM trace_records r JOIN turns t ON r.trace_id = replace(t.id, '-', '')
                                                      WHERE t.meeting_id = m.id AND r.kind = 'model_call' GROUP BY r.attributes ->> 'model' ORDER BY count(*) DESC LIMIT 1))),
       (SELECT max(r.attributes ->> 'instructions_version') FROM trace_records r JOIN turns t ON r.trace_id = replace(t.id, '-', '') WHERE t.meeting_id = m.id AND r.kind = 'model_call'), true
FROM meetings m, LATERAL (SELECT max(t.ended_at::timestamptz) AS last_at FROM turns t WHERE t.meeting_id = m.id) x
WHERE m.id = %(ref)s AND m.origin = 'wake' ON CONFLICT DO NOTHING"""

# The client's own times came with its report after each reply, and the trace has them: pause, written, wait, network and voice.
_VOICE_TURNS = """
INSERT INTO turn_records (turn_id, kind, ref, at, ended_at, state, route, asr_confidence, first_ms, token_ms, pause_ms, written_ms, sound_ms, network_ms, voice_ms, trace_id)
SELECT t.id, 'voice', t.meeting_id, t.started_at::timestamptz, t.ended_at::timestamptz,
       CASE WHEN coalesce(p.barge_in, false) OR s.ended IN ('interrupted', 'cancelled') THEN 'interrupted' WHEN s.ended = 'failed' THEN 'failed' WHEN t.ended_at IS NULL THEN 'unfinished' ELSE 'complete' END,
       s.route, NULL, s.first_ms, s.token_ms, s.pause_ms, s.written_ms, s.sound_ms, s.network_ms, s.voice_ms, replace(t.id, '-', '')
FROM turns t
LEFT JOIN LATERAL (SELECT bool_or(r.barge_in) AS barge_in FROM replies r WHERE r.meeting_id = t.meeting_id AND r.turn_n = t.turn_n) p ON true
LEFT JOIN LATERAL (SELECT max(r.attributes ->> 'route') FILTER (WHERE r.kind = 'turn') AS route, max(r.attributes ->> 'ended') FILTER (WHERE r.kind = 'turn') AS ended,
                          max(r.duration_ms) FILTER (WHERE r.kind = 'first_sentence') AS first_ms, greatest(0, min(round(extract(epoch FROM r.started_at - t.started_at::timestamptz) * 1000)::int + (r.attributes ->> 'first_token_ms')::int) FILTER (WHERE r.kind = 'model_call')) AS token_ms,
                          max(r.duration_ms) FILTER (WHERE r.kind = 'pause') AS pause_ms, max(r.duration_ms) FILTER (WHERE r.kind = 'written') AS written_ms,
                          max(r.duration_ms) FILTER (WHERE r.kind = 'first_audio') AS sound_ms, max(r.duration_ms) FILTER (WHERE r.kind = 'network') AS network_ms,
                          max(r.duration_ms) FILTER (WHERE r.kind = 'voice') AS voice_ms
                   FROM trace_records r WHERE r.trace_id = replace(t.id, '-', '')) s ON true
WHERE t.meeting_id = %(ref)s ON CONFLICT DO NOTHING"""

_CHAT = """
INSERT INTO conversation_records (kind, ref, began_at, last_at, ended_at, end_reason, models, prompt_version, replayed)
SELECT 'chat', a.thread_id::text, min(a.created_at), max(coalesce(a.finished_at, a.created_at)), max(coalesce(a.finished_at, a.created_at)), 'unknown',
       jsonb_build_object('answers', jsonb_build_object('name', mode() WITHIN GROUP (ORDER BY a.model) FILTER (WHERE a.model <> ''))),
       (SELECT max(r.attributes ->> 'instructions_version') FROM trace_records r JOIN ask_runs b ON r.trace_id = replace(b.id::text, '-', '') WHERE b.thread_id::text = %(ref)s), true
FROM ask_runs a WHERE a.thread_id::text = %(ref)s AND a.modality = 'text' GROUP BY a.thread_id ON CONFLICT DO NOTHING"""

# Of a typed answer the time of its first words was not kept, only the whole: first_ms stays empty.
_CHAT_TURNS = """
INSERT INTO turn_records (turn_id, kind, ref, at, ended_at, state, route, error_code, trace_id)
SELECT a.id::text, 'chat', a.thread_id::text, a.created_at, a.finished_at, CASE WHEN a.interrupted THEN 'interrupted' WHEN a.finished_at IS NULL THEN 'unfinished' ELSE 'complete' END,
       nullif(a.intent, ''), NULL, replace(a.id::text, '-', '')
FROM ask_runs a WHERE a.thread_id::text = %(ref)s AND a.modality = 'text' ON CONFLICT DO NOTHING"""

STEPS = {"voice": (_VOICE, _VOICE_TURNS), "chat": (_CHAT, _CHAT_TURNS)}


def is_copy(name: str) -> bool:
    return re.fullmatch(r"[a-z0-9_]+" + COPY, name) is not None


# What the report of a test run wrote down about its setup, if the conversation was one.
KNOWN = ("app_version", "app_commit", "engine_commit", "engine_version", "device", "test_run_id", "travel_mode")
_KNOWN = """
UPDATE conversation_records SET client = jsonb_strip_nulls(jsonb_build_object('version', %(app_version)s::text, 'commit', %(app_commit)s::text, 'computer', %(device)s::text)),
    engine_commit = %(engine_commit)s, engine_version = %(engine_version)s, test_run_id = %(test_run_id)s, travel_mode = %(travel_mode)s::boolean
WHERE kind = %(kind)s AND ref = %(ref)s AND replayed"""


def fill(conn, kind: str, ref: str, known: dict | None = None) -> int:
    """How many turns. The caller looked at the name of the database. `known`: what was written down elsewhere at the time (KNOWN)."""
    from app.local.record.summary import _NUMBERS

    who = {"kind": kind, "ref": ref}
    with conn.transaction():
        conn.execute(STEPS[kind][0], who)
        turns = conn.execute(STEPS[kind][1], who).rowcount
        if known:
            conn.execute(_KNOWN, {**dict.fromkeys(KNOWN), **known, **who})
        conn.execute(_NUMBERS, who)
    return turns


def main() -> None:
    import psycopg

    parser = argparse.ArgumentParser(description="Fill in the record of an older conversation, in a copy of the database.")
    parser.add_argument("kind", choices=sorted(STEPS))
    parser.add_argument("ref")
    parser.add_argument("--database-url", required=True)
    parser.add_argument("--known", action="append", default=[], metavar="NAME=VALUE", help=f"from the report of a test run: {', '.join(KNOWN)}")
    args = parser.parse_args()
    known = dict(pair.split("=", 1) for pair in args.known)
    if unknown := set(known) - set(KNOWN):
        parser.error(f"not known: {', '.join(sorted(unknown))}")
    with psycopg.connect(args.database_url) as conn:
        name = conn.execute("SELECT current_database()").fetchone()[0]
        conn.commit()
        if not is_copy(name):
            sys.exit(f"refused: {name} is no copy. The name of a copy ends in {COPY}")
        print(f"{fill(conn, args.kind, args.ref, known)} turns filled in")


if __name__ == "__main__":
    main()
