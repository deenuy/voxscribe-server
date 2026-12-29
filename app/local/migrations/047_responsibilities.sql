-- What the assistant has agreed to do and goes on with by itself (VOX-RSP, VOX-WCH). Reached only through
-- app/local/responsibilities/. The first kind is a watch of the news.
--
--   responsibilities            what was agreed, apart from the conversation it was agreed in
--     words                     what the person said. Never in a log or an event
--     subject, role, event      whom it is about, and the kind of event (responsibilities/events.py); event_words: the person's own
--                               words for an event that is none of the known kinds
--     state                     proposed, active, paused, failing (no source worked lately; it goes on trying), done, cancelled
--     every_s                   how often it is looked, in seconds; until_at: the day it ends on, if the person named one
--     wakes                     the person allowed a sound in the quiet hours for this one
--     feed                      an address of the company's own news that the person gave: a source of record
--     next_look                 the number of the next look; next_look_at: when it is due, to be shown; good_at: the last look in which a source answered
--     asked_at                  when it was last asked whether to go on after a month without a sign
--     ended_by                  event, date or person
--   responsibility_states       every change of state, when, and who caused it. No row is changed or removed on a change
--   responsibility_attempts     one row for each look, by its number: when it was due, what came of it (a code), how many were found
--                               and told, and in how many seconds the next one was wanted (NULL: never). A look that is asked for
--                               twice finds its row and gives the same answer
--   responsibility_sources      how each place that is looked at does for this watch. good_at is NULL until its baseline is kept
--   responsibility_findings     each text about the subject and the event, by the digest of its address, and what became of it
--     kind                      what it is: happened, announced, rumour, denied; why it is no sign: opinion, old, other;
--                               or unchecked: no model was there to judge it, or it named no sentence that is in the text
--     fate                      told; already: from before the watch began, and told as that; or why it was not told: before,
--                               repeats, not_a_sign, ended
--     rests_on                  the sentence in the text that the judgement rests on
--   watch_alarms                when to call which look next. Only the timing uses it (responsibilities/timing.py). It can be lost and
--                               is made again from the rows above

CREATE TABLE IF NOT EXISTS responsibilities (
    id            UUID PRIMARY KEY,
    tenant        TEXT,
    kind          TEXT NOT NULL CHECK (kind IN ('watching')),
    words         TEXT NOT NULL,
    subject       TEXT NOT NULL,
    role          TEXT,
    event         TEXT NOT NULL,
    event_words   TEXT,
    state         TEXT NOT NULL CHECK (state IN ('proposed', 'active', 'paused', 'failing', 'done', 'cancelled')),
    every_s       INTEGER NOT NULL CHECK (every_s > 0),
    until_at      TIMESTAMPTZ,
    wakes         BOOLEAN NOT NULL DEFAULT FALSE,
    feed          TEXT,
    created_at    TIMESTAMPTZ NOT NULL,
    next_look     INTEGER NOT NULL DEFAULT 1,
    next_look_at  TIMESTAMPTZ,
    good_at       TIMESTAMPTZ,
    asked_at      TIMESTAMPTZ,
    changed_at    TIMESTAMPTZ NOT NULL,
    ended_at      TIMESTAMPTZ,
    ended_by      TEXT CHECK (ended_by IN ('event', 'date', 'person')),
    CHECK ((state IN ('done', 'cancelled')) = (ended_at IS NOT NULL))
);
-- The same request twice is one responsibility.
CREATE UNIQUE INDEX IF NOT EXISTS responsibilities_once ON responsibilities (lower(subject), COALESCE(role, ''), event, COALESCE(lower(event_words), ''))
    WHERE state IN ('active', 'paused', 'failing');

CREATE TABLE IF NOT EXISTS responsibility_states (
    id                 BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    tenant             TEXT,
    responsibility_id  UUID NOT NULL REFERENCES responsibilities (id) ON DELETE CASCADE,
    state              TEXT NOT NULL,
    caused_by          TEXT NOT NULL CHECK (caused_by IN ('person', 'engine')),
    reason             TEXT,
    at                 TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS responsibility_states_of ON responsibility_states (responsibility_id, at);

CREATE TABLE IF NOT EXISTS responsibility_attempts (
    id                 UUID PRIMARY KEY,
    tenant             TEXT,
    responsibility_id  UUID NOT NULL REFERENCES responsibilities (id) ON DELETE CASCADE,
    number             INTEGER NOT NULL,
    due_at             TIMESTAMPTZ NOT NULL,
    started_at         TIMESTAMPTZ NOT NULL,
    ended_at           TIMESTAMPTZ NOT NULL,
    outcome            TEXT NOT NULL CHECK (outcome IN ('looked', 'no_source', 'network_off')),
    found              INTEGER NOT NULL DEFAULT 0,
    told               INTEGER NOT NULL DEFAULT 0,
    again_s            INTEGER,
    UNIQUE (responsibility_id, number)
);
CREATE INDEX IF NOT EXISTS responsibility_attempts_of ON responsibility_attempts (responsibility_id, ended_at DESC);

CREATE TABLE IF NOT EXISTS responsibility_sources (
    responsibility_id  UUID NOT NULL REFERENCES responsibilities (id) ON DELETE CASCADE,
    source             TEXT NOT NULL,
    tenant             TEXT,
    tried_at           TIMESTAMPTZ,
    good_at            TIMESTAMPTZ,
    next_at            TIMESTAMPTZ,
    failures           INTEGER NOT NULL DEFAULT 0,
    error              TEXT,
    PRIMARY KEY (responsibility_id, source)
);

CREATE TABLE IF NOT EXISTS responsibility_findings (
    id                 UUID PRIMARY KEY,
    tenant             TEXT,
    responsibility_id  UUID NOT NULL REFERENCES responsibilities (id) ON DELETE CASCADE,
    key                TEXT NOT NULL,
    source             TEXT NOT NULL,
    publisher          TEXT NOT NULL,
    title              TEXT NOT NULL,
    url                TEXT NOT NULL,
    published_at       TIMESTAMPTZ,
    found_at           TIMESTAMPTZ NOT NULL,
    record             BOOLEAN NOT NULL DEFAULT FALSE,
    kind               TEXT NOT NULL CHECK (kind IN ('happened', 'announced', 'rumour', 'denied', 'opinion', 'old', 'other', 'unchecked')),
    rests_on           TEXT,
    fate               TEXT NOT NULL CHECK (fate IN ('told', 'already', 'before', 'repeats', 'not_a_sign', 'ended')),
    UNIQUE (responsibility_id, key)
);

CREATE TABLE IF NOT EXISTS watch_alarms (
    ref          UUID PRIMARY KEY,
    tenant       TEXT,
    number       INTEGER NOT NULL,
    due_at       TIMESTAMPTZ NOT NULL,
    lease_until  TIMESTAMPTZ,
    lease_by     UUID,
    failures     INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS watch_alarms_due ON watch_alarms (due_at);

ALTER TABLE notifications DROP CONSTRAINT IF EXISTS notifications_kind_check;
ALTER TABLE notifications ADD CONSTRAINT notifications_kind_check
    CHECK (kind IN ('reminder', 'timer', 'brief', 'interview', 'appointment', 'watch'));
