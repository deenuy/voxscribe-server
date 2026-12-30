-- Places from OpenStreetMap, and what went to the phone. Tables are only added.
--   place_points   where a town lies, asked once for each name and then kept: the service that says it asks for that
--   place_cache    the places of one kind around one point, for a day
--   phone_sends    what is no row of the outbox (a check-in, an approval) and went to the phone, once. The outbox notes its own in
--                  notification_tries, channel 'phone'. No words are kept here
CREATE TABLE IF NOT EXISTS place_points (
    name     TEXT PRIMARY KEY,
    lat      DOUBLE PRECISION NOT NULL,
    lon      DOUBLE PRECISION NOT NULL,
    asked_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS place_cache (
    key      TEXT PRIMARY KEY,
    found    JSONB NOT NULL,
    asked_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS phone_sends (
    kind    TEXT NOT NULL CHECK (kind IN ('checkin', 'approval')),
    ref     TEXT NOT NULL,
    state   TEXT NOT NULL CHECK (state IN ('sending', 'accepted', 'failed')),
    tries   INTEGER NOT NULL DEFAULT 1,
    sent_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (kind, ref)
);
