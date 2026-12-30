-- The engine says that it is alive, and the work it does by itself has a row. Tables are only added. They are the platform's own: with
-- tenant isolation on, the ones in the shared schema are used and hold nothing about a person.
--   engine_heartbeat   one row: when the scheduler last ended a pass, what it last fired, and its last trouble (a kind of error, never words)
--   periodic_jobs      one row for each piece of work that comes round. `next_run_at` outlives a restart. `lease_until` is set while it is
--                      being done, and gives it back when the engine stops in between. `attempts` counts the tries since it last went well.
--                      `catch_up`: what becomes of a time that passed while the engine was off, done once or left out
--   engine_log         each start of the engine and why, with when it stopped, and each failure of scheduled work
CREATE TABLE IF NOT EXISTS engine_heartbeat (
    only_row      BOOLEAN PRIMARY KEY DEFAULT TRUE CHECK (only_row),
    started_at    TIMESTAMPTZ NOT NULL,
    last_tick_at  TIMESTAMPTZ,
    last_fired_at TIMESTAMPTZ,
    last_fired    TEXT NOT NULL DEFAULT '',
    last_error    TEXT NOT NULL DEFAULT '',
    last_error_at TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS periodic_jobs (
    name          TEXT PRIMARY KEY,
    next_run_at   TIMESTAMPTZ NOT NULL,
    lease_until   TIMESTAMPTZ,
    attempts      INTEGER NOT NULL DEFAULT 0,
    catch_up      TEXT NOT NULL CHECK (catch_up IN ('run_once', 'skip')),
    last_begun_at TIMESTAMPTZ,
    last_ok_at    TIMESTAMPTZ,
    last_error    TEXT NOT NULL DEFAULT '',
    last_error_at TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS engine_log (
    id       BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    at       TIMESTAMPTZ NOT NULL,
    kind     TEXT NOT NULL CHECK (kind IN ('start', 'failure')),
    name     TEXT NOT NULL,
    detail   TEXT NOT NULL DEFAULT '',
    ended_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS engine_log_newest ON engine_log (kind, at DESC);
