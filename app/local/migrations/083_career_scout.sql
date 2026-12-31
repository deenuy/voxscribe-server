-- Career Scout (app/local/ask/scout/): what it knows of its own. Only this agent reads and writes these rows, and none of them is part of
-- what Vox remembers about the person. Everything here is added.
--
-- career_profile     what it looks for, in versions. A change is a new row, and going back is one too, so nothing is ever lost
--   targets          {roles, fields, places, likes}: words
--   weights          how much each thing counts in the order, as a factor between 0.5 and 2 (learning.py)
--   source           begun, said (the person said it and confirmed it), edited, learned, rolled_back
--   why              one sentence for the person: what changed, and because of what
-- scout_feedback     what the person did with a find. features: how the find scored, so that a pattern can be seen
--   used_in          the version that a signal led to. Each signal counts for one change
-- company_watch      companies that had a role it brought, with the public board they use
-- source_stats       where finds come from: found, brought, saved
-- routine_owners     a routine that an agent looks after, and its conversation for it. The routine's own row stays as it was: without this
--                    row, or with the switch off, everything is as before

CREATE TABLE IF NOT EXISTS career_profile (
    version         INTEGER PRIMARY KEY,
    tenant          TEXT,
    targets         JSONB NOT NULL DEFAULT '{}',
    must_haves      TEXT[] NOT NULL DEFAULT '{}',
    dealbreakers    TEXT[] NOT NULL DEFAULT '{}',
    weights         JSONB NOT NULL DEFAULT '{}',
    source          TEXT NOT NULL CHECK (source IN ('begun', 'said', 'edited', 'learned', 'rolled_back')),
    why             TEXT NOT NULL DEFAULT '',
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS scout_feedback (
    id              BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    tenant          TEXT,
    item_key        TEXT NOT NULL,
    signal          TEXT NOT NULL CHECK (signal IN ('save', 'skip', 'applied', 'more_like_this')),
    reason          TEXT NOT NULL DEFAULT '',
    features        JSONB NOT NULL DEFAULT '{}',
    used_in         INTEGER,
    at              TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (item_key, signal)
);

CREATE TABLE IF NOT EXISTS company_watch (
    company         TEXT PRIMARY KEY,
    tenant          TEXT,
    ats             TEXT NOT NULL DEFAULT '',
    board_url       TEXT NOT NULL DEFAULT '',
    notes           TEXT NOT NULL DEFAULT '',
    last_checked    TIMESTAMPTZ,
    yield           INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS source_stats (
    source          TEXT PRIMARY KEY,
    tenant          TEXT,
    found           INTEGER NOT NULL DEFAULT 0,
    kept            INTEGER NOT NULL DEFAULT 0,
    saved           INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS routine_owners (
    routine_id      UUID PRIMARY KEY REFERENCES routines (id) ON DELETE CASCADE,
    tenant          TEXT,
    agent           TEXT NOT NULL,
    thread_id       UUID NOT NULL,
    since           TIMESTAMPTZ NOT NULL DEFAULT now()
);
