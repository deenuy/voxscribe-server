-- What the assistant tells by itself, and the calendar entries it looks ahead to (VOX-NTF, VOX-SCH-003, VOX-JDG).
-- Reached only through app/local/outbox/ and app/local/occasions/.
--
--   notifications          the outbox: nothing is told unasked that is not a row here first
--     key                  names the occasion ("reminder:<id>", "brief:<day>", "interview:<entry>:<start>"). It is unique, so
--                          the same thing cannot be told as two things, whoever writes it and however often
--     ref                  the record it is about
--     text                 the words for a screen, as the response gate passed them; NULL when it has none, when the gate
--                          refused them, or 30 days later. Never in a log or an event
--     state                open: nobody has it yet. taken: one worker has it, until lease_until. told: it was said to its
--                          end, or the system showed it. seen: the person opened or answered it. withdrawn: there is
--                          nothing to tell any more. missed: until_at passed and nobody got it
--     about_at             the time it is about; until_at: until when it is worth telling
--     next_at              not to be tried before
--     attempts             how often it was taken in hand
--   notification_tries     one row for each try on one channel, and what came back
--     channel              voice, banner, list (the app's own) or phone (nothing sends there yet)
--     state                asked: the channel was told of it. given: the words are out, and nothing came back yet.
--                          accepted, shown, said, seen: what a receipt says, and no more. refused, failed: it was not told
--                          there. unknown: the words were out and no receipt came; it is never said again
--     reason               a code
--   occasions              calendar entries that may be worth a word. The entry's title is not here: it is read again when
--                          it is said
--     entry, starts_at     a digest of the entry's identifier, and when it begins; together they are one occasion
--     series               the same for the entry and its repetitions
--     kind, sure, rule     what the rules made of it, how certain, and which rule
--     state                found, asked (is it an interview?), due, told, closed, withdrawn, missed
--     tell                 false: the person said not to
--     step, step_at        where the short talk about it is, and since when
--     again_at             the person asked to be reminded once more then; again: how many times that was
--     told_start           the start it was told with: only a move of 15 minutes or more is told again
--   occasion_answers       what the person said about an entry and its repetitions
--   proactive_settings     one row: how long before, in minutes (NULL: not at all), which calendars hold interviews, and
--                          whether the microphone may listen for an answer without the wake phrase

CREATE TABLE IF NOT EXISTS notifications (
    id           UUID PRIMARY KEY,
    tenant       TEXT,
    key          TEXT NOT NULL UNIQUE,
    kind         TEXT NOT NULL CHECK (kind IN ('reminder', 'timer', 'brief', 'interview', 'appointment')),
    ref          TEXT NOT NULL,
    text         TEXT,
    state        TEXT NOT NULL DEFAULT 'open'
                 CHECK (state IN ('open', 'taken', 'told', 'seen', 'withdrawn', 'missed')),
    about_at     TIMESTAMPTZ NOT NULL,
    until_at     TIMESTAMPTZ NOT NULL,
    next_at      TIMESTAMPTZ,
    lease_until  TIMESTAMPTZ,
    attempts     SMALLINT NOT NULL DEFAULT 0,
    created_at   TIMESTAMPTZ NOT NULL,
    told_at      TIMESTAMPTZ,
    seen_at      TIMESTAMPTZ,
    CHECK ((state = 'taken') = (lease_until IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS notifications_waiting ON notifications (until_at) WHERE state IN ('open', 'taken');
CREATE INDEX IF NOT EXISTS notifications_newest ON notifications (created_at DESC);
CREATE INDEX IF NOT EXISTS notifications_ref ON notifications (kind, ref);

CREATE TABLE IF NOT EXISTS notification_tries (
    id               UUID PRIMARY KEY,
    tenant           TEXT,
    notification_id  UUID NOT NULL REFERENCES notifications (id) ON DELETE CASCADE,
    channel          TEXT NOT NULL CHECK (channel IN ('voice', 'banner', 'list', 'phone')),
    state            TEXT NOT NULL CHECK (state IN ('asked', 'given', 'accepted', 'shown', 'said', 'seen', 'refused',
                                                    'failed', 'unknown')),
    reason           TEXT,
    began_at         TIMESTAMPTZ NOT NULL,
    ended_at         TIMESTAMPTZ
);
-- One try a channel, unless the one before is known not to have told it.
CREATE UNIQUE INDEX IF NOT EXISTS notification_tries_once ON notification_tries (notification_id, channel)
    WHERE state NOT IN ('refused', 'failed');

CREATE TABLE IF NOT EXISTS occasions (
    id          UUID PRIMARY KEY,
    tenant      TEXT,
    entry       TEXT NOT NULL,
    series      TEXT NOT NULL,
    starts_at   TIMESTAMPTZ NOT NULL,
    ends_at     TIMESTAMPTZ NOT NULL,
    kind        TEXT NOT NULL CHECK (kind IN ('interview', 'appointment')),
    sure        TEXT NOT NULL CHECK (sure IN ('certain', 'maybe')),
    rule        TEXT NOT NULL,
    state       TEXT NOT NULL CHECK (state IN ('found', 'asked', 'due', 'told', 'closed', 'withdrawn', 'missed')),
    tell        BOOLEAN NOT NULL DEFAULT TRUE,
    step        TEXT CHECK (step IN ('asked', 'offered', 'offered_time')),
    step_at     TIMESTAMPTZ,
    again_at    TIMESTAMPTZ,
    again       SMALLINT NOT NULL DEFAULT 0,
    told_start  TIMESTAMPTZ,
    found_at    TIMESTAMPTZ NOT NULL,
    changed_at  TIMESTAMPTZ NOT NULL,
    UNIQUE (entry, starts_at)
);
CREATE INDEX IF NOT EXISTS occasions_ahead ON occasions (starts_at);

CREATE TABLE IF NOT EXISTS occasion_answers (
    series        TEXT PRIMARY KEY,
    tenant        TEXT,
    is_interview  BOOLEAN NOT NULL,
    said_at       TIMESTAMPTZ NOT NULL
);

CREATE TABLE IF NOT EXISTS proactive_settings (
    id                   SMALLINT PRIMARY KEY DEFAULT 1 CHECK (id = 1),
    tenant               TEXT,
    interview_minutes    SMALLINT DEFAULT 60 CHECK (interview_minutes IN (30, 60, 120)),
    appointment_minutes  SMALLINT CHECK (appointment_minutes IN (30, 60, 120)),
    calendars            TEXT[] NOT NULL DEFAULT '{}',
    listen               BOOLEAN NOT NULL DEFAULT FALSE
);
