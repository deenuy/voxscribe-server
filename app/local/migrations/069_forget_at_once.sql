-- Forgetting takes effect at once (docs/tools/memory.md). Tables and columns are only added.
--   memory_state     the epoch: one higher with every forgetting, in the same transaction. What was built from memory at an older one is not used
--   memory_lineage   which turn an item came from (source), which reply had it in its instructions (used_in), which one says it (mentions).
--                    `turn_id` is the row of ask_runs or the turn of a spoken conversation. Identifiers only
--   forget_log       what one forgetting took: identifiers and no word. "Delete it from my history too" finds the turns here
--   left_out         (068, here also for spoken turns) nothing is ever read from this turn again, to answer or to learn. It stays in the history
--   answer_left_out  only the answer: it was made with a forgotten item in its instructions, and the person's own words were not
--   ask_runs.turn_id the spoken turn that this row is
--   memory_jobs.epoch  the epoch at which the work was asked for
CREATE TABLE IF NOT EXISTS memory_state (
    owner_id TEXT PRIMARY KEY,
    epoch    BIGINT NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS memory_lineage (
    item_id  UUID NOT NULL,
    turn_id  TEXT NOT NULL,
    relation TEXT NOT NULL CHECK (relation IN ('source', 'used_in', 'mentions')),
    at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (item_id, turn_id, relation)
);
CREATE TABLE IF NOT EXISTS forget_log (
    id       UUID PRIMARY KEY,
    epoch    BIGINT NOT NULL,
    item_ids UUID[] NOT NULL DEFAULT '{}',
    turn_ids TEXT[] NOT NULL DEFAULT '{}',
    at       TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS forget_log_at ON forget_log (at DESC);
ALTER TABLE ask_runs ADD COLUMN IF NOT EXISTS turn_id TEXT;
CREATE INDEX IF NOT EXISTS ask_runs_turn ON ask_runs (turn_id) WHERE turn_id IS NOT NULL;
ALTER TABLE ask_runs ADD COLUMN IF NOT EXISTS answer_left_out BOOLEAN NOT NULL DEFAULT false;
ALTER TABLE turns ADD COLUMN IF NOT EXISTS left_out BOOLEAN NOT NULL DEFAULT false;
ALTER TABLE memory_jobs ADD COLUMN IF NOT EXISTS epoch BIGINT NOT NULL DEFAULT 0;
