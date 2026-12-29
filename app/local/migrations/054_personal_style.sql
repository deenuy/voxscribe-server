-- How Vox speaks with the person (VOX-PSN): their two texts and a few choices. One row. Personal product only.
-- There is no history of it: a text that was changed or removed is gone, as everything else that is deleted here.
--   about, manner   in the person's words. They are shown to the steps that write to the person, and never to one that makes search words or checks an answer
--   style           one of app/local/personal_style/words.py, or empty: Vox as it is
--   warmth, directness, depth, length   0, 1 (as it is) or 2
CREATE TABLE IF NOT EXISTS personal_style (
    only_row     BOOLEAN PRIMARY KEY DEFAULT true CHECK (only_row),
    about        TEXT NOT NULL DEFAULT '',
    manner       TEXT NOT NULL DEFAULT '',
    style        TEXT NOT NULL DEFAULT '',
    warmth       SMALLINT NOT NULL DEFAULT 1 CHECK (warmth BETWEEN 0 AND 2),
    directness   SMALLINT NOT NULL DEFAULT 1 CHECK (directness BETWEEN 0 AND 2),
    depth        SMALLINT NOT NULL DEFAULT 1 CHECK (depth BETWEEN 0 AND 2),
    length       SMALLINT NOT NULL DEFAULT 1 CHECK (length BETWEEN 0 AND 2),
    voice_short  BOOLEAN NOT NULL DEFAULT true,
    listen_first BOOLEAN NOT NULL DEFAULT true,
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);
