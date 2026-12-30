-- Moods: how Vox speaks follows the person's day (VOX-PSN-009). Tables and columns are only added.
--   mood_settings   whether moods follow the hours, the two timetables (empty: the ones in code), what is chosen by hand and until when,
--                   and the person's choices for the one mood that is theirs to allow
--   mood_profiles   a mood that the person changed or made: the whole profile. One that is not here is as in code
--   mood_changes    each time the person chose a mood by hand or by voice: when, from which, to which. Codes only.
--                   From these a change to the timetable is suggested, and never made
--   checkins        in which mood a check-in was written, and why that mood held
CREATE TABLE IF NOT EXISTS mood_settings (
    only_row       BOOLEAN PRIMARY KEY DEFAULT TRUE CHECK (only_row),
    auto           BOOLEAN NOT NULL DEFAULT FALSE,
    charm          BOOLEAN NOT NULL DEFAULT FALSE,
    charm_level    TEXT NOT NULL DEFAULT 'subtle' CHECK (charm_level IN ('subtle', 'playful', 'bold')),
    charm_aloud    BOOLEAN NOT NULL DEFAULT FALSE,
    discreet       BOOLEAN NOT NULL DEFAULT FALSE,
    override_mood  TEXT,
    override_until TIMESTAMPTZ,
    weekday        JSONB NOT NULL DEFAULT '[]'::jsonb,
    weekend        JSONB NOT NULL DEFAULT '[]'::jsonb
);

CREATE TABLE IF NOT EXISTS mood_profiles (
    id         TEXT PRIMARY KEY CHECK (id ~ '^[a-z][a-z0-9-]{1,30}$'),
    profile    JSONB NOT NULL,
    changed_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS mood_changes (
    id        BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    local_min INTEGER NOT NULL CHECK (local_min BETWEEN 0 AND 1439),
    weekend   BOOLEAN NOT NULL,
    was       TEXT NOT NULL,
    became    TEXT NOT NULL,
    by        TEXT NOT NULL CHECK (by IN ('screen', 'voice', 'typed'))
);
CREATE INDEX IF NOT EXISTS mood_changes_at ON mood_changes (at DESC);

ALTER TABLE checkins ADD COLUMN IF NOT EXISTS mood TEXT NOT NULL DEFAULT '';
ALTER TABLE checkins ADD COLUMN IF NOT EXISTS mood_source TEXT NOT NULL DEFAULT '';
