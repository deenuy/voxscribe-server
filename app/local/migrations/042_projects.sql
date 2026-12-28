-- Projects as places to work in: instructions, context, sessions with Ask, and a memory of their own.
--
-- projects
--   instructions   the person's wishes for style and focus. Given to the writer of an answer, and to nothing else
--   pinned         comes first in the list
--   archived_at    out of the list, with everything in it kept. Nothing is learned in it
--   learns         VoxScribe may propose what to remember from a session that is over
-- project_sources  the files and links that are the project's context. A recording and an idea carry project_id themselves
-- ask_runs
--   project_id     the project the session belongs to; NULL outside projects. The sessions go with their project.
--                  `asked_of` holds 'project' when the answer was to look there and nowhere else
--   learned_at     when this question was read for the project's memory
-- reminders
--   project_id     the project it was set in
-- memory_items (032)
--   scope project  read only in that project's own sessions, never outside and never in another one
--   project_id     which one. No foreign key: the row stays as an empty tombstone when the project is gone
--   kind           for the scope project: fact, decision, preference, question
--   used_at        when an answer was last given it. What has been unused for longest is proposed for forgetting
--
--   words          of the content, as the search by words sees them. They were made again for every row of every search;
--                  a row that is emptied keeps none
--
-- The index for meaning and the one for words are now two each. A question is asked in one project, or outside all of
-- them, and one kind would otherwise walk through the items of the other.

ALTER TABLE projects ADD COLUMN IF NOT EXISTS instructions TEXT NOT NULL DEFAULT '';
ALTER TABLE projects ADD COLUMN IF NOT EXISTS pinned BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE projects ADD COLUMN IF NOT EXISTS archived_at TIMESTAMPTZ;
ALTER TABLE projects ADD COLUMN IF NOT EXISTS learns BOOLEAN NOT NULL DEFAULT TRUE;

CREATE TABLE IF NOT EXISTS project_sources (
    project_id   TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    source_id    TEXT NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
    added_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (project_id, source_id)
);
CREATE INDEX IF NOT EXISTS project_sources_source ON project_sources (source_id);

ALTER TABLE ask_runs ADD COLUMN IF NOT EXISTS project_id TEXT REFERENCES projects(id) ON DELETE CASCADE;
ALTER TABLE ask_runs ADD COLUMN IF NOT EXISTS learned_at TIMESTAMPTZ;
CREATE INDEX IF NOT EXISTS ask_runs_project ON ask_runs (project_id, created_at DESC) WHERE project_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS ask_runs_unread ON ask_runs (thread_id) WHERE project_id IS NOT NULL AND learned_at IS NULL;

ALTER TABLE reminders ADD COLUMN IF NOT EXISTS project_id TEXT REFERENCES projects(id) ON DELETE SET NULL;

ALTER TABLE memory_items ADD COLUMN IF NOT EXISTS project_id TEXT;
ALTER TABLE memory_items ADD COLUMN IF NOT EXISTS kind TEXT CHECK (kind IN ('fact', 'decision', 'preference', 'question'));
ALTER TABLE memory_items ADD COLUMN IF NOT EXISTS used_at TIMESTAMPTZ;
ALTER TABLE memory_items DROP CONSTRAINT IF EXISTS memory_items_scope_check;
ALTER TABLE memory_items ADD CONSTRAINT memory_items_scope_check
    CHECK (scope IN ('person', 'tenant', 'agent', 'shared', 'session', 'project'));
ALTER TABLE memory_items ADD CONSTRAINT memory_items_project_check CHECK ((scope = 'project') = (project_id IS NOT NULL));
CREATE INDEX IF NOT EXISTS memory_items_project ON memory_items (project_id, created_at DESC)
    WHERE scope = 'project' AND deleted_at IS NULL;
CREATE INDEX IF NOT EXISTS memory_items_outside ON memory_items (scope, created_at DESC) WHERE scope <> 'project' AND deleted_at IS NULL;
ALTER TABLE memory_items ADD COLUMN IF NOT EXISTS words TSVECTOR GENERATED ALWAYS AS (to_tsvector('english', coalesce(content, ''))) STORED;
DROP INDEX IF EXISTS memory_items_words;
CREATE INDEX IF NOT EXISTS memory_items_words ON memory_items USING GIN (words) WHERE scope <> 'project';
CREATE INDEX IF NOT EXISTS memory_items_project_words ON memory_items USING GIN (words) WHERE scope = 'project';
DROP INDEX IF EXISTS memory_items_embedding;
CREATE INDEX IF NOT EXISTS memory_items_embedding ON memory_items USING HNSW (embedding vector_cosine_ops) WHERE scope <> 'project';
CREATE INDEX IF NOT EXISTS memory_items_project_embedding ON memory_items USING HNSW (embedding vector_cosine_ops) WHERE scope = 'project';
