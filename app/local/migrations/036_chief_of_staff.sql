-- The chief of staff (VOX-AGT-014 to 018): what was promised, the briefs that were made, when to
-- make one, and whether scheduled work ran. Reached only through app/local/chief_of_staff/. What the
-- person said about their priorities, people and noise is not here: it is in shared memory (032).
--
--   commitments
--     direction      i_owe: the person owes it. owed_to_me: someone owes it to the person
--     what, person   the tenant's words; never in a log or an event
--     state          suggested (waits for the person's yes); open (the person has to act); waiting
--                    (someone else has to); done; dropped. A suggestion the person refused is dropped
--                    and its row stays, so that it is not suggested again
--     source_kind    turn or typed: the person's own words. recording: a task drafted from one,
--                    source_ref is tasks.id by value. mail and calendar: from the connectors
--     closed_by      person, or evidence: something the engine can check again. Today that is one
--                    thing, the task in source_ref being done. NULL while it is not closed
--     said_at        when it was last said aloud, for "mark that done"
--   briefs           one row per brief that was made; the newest are kept
--     body           lines, what was left out and which sources were missing, as the screen shows them
--     spoken         the short version
--     offered_at     when a conversation was told that it is ready
--     heard_at       when it was read aloud. What a brief says once is said until one was heard
--   chief_of_staff_settings   one row: the brief's time on this device's clock, off until turned on
--     last_day       the last day whose scheduled brief was taken in hand, so it is made once
--   scheduled_work   one row per piece of work that must run by itself: when it last ended well, and
--                    whether the person has been told that it did not

CREATE TABLE IF NOT EXISTS commitments (
    id           UUID PRIMARY KEY,
    tenant       TEXT,
    direction    TEXT NOT NULL CHECK (direction IN ('i_owe', 'owed_to_me')),
    what         TEXT NOT NULL,
    person       TEXT,
    due_on       DATE,
    state        TEXT NOT NULL CHECK (state IN ('suggested', 'open', 'waiting', 'done', 'dropped')),
    source_kind  TEXT NOT NULL CHECK (source_kind IN ('turn', 'typed', 'recording', 'mail', 'calendar')),
    source_ref   TEXT,
    created_at   TIMESTAMPTZ NOT NULL,
    closed_at    TIMESTAMPTZ,
    closed_by    TEXT CHECK (closed_by IN ('person', 'evidence')),
    said_at      TIMESTAMPTZ,
    CHECK ((state IN ('done', 'dropped')) = (closed_by IS NOT NULL))
);

CREATE UNIQUE INDEX IF NOT EXISTS commitments_source ON commitments (source_kind, source_ref)
    WHERE source_kind IN ('recording', 'mail', 'calendar');
CREATE UNIQUE INDEX IF NOT EXISTS commitments_same
    ON commitments (direction, lower(COALESCE(person, '')), lower(what))
    WHERE state IN ('open', 'waiting');

CREATE TABLE IF NOT EXISTS briefs (
    id          UUID PRIMARY KEY,
    tenant      TEXT,
    kind        TEXT NOT NULL CHECK (kind IN ('day', 'week')),
    origin      TEXT NOT NULL CHECK (origin IN ('schedule', 'request')),
    for_day     DATE NOT NULL,
    made_at     TIMESTAMPTZ NOT NULL,
    body        JSONB NOT NULL,
    spoken      TEXT NOT NULL,
    offered_at  TIMESTAMPTZ,
    heard_at    TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS briefs_newest ON briefs (kind, made_at DESC);

CREATE TABLE IF NOT EXISTS chief_of_staff_settings (
    id          SMALLINT PRIMARY KEY DEFAULT 1 CHECK (id = 1),
    tenant      TEXT,
    enabled     BOOLEAN NOT NULL DEFAULT FALSE,
    brief_time  TIME NOT NULL DEFAULT '07:00',
    place       TEXT,                       -- where to look up the weather
    last_day    DATE
);

CREATE TABLE IF NOT EXISTS scheduled_work (
    name        TEXT PRIMARY KEY,
    tenant      TEXT,
    ran_at      TIMESTAMPTZ,                -- when it last ended well
    failed_at   TIMESTAMPTZ,                -- when it last ended badly; NULL once it ends well
    told_at     TIMESTAMPTZ                 -- when the person was told; NULL once it ends well
);
