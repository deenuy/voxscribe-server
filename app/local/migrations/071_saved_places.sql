-- The places a person gave a name: their home, their work, and favourites. What they typed, and Google's id of the place they picked, which
-- is the one thing of Google's that may be kept. An address is read by code only: it goes into no prompt, no search of the web and no log.
CREATE TABLE IF NOT EXISTS saved_places (
    id         UUID PRIMARY KEY,
    kind       TEXT NOT NULL CHECK (kind IN ('home', 'work', 'favourite')),
    label      TEXT NOT NULL,
    address    TEXT NOT NULL,
    place_id   TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS saved_places_one ON saved_places (kind) WHERE kind <> 'favourite';
CREATE UNIQUE INDEX IF NOT EXISTS saved_places_label ON saved_places (lower(label));
-- Ways with traffic are of the dearer kind at Google and have a limit of their own, for a month (app/local/tools/google_maps.py).
ALTER TABLE map_calls ADD COLUMN IF NOT EXISTS ways INTEGER NOT NULL DEFAULT 0;
