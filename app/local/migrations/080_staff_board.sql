-- The AI staff board (app/local/staff/). The tables of each feature stay the truth and are read as they are. Here is only what has no home
-- there: the post of Vox as the chief of the staff, the end that a long work was given, and work that was closed and whose own row is gone.
--
-- assignments          a piece of work that one member of the staff owns
--   id                 "<source_kind>:<source_id>", the same as in the API
--   owner_id           an agent of the person (personal_agents.id), or "vox"
--   type, state        app/local/staff/states.py says which there are and which change is allowed. title, goal: the person's words, never in a log
--   wake_at, wake_on   what wakes it while it waits: a time, or a code such as "news". Waiting uses no computing
--   expires_at         a watch and a mission always have one
-- assignment_runs      one time that it was worked on, for work that keeps its runs here. `heartbeat_at` is its lease: a run that says nothing
--                      for too long is tried again, and has failed after three tries
-- assignment_events    every change of state, written in the same transaction as the change. note: a code

CREATE TABLE IF NOT EXISTS assignments (
    id            TEXT PRIMARY KEY,
    tenant        TEXT,
    owner_id      TEXT NOT NULL,
    parent_id     TEXT,
    type          TEXT NOT NULL CHECK (type IN ('always_on', 'standing', 'scheduled', 'watch', 'mission', 'one_off', 'system')),
    title         TEXT NOT NULL,
    goal          TEXT NOT NULL DEFAULT '',
    state         TEXT NOT NULL CHECK (state IN ('queued', 'working', 'sleeping', 'watching', 'needs_you', 'retrying', 'paused',
                                                 'completed', 'expired', 'cancelled', 'failed')),
    state_reason  TEXT NOT NULL DEFAULT '',
    step          INTEGER,
    progress      REAL CHECK (progress BETWEEN 0 AND 1),
    wake_at       TIMESTAMPTZ,
    wake_on       TEXT NOT NULL DEFAULT '',
    expires_at    TIMESTAMPTZ,
    done_when     TEXT NOT NULL DEFAULT '',
    source_kind   TEXT NOT NULL,
    source_id     TEXT NOT NULL,
    created_by    TEXT NOT NULL DEFAULT 'person' CHECK (created_by IN ('person', 'engine')),
    created_at    TIMESTAMPTZ NOT NULL,
    updated_at    TIMESTAMPTZ NOT NULL,
    closed_at     TIMESTAMPTZ,
    UNIQUE (source_kind, source_id),
    CHECK ((state IN ('completed', 'expired', 'cancelled', 'failed')) = (closed_at IS NOT NULL)),
    CHECK (type NOT IN ('watch', 'mission') OR closed_at IS NOT NULL OR expires_at IS NOT NULL),
    CHECK (type <> 'always_on' OR (closed_at IS NULL AND expires_at IS NULL))
);
-- One post that is always on, whatever the code above it does.
CREATE UNIQUE INDEX IF NOT EXISTS assignments_one_chief ON assignments ((true)) WHERE type = 'always_on';

CREATE TABLE IF NOT EXISTS assignment_runs (
    id             UUID PRIMARY KEY,
    tenant         TEXT,
    assignment_id  TEXT NOT NULL REFERENCES assignments (id) ON DELETE CASCADE,
    state          TEXT NOT NULL CHECK (state IN ('working', 'retrying', 'completed', 'failed', 'cancelled')),
    started_at     TIMESTAMPTZ NOT NULL,
    ended_at       TIMESTAMPTZ,
    heartbeat_at   TIMESTAMPTZ NOT NULL,
    attempt        INTEGER NOT NULL DEFAULT 1,
    outcome        TEXT NOT NULL DEFAULT '',
    error          TEXT NOT NULL DEFAULT '',
    CHECK ((state IN ('working', 'retrying')) = (ended_at IS NULL))
);
CREATE UNIQUE INDEX IF NOT EXISTS assignment_runs_one_open ON assignment_runs (assignment_id) WHERE ended_at IS NULL;

CREATE TABLE IF NOT EXISTS assignment_events (
    id             BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    tenant         TEXT,
    assignment_id  TEXT NOT NULL REFERENCES assignments (id) ON DELETE CASCADE,
    at             TIMESTAMPTZ NOT NULL,
    from_state     TEXT,
    to_state       TEXT NOT NULL,
    note           TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS assignment_events_of ON assignment_events (assignment_id, at);
