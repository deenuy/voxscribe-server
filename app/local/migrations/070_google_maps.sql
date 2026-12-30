-- How often Google Maps was asked on a day (the engine stops at a limit), and whether it was said aloud that answers can come from it.
-- Nothing that Google answered is kept here or anywhere: only the ids of places stand in the answers (app/local/places/maps.py).
CREATE TABLE IF NOT EXISTS map_calls (
    day   DATE PRIMARY KEY,
    calls INTEGER NOT NULL DEFAULT 0,
    told  BOOLEAN NOT NULL DEFAULT false
);
