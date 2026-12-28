-- Proposals (VOX-AGT-006): a write, or text that would leave the device, that waits for a person's
-- yes. The yes is bound to args_digest: only a call with the same tool, record version and digest
-- may use it, once.
--
--   tool_version      the tool record's hash when it was proposed; a changed record voids it
--   args              the validated arguments, the tenant's data; never logged, never in an event
--   read_back         what the person was shown, filled only from args
--   state             waiting, then approved, declined, expired or void; approved, then executed
--                     (or void, when the tool was withdrawn before it ran). A proposal the reviewer
--                     blocked is stored void and never offered
--   decided_by        app, turn or engine
--   used_at           when the approval was taken for its one execution
--   tool_call_id      tool_calls.id of that execution, by value

CREATE TABLE IF NOT EXISTS proposals (
    id                UUID PRIMARY KEY,
    tenant            TEXT,
    run_id            UUID NOT NULL REFERENCES agent_runs(id),
    agent             TEXT NOT NULL,
    tool              TEXT NOT NULL,
    tool_version      TEXT NOT NULL,
    side_effect       TEXT NOT NULL,
    confirm           TEXT NOT NULL,
    args              JSONB NOT NULL,
    args_digest       TEXT NOT NULL,
    read_back         TEXT NOT NULL,
    state             TEXT NOT NULL CHECK (state IN
                          ('waiting', 'approved', 'declined', 'expired', 'executed', 'void')),
    reviewer_verdict  TEXT NOT NULL CHECK (reviewer_verdict IN ('passed', 'blocked')),
    reviewer_note     TEXT,
    tainted           BOOLEAN NOT NULL DEFAULT FALSE,
    created_at        TIMESTAMPTZ NOT NULL,
    expires_at        TIMESTAMPTZ NOT NULL,
    decided_at        TIMESTAMPTZ,
    decided_by        TEXT,
    used_at           TIMESTAMPTZ,
    tool_call_id      TEXT
);

CREATE INDEX IF NOT EXISTS proposals_run ON proposals (run_id);
CREATE INDEX IF NOT EXISTS proposals_waiting ON proposals (expires_at) WHERE state = 'waiting';
