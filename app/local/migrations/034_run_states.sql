-- The working state of a run (VOX-AGT-009): what it needs to go on after a pause, an approval or a
-- restart. One row per run, replaced after every step (app/local/agents/saved.py).
--
--   state      the engine's own record as plain JSON (app/local/agents/state.py). It holds the
--              tenant's words: the task, what a tool returned, a role's answer. It is read only to go
--              on with the run, never searched, and never in a log or an event
--   saved_at   when the step ended
--
-- Removed seven days after the run ended.

CREATE TABLE IF NOT EXISTS run_states (
    run_id    UUID PRIMARY KEY REFERENCES agent_runs(id),
    tenant    TEXT,
    state     JSONB NOT NULL,
    saved_at  TIMESTAMPTZ NOT NULL
);
