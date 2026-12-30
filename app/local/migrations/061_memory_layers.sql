-- One memory behind voice and writing (VOX-AGT-024). Tables and columns are only added.
--   core_profile                    the one text about the person that every answer is given, as it was last made: its version, and the
--                                   remembered items it rests on. The engine holds it ready; this row is what the Memory screen shows
--   memory_jobs                     work that memory owes after a turn or a conversation, kept so that a restart loses none of it. One row
--                                   for one piece of work: `dedupe_key` keeps a second request for the same from being a second row
--   memory_settings.saves_itself    with learning on: what Vox noticed is kept without the person's yes. Off until they turn it on
--   memory_settings.retention_days  after how many days what Vox learned by itself is removed; NULL is never
--   ask_runs.interrupted            the person spoke into this answer, and the row holds only what they heard of it
CREATE TABLE IF NOT EXISTS core_profile (
    only_row  BOOLEAN PRIMARY KEY DEFAULT TRUE CHECK (only_row),
    version   BIGINT NOT NULL DEFAULT 0,
    text      TEXT NOT NULL DEFAULT '',
    item_ids  UUID[] NOT NULL DEFAULT '{}',
    built_at  TIMESTAMPTZ
);
CREATE TABLE IF NOT EXISTS memory_jobs (
    id          BIGSERIAL PRIMARY KEY,
    type        TEXT NOT NULL CHECK (type IN ('extract', 'summarize', 'rebuild_profile', 'purge')),
    payload     JSONB NOT NULL DEFAULT '{}',
    status      TEXT NOT NULL DEFAULT 'waiting' CHECK (status IN ('waiting', 'running', 'failed')),
    attempts    INTEGER NOT NULL DEFAULT 0,
    run_after   TIMESTAMPTZ NOT NULL DEFAULT now(),
    dedupe_key  TEXT UNIQUE,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS memory_jobs_due ON memory_jobs (run_after) WHERE status = 'waiting';
ALTER TABLE memory_settings ADD COLUMN IF NOT EXISTS saves_itself BOOLEAN NOT NULL DEFAULT false;
ALTER TABLE memory_settings ADD COLUMN IF NOT EXISTS retention_days INTEGER CHECK (retention_days IS NULL OR retention_days > 0);
ALTER TABLE ask_runs ADD COLUMN IF NOT EXISTS interrupted BOOLEAN NOT NULL DEFAULT false;
