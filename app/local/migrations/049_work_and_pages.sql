-- Long work that Vox does beside a conversation, and the pages that come out of it (VOX-WRK). Personal product only.
--
-- works        one piece of work: a report, requirements with a prototype, a build plan, a launch kit
--   request    what the person asked for;  about: what they said about themselves for it, in their own words. Neither leaves this machine
--   begun_by   the row of Ask that it was begun with;  source: the page and the choice on it that it goes on from
--   answer     the choice of a person that it goes on with
--   state      asking: it waits for a choice of the person, for as long as that takes
--   steps      what the person sees of it: [{text, state, ms}];  notes: quick updates in sentences
-- pages        what came of it. `blocks` is made by code from checked fields, and is drawn by the app: there is never HTML in it
--   data       the fields that later work goes on from, such as the ideas of a report
--   sources    [{n, title, url, site, opened, excerpt}]

CREATE TABLE IF NOT EXISTS works (
    id          UUID PRIMARY KEY,
    tenant      TEXT,
    thread_id   UUID NOT NULL,
    begun_by    UUID,
    kind        TEXT NOT NULL,
    title       TEXT NOT NULL,
    request     TEXT NOT NULL,
    about       TEXT NOT NULL DEFAULT '',
    source      JSONB NOT NULL DEFAULT '{}',
    state       TEXT NOT NULL DEFAULT 'waiting' CHECK (state IN ('waiting', 'running', 'asking', 'done', 'failed', 'stopped')),
    doing       TEXT NOT NULL DEFAULT '',
    steps       JSONB NOT NULL DEFAULT '[]',
    notes       TEXT[] NOT NULL DEFAULT '{}',
    answer      JSONB,
    reason      TEXT,
    tries       INTEGER NOT NULL DEFAULT 0,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    started_at  TIMESTAMPTZ,
    ended_at    TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS works_of_thread ON works (thread_id, created_at DESC);
CREATE INDEX IF NOT EXISTS works_open ON works (created_at) WHERE state IN ('waiting', 'running');

CREATE TABLE IF NOT EXISTS pages (
    id          UUID PRIMARY KEY,
    tenant      TEXT,
    work_id     UUID REFERENCES works (id) ON DELETE SET NULL,
    thread_id   UUID NOT NULL,
    kind        TEXT NOT NULL,
    title       TEXT NOT NULL,
    summary     TEXT NOT NULL DEFAULT '',
    blocks      JSONB NOT NULL,
    sources     JSONB NOT NULL DEFAULT '[]',
    checks      JSONB NOT NULL DEFAULT '{}',
    data        JSONB NOT NULL DEFAULT '{}',
    related     UUID[] NOT NULL DEFAULT '{}',
    pinned      BOOLEAN NOT NULL DEFAULT false,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS pages_newest ON pages (pinned DESC, created_at DESC);
CREATE INDEX IF NOT EXISTS pages_of_work ON pages (work_id);

ALTER TABLE ask_runs ADD COLUMN IF NOT EXISTS work_id UUID REFERENCES works (id) ON DELETE SET NULL;
ALTER TABLE ask_runs ADD COLUMN IF NOT EXISTS page_ids UUID[] NOT NULL DEFAULT '{}';

ALTER TABLE notifications DROP CONSTRAINT IF EXISTS notifications_kind_check;
ALTER TABLE notifications ADD CONSTRAINT notifications_kind_check
    CHECK (kind IN ('reminder', 'timer', 'brief', 'interview', 'appointment', 'watch', 'routine', 'work'));

-- evidence     a fact of the web that a work found and compared with its source, kept so that later work does not look it up again while it
--              is fresh. `subject` is a market ("dataops"). Nothing about the person
CREATE TABLE IF NOT EXISTS evidence (
    id          BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    tenant      TEXT,
    subject     TEXT NOT NULL,
    type        TEXT NOT NULL,
    text        TEXT NOT NULL,
    fields      JSONB NOT NULL DEFAULT '{}',
    as_of       DATE NOT NULL,
    sources     JSONB NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (subject, type, text)
);

-- work_checkpoints, work_writes    the state of a work's graph after each step (graph_library.py Checkpoints), so that a restart or a choice days later goes on
--              where it was. The last few only, and gone when the work is done
CREATE TABLE IF NOT EXISTS work_checkpoints (
    work_id     UUID NOT NULL REFERENCES works (id) ON DELETE CASCADE,
    ns          TEXT NOT NULL,
    id          TEXT NOT NULL,
    parent      TEXT,
    kind        TEXT NOT NULL,
    body        BYTEA NOT NULL,
    metadata    JSONB NOT NULL,
    PRIMARY KEY (work_id, ns, id)
);
CREATE TABLE IF NOT EXISTS work_writes (
    work_id     UUID NOT NULL REFERENCES works (id) ON DELETE CASCADE,
    ns          TEXT NOT NULL,
    checkpoint  TEXT NOT NULL,
    task        TEXT NOT NULL,
    idx         INTEGER NOT NULL,
    channel     TEXT NOT NULL,
    kind        TEXT NOT NULL,
    body        BYTEA NOT NULL,
    PRIMARY KEY (work_id, ns, checkpoint, task, idx)
);
