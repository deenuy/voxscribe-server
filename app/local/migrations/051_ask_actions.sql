-- What Vox would do after a yes, and what became of it (VOX-ANS-005): one row for each action card of Ask.
--   args     what will be done, as it was checked. The card sends its id and a yes, and never what to do
--   state    waiting -> doing -> done | failed | unsure;  waiting -> cancelled | expired. Only one press takes it out of `waiting`
--   line     what the person is told of the outcome
CREATE TABLE IF NOT EXISTS ask_actions (
    id          UUID PRIMARY KEY,
    run_id      UUID NOT NULL REFERENCES ask_runs (id) ON DELETE CASCADE,
    tool        TEXT NOT NULL,
    args        JSONB NOT NULL,
    state       TEXT NOT NULL DEFAULT 'waiting' CHECK (state IN ('waiting', 'doing', 'done', 'failed', 'unsure', 'cancelled', 'expired')),
    line        TEXT,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    decided_at  TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS ask_actions_run ON ask_actions (run_id);
