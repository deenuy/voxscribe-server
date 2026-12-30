-- A warm word from Vox about once an hour (VOX-RPL-018). Tables are only added.
--   checkin_settings   whether, how often, between which hours, by voice or not, until when it is put off, and when the next is due.
--                      `next_due_at` is kept so that a restart makes no second one. `slowed_on`: two went unanswered in a row that day, and
--                      the rest of it they come half as often. `strained_on`: the person said that day that they were under strain
--   checkins           each one that was made: Vox's own words, in which manner, and what became of it. The person's answer is one of three
--                      buttons, kept as a code. `shown_by` is the one device that showed it,
--                      and `spoken_at` when its words were given to be said aloud, which happens once
CREATE TABLE IF NOT EXISTS checkin_settings (
    only_row      BOOLEAN PRIMARY KEY DEFAULT TRUE CHECK (only_row),
    enabled       BOOLEAN NOT NULL DEFAULT FALSE,
    interval_min  INTEGER NOT NULL DEFAULT 60 CHECK (interval_min BETWEEN 20 AND 480),
    from_hour     INTEGER NOT NULL DEFAULT 9 CHECK (from_hour BETWEEN 0 AND 23),
    to_hour       INTEGER NOT NULL DEFAULT 21 CHECK (to_hour BETWEEN 1 AND 24),
    spoken        BOOLEAN NOT NULL DEFAULT FALSE,
    snoozed_until TIMESTAMPTZ,
    next_due_at   TIMESTAMPTZ,
    slowed_on     DATE,
    strained_on   DATE
);

CREATE TABLE IF NOT EXISTS checkins (
    id         UUID PRIMARY KEY,
    made_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    text       TEXT NOT NULL,
    style      TEXT NOT NULL,
    state      TEXT NOT NULL DEFAULT 'made' CHECK (state IN ('made', 'shown', 'replied', 'snoozed', 'ignored', 'blocked')),
    reply      TEXT NOT NULL DEFAULT '' CHECK (reply IN ('', 'good', 'help', 'later')),
    shown_by   TEXT NOT NULL DEFAULT '',
    spoken_at  TIMESTAMPTZ,
    settled_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS checkins_made ON checkins (made_at DESC);
