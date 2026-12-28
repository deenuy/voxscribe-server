-- Agents and runs (VOX-AGT-001, VOX-AGT-002, VOX-CTL-003). The engine's fixed roles are code
-- (app/local/agents/roles.py); these tables hold what the owner set about them and the background
-- work they did. Reached only through app/local/agents/store.py.
--
--   agent_settings     one row: whether this tenant has turned runs on. Its row is also the lock
--                      that makes "at most three queued" and "at most five waiting" hold when two
--                      requests race
--   agent_states       a role with no row is running
--   agent_tool_blocks  a tool the owner withdrew from a role; giving it back deletes the row
--   agent_runs         one row per run. request and result are the tenant's text and never leave
--                      this table for a log, an event or the journal
--     origin_kind      what started it: a turn, a typed request or a schedule
--     current_agent    the role that has the work now
--     tainted          untrusted content was read (VOX-AGT-011)
--     private_read     mail, calendar, reminders or books were read (VOX-AGT-005 item 9)
--     counters         kept in the same transaction as the journal record they count
--     delivered_at     when the result, or the scripted line of a run that failed, was given
-- tenant is the tenant in scope when the row was written; NULL with isolation off.

CREATE TABLE IF NOT EXISTS agent_settings (
    id          SMALLINT PRIMARY KEY DEFAULT 1 CHECK (id = 1),
    tenant      TEXT,
    enabled     BOOLEAN NOT NULL DEFAULT FALSE,
    changed_at  TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS agent_states (
    agent       TEXT PRIMARY KEY,
    tenant      TEXT,
    state       TEXT NOT NULL CHECK (state IN ('running', 'paused', 'stopped')),
    changed_at  TIMESTAMPTZ NOT NULL,
    changed_by  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS agent_tool_blocks (
    agent       TEXT NOT NULL,
    tool        TEXT NOT NULL,
    tenant      TEXT,
    blocked_at  TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (agent, tool)
);

CREATE TABLE IF NOT EXISTS agent_runs (
    id             UUID PRIMARY KEY,
    tenant         TEXT,
    state          TEXT NOT NULL CHECK (state IN
                       ('queued', 'running', 'waiting_approval', 'paused', 'finished', 'failed',
                        'cancelled', 'delivered')),
    origin_kind    TEXT NOT NULL CHECK (origin_kind IN ('turn', 'typed', 'schedule')),
    session_id     TEXT,                -- meetings.id, by value
    turn_id        TEXT,                -- turns.id, by value
    request        TEXT NOT NULL,
    result         TEXT,
    current_agent  TEXT,
    error_code     TEXT,
    limit_hit      TEXT,
    tainted        BOOLEAN NOT NULL DEFAULT FALSE,
    private_read   BOOLEAN NOT NULL DEFAULT FALSE,
    model_calls    INTEGER NOT NULL DEFAULT 0,
    tool_calls     INTEGER NOT NULL DEFAULT 0,
    handoffs       INTEGER NOT NULL DEFAULT 0,
    tokens         BIGINT NOT NULL DEFAULT 0,
    created_at     TIMESTAMPTZ NOT NULL,
    started_at     TIMESTAMPTZ,
    finished_at    TIMESTAMPTZ,
    delivered_at   TIMESTAMPTZ
);

-- At most one run running (VOX-AGT-001 item 6), whatever the code above it does.
CREATE UNIQUE INDEX IF NOT EXISTS agent_runs_one_running
    ON agent_runs ((true)) WHERE state = 'running';
CREATE INDEX IF NOT EXISTS agent_runs_newest ON agent_runs (created_at DESC, id DESC);

-- A run that a person typed or a schedule started has no voice session, and its tool calls still
-- write their audit rows (they carry the run's id as task_id).
ALTER TABLE tool_calls ALTER COLUMN meeting_id DROP NOT NULL;
