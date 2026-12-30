-- Routines that research (VOX-GOL-005): several searches and job boards, each find opened and checked, a result in a fixed form,
-- and where it is told. Everything here is added. A routine from before is of the kind 'web' and works as it did.
--
-- routines, added:
--   kind             web: one answer of Ask from its searches. research: app/local/ask/routines/research.py
--   sources          where it looks: web, ashby, greenhouse, lever, or one board as "greenhouse:name"
--   template         the form of the result, with places such as {title} and {url}. Empty: the usual form
--   delivery         {chat, voice_prompt, notification, briefing, spoken_name, item_word}
--   budget           {max_minutes, max_fetches}
-- routine_runs, added:
--   attempts         how often this time was begun. The third is the last
--   error            why it did not work, as a code. Never a word of a page
--   summary          the result as it was written. NULL: nothing was told
--   counts           what was looked at, left out and checked, as numbers
--   seen_at          the person opened it, anywhere
--   manual           the person asked for this time. It is no part of the rhythm
--   failure_told     its failure was told, once
--   prompt_asked_at, prompt_tries, prompted_at     the spoken question: asked of a voice client, how often, and given
-- routine_items      what one time found: the address that was checked in that run, and what the page itself said
-- routine_seen       is as it was (migration 048): the digest of each address that was told, so that none comes twice

ALTER TABLE routines ADD COLUMN IF NOT EXISTS kind TEXT NOT NULL DEFAULT 'web';
ALTER TABLE routines ADD COLUMN IF NOT EXISTS sources TEXT[] NOT NULL DEFAULT '{}';
ALTER TABLE routines ADD COLUMN IF NOT EXISTS template TEXT NOT NULL DEFAULT '';
ALTER TABLE routines ADD COLUMN IF NOT EXISTS max_items SMALLINT NOT NULL DEFAULT 5;
ALTER TABLE routines ADD COLUMN IF NOT EXISTS dedupe BOOLEAN NOT NULL DEFAULT true;
ALTER TABLE routines ADD COLUMN IF NOT EXISTS quiet_if_empty BOOLEAN NOT NULL DEFAULT true;
ALTER TABLE routines ADD COLUMN IF NOT EXISTS delivery JSONB NOT NULL DEFAULT '{}';
ALTER TABLE routines ADD COLUMN IF NOT EXISTS budget JSONB NOT NULL DEFAULT '{}';

ALTER TABLE routine_runs ADD COLUMN IF NOT EXISTS attempts INTEGER NOT NULL DEFAULT 0;
ALTER TABLE routine_runs ADD COLUMN IF NOT EXISTS error TEXT;
ALTER TABLE routine_runs ADD COLUMN IF NOT EXISTS summary TEXT;
ALTER TABLE routine_runs ADD COLUMN IF NOT EXISTS counts JSONB NOT NULL DEFAULT '{}';
ALTER TABLE routine_runs ADD COLUMN IF NOT EXISTS seen_at TIMESTAMPTZ;
ALTER TABLE routine_runs ADD COLUMN IF NOT EXISTS manual BOOLEAN NOT NULL DEFAULT false;
ALTER TABLE routine_runs ADD COLUMN IF NOT EXISTS failure_told BOOLEAN NOT NULL DEFAULT false;
ALTER TABLE routine_runs ADD COLUMN IF NOT EXISTS prompt_asked_at TIMESTAMPTZ;
ALTER TABLE routine_runs ADD COLUMN IF NOT EXISTS prompt_tries SMALLINT NOT NULL DEFAULT 0;
ALTER TABLE routine_runs ADD COLUMN IF NOT EXISTS prompted_at TIMESTAMPTZ;

CREATE TABLE IF NOT EXISTS routine_items (
    id            UUID PRIMARY KEY,
    tenant        TEXT,
    run_id        UUID NOT NULL REFERENCES routine_runs (id) ON DELETE CASCADE,
    routine_id    UUID NOT NULL REFERENCES routines (id) ON DELETE CASCADE,
    position      SMALLINT NOT NULL,
    dedupe_key    TEXT NOT NULL,
    title         TEXT NOT NULL,
    url           TEXT NOT NULL,
    fields        JSONB NOT NULL DEFAULT '{}',
    verified_at   TIMESTAMPTZ NOT NULL,
    UNIQUE (run_id, dedupe_key)
);
CREATE INDEX IF NOT EXISTS routine_items_of ON routine_items (routine_id, run_id);
