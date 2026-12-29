-- What a person wants to reach, and what Vox does for it again and again (VOX-GOL). Personal product only.
--
-- ask_runs, added:
--   intent          what kind of request it was: goal, research, draft, routine, or lookup (what every one was before). Set by rule
--   ack             what was said at once, before the work began
--   card            a question back with options to press: {question, detail, options: [{key, text, act}], chosen, dismissed}.
--                   `act` is what the option does. It is read here when it is pressed and never taken from the caller
--   routine_id      the routine that made this answer; NULL: the person asked
--
-- routines          work that comes back: what is looked for on the web, when, and in which conversation the result is put
--   searches        the words that leave this machine, exactly as they were shown before the person said yes
--   about           what the person said about themselves for it, in their own words. It never leaves this machine
--   days            1 Monday to 7 Sunday;  at_minute: minutes after midnight in `zone`
--   state           active, paused; a routine that is deleted is gone with its history
-- routine_runs      one row for each time: when it was due, what came of it as a code, how many were found and shown
-- routine_seen      the digest of each address that was shown, so that nothing is told twice
-- routine_alarms    when to call which run next (responsibilities/timing.py). It can be lost and is made again from `routines`

ALTER TABLE ask_runs ADD COLUMN IF NOT EXISTS intent TEXT;
ALTER TABLE ask_runs ADD COLUMN IF NOT EXISTS ack TEXT;
ALTER TABLE ask_runs ADD COLUMN IF NOT EXISTS card JSONB;

CREATE TABLE IF NOT EXISTS routines (
    id            UUID PRIMARY KEY,
    tenant        TEXT,
    title         TEXT NOT NULL,
    task          TEXT NOT NULL,
    searches      TEXT[] NOT NULL CHECK (cardinality(searches) BETWEEN 1 AND 3),
    about         TEXT NOT NULL DEFAULT '',
    days          SMALLINT[] NOT NULL CHECK (cardinality(days) BETWEEN 1 AND 7),
    at_minute     INTEGER NOT NULL CHECK (at_minute BETWEEN 0 AND 1439),
    zone          TEXT NOT NULL,
    thread_id     UUID NOT NULL,
    state         TEXT NOT NULL DEFAULT 'active' CHECK (state IN ('active', 'paused')),
    next_number   INTEGER NOT NULL DEFAULT 1,
    next_at       TIMESTAMPTZ,
    created_at    TIMESTAMPTZ NOT NULL,
    changed_at    TIMESTAMPTZ NOT NULL
);
-- The same request twice is one routine.
CREATE UNIQUE INDEX IF NOT EXISTS routines_once ON routines (lower(title));

CREATE TABLE IF NOT EXISTS routine_runs (
    id            UUID PRIMARY KEY,
    tenant        TEXT,
    routine_id    UUID NOT NULL REFERENCES routines (id) ON DELETE CASCADE,
    number        INTEGER NOT NULL,
    due_at        TIMESTAMPTZ NOT NULL,
    started_at    TIMESTAMPTZ NOT NULL,
    ended_at      TIMESTAMPTZ,
    outcome       TEXT CHECK (outcome IN ('new', 'nothing_new', 'failed', 'network_off')),
    found         INTEGER NOT NULL DEFAULT 0,
    shown         INTEGER NOT NULL DEFAULT 0,
    ask_run_id    UUID,
    UNIQUE (routine_id, number)
);
CREATE INDEX IF NOT EXISTS routine_runs_of ON routine_runs (routine_id, number DESC);

CREATE TABLE IF NOT EXISTS routine_seen (
    routine_id    UUID NOT NULL REFERENCES routines (id) ON DELETE CASCADE,
    key           TEXT NOT NULL,
    tenant        TEXT,
    at            TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (routine_id, key)
);

CREATE TABLE IF NOT EXISTS routine_alarms (
    ref          UUID PRIMARY KEY,
    tenant       TEXT,
    number       INTEGER NOT NULL,
    due_at       TIMESTAMPTZ NOT NULL,
    lease_until  TIMESTAMPTZ,
    lease_by     UUID,
    failures     INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS routine_alarms_due ON routine_alarms (due_at);

ALTER TABLE ask_runs ADD COLUMN IF NOT EXISTS routine_id UUID REFERENCES routines (id) ON DELETE SET NULL;

ALTER TABLE notifications DROP CONSTRAINT IF EXISTS notifications_kind_check;
ALTER TABLE notifications ADD CONSTRAINT notifications_kind_check
    CHECK (kind IN ('reminder', 'timer', 'brief', 'interview', 'appointment', 'watch', 'routine'));
