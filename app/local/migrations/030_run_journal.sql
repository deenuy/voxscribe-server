-- The run journal (VOX-AGT-008): what a run did, one record per step, append-only.
--
--   seq            1, 2, 3, ... within the run
--   ref_kind       what ref_id names: tool_call, proposal, memory_event, gate_record, run
--   input_digest   SHA-256 of the run id, a newline and the text, with its length beside it; a
--                  proposal's is the digest of its arguments. No text of any kind is in a record
--   outcome        a short code
--   prev_digest    the digest of the record before; empty for the first
--   digest         SHA-256 over every other column but tenant (app/local/agents/records.py), so a
--                  changed record, or one taken out of the middle, breaks the chain at that place

CREATE TABLE IF NOT EXISTS run_journal (
    run_id          UUID NOT NULL REFERENCES agent_runs(id),
    seq             INTEGER NOT NULL CHECK (seq >= 1),
    tenant          TEXT,
    kind            TEXT NOT NULL CHECK (kind IN
                        ('start', 'handoff', 'model_call', 'tool_call', 'memory', 'proposal',
                         'decision', 'review', 'budget_stop', 'delivery', 'state', 'end')),
    agent           TEXT,
    ref_kind        TEXT,
    ref_id          TEXT,
    input_digest    TEXT,
    input_chars     INTEGER,
    output_digest   TEXT,
    output_chars    INTEGER,
    model           TEXT,
    tokens_in       INTEGER,
    tokens_out      INTEGER,
    duration_ms     INTEGER,
    outcome         TEXT,
    policy_version  TEXT,
    prev_digest     TEXT NOT NULL,
    digest          TEXT NOT NULL,
    at              TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (run_id, seq)
);

CREATE INDEX IF NOT EXISTS run_journal_at ON run_journal (at);

-- Append-only, by the same door as the gate ledger (migration 021): DELETE and TRUNCATE pass only
-- inside the erase transaction (app/local/routers/data.py), UPDATE never.
CREATE OR REPLACE FUNCTION run_journal_append_only() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP IN ('DELETE', 'TRUNCATE')
       AND current_setting('voxscribe.erase_tenant_data', true) = 'on' THEN
        RETURN OLD;
    END IF;
    RAISE EXCEPTION 'run_journal is append-only: % refused', TG_OP
        USING ERRCODE = 'restrict_violation';
END;
$$;

CREATE TRIGGER run_journal_no_change
    BEFORE UPDATE OR DELETE ON run_journal
    FOR EACH ROW EXECUTE FUNCTION run_journal_append_only();

CREATE TRIGGER run_journal_no_truncate
    BEFORE TRUNCATE ON run_journal
    FOR EACH STATEMENT EXECUTE FUNCTION run_journal_append_only();
