-- "Vox noticed ...": proposals to remember something the person stated in Ask, outside projects.
--
-- A proposal is an ordinary row of memory_items (032): scope person, state quarantined, source_kind session, source_ref the
-- conversation. Every reader asks for state active, so nothing uses one before the person's yes.
--
-- memory_settings   one row at most. No row, as after an erase, means off
--   learns          the person turned it on
--   learns_since    when. A question from before it is never read, also when it was off in between
-- memory_declined   what the person said no to, so that it is not proposed again. A digest and never the words
--   digest          SHA-256 of the telling words, whatever their order (app/local/memory_store/noticed.py)
-- ask_runs (041, 042)
--   learned_at      is now also set when a question outside projects was read

CREATE TABLE IF NOT EXISTS memory_settings (
    only_row      BOOLEAN PRIMARY KEY DEFAULT TRUE CHECK (only_row),
    learns        BOOLEAN NOT NULL DEFAULT FALSE,
    learns_since  TIMESTAMPTZ,
    CHECK (NOT learns OR learns_since IS NOT NULL)
);

CREATE TABLE IF NOT EXISTS memory_declined (
    digest  TEXT PRIMARY KEY,
    at      TIMESTAMPTZ NOT NULL
);

CREATE INDEX IF NOT EXISTS ask_runs_unread_outside ON ask_runs (thread_id, created_at) WHERE project_id IS NULL AND learned_at IS NULL;
