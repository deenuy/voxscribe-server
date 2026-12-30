-- What the person follows, fetched before they ask (VOX-TLS-030), and what a lookup asked them while it ran. Tables are only added.
--   feed_items     one row for one title in one country: its date and where it can be watched differ by country. `feed` is the
--                  adapter that brought it ("movies"), `kind` where it comes out: theatrical, digital or tv
--   feed_state     when a feed was last brought up to date, from where, and why the last try failed (a code, never words)
--   feed_settings  what the person follows: countries, languages, services, kinds of film, and how much Vox says while it looks
--   lookup_prefs   one question a lookup may ask while it runs ("something light or a thriller?"): when it was asked, and the answer
CREATE TABLE IF NOT EXISTS feed_items (
    feed         TEXT NOT NULL,
    item_id      TEXT NOT NULL,
    region       TEXT NOT NULL DEFAULT '',
    title        TEXT NOT NULL,
    kind         TEXT NOT NULL CHECK (kind IN ('theatrical', 'digital', 'tv')),
    release_date DATE,
    language     TEXT NOT NULL DEFAULT '',
    genres       TEXT[] NOT NULL DEFAULT '{}',
    providers    TEXT[] NOT NULL DEFAULT '{}',
    rating       REAL,
    overview     TEXT NOT NULL DEFAULT '',
    source_url   TEXT NOT NULL DEFAULT '',
    fetched_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (feed, item_id, region)
);
CREATE INDEX IF NOT EXISTS feed_items_when ON feed_items (feed, release_date);

CREATE TABLE IF NOT EXISTS feed_state (
    feed         TEXT PRIMARY KEY,
    refreshed_at TIMESTAMPTZ,
    tried_at     TIMESTAMPTZ,
    source       TEXT NOT NULL DEFAULT '',
    failed       TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS feed_settings (
    only_row  BOOLEAN PRIMARY KEY DEFAULT TRUE CHECK (only_row),
    regions   TEXT[] NOT NULL DEFAULT '{CA,US,IN}',
    languages TEXT[] NOT NULL DEFAULT '{}',
    providers TEXT[] NOT NULL DEFAULT '{}',
    genres    TEXT[] NOT NULL DEFAULT '{}',
    chatter   TEXT NOT NULL DEFAULT 'light' CHECK (chatter IN ('off', 'light', 'chatty'))
);

CREATE TABLE IF NOT EXISTS lookup_prefs (
    slot        TEXT PRIMARY KEY,
    answer      TEXT NOT NULL DEFAULT '',
    asked_at    TIMESTAMPTZ,
    answered_at TIMESTAMPTZ
);
