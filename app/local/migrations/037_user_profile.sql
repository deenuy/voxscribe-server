-- The person this data belongs to (VOX-PLT-017). One row in each tenant's schema, and one in the shared schema when
-- isolation is off. The account service proves who somebody is; this says how they want to be seen, and it exists before
-- there is any account.
--
--   subject        the account's id (the `sub` claim) once they sign in; NULL on an engine without sign-in
--   provider       who vouched for them: local (nobody, the owner of this machine), google, password
--   display_name   as they are greeted and listed; the other names are optional
--   town, region, country   where they live, as they wrote it. Also the default for the weather
--   picture        a small image they chose; NULL shows their initials

CREATE TABLE IF NOT EXISTS user_profile (
    id             UUID PRIMARY KEY,
    only_one       BOOLEAN NOT NULL DEFAULT TRUE UNIQUE CHECK (only_one),
    tenant         TEXT,
    subject        TEXT,
    provider       TEXT NOT NULL DEFAULT 'local' CHECK (provider IN ('local', 'google', 'password')),
    display_name   TEXT NOT NULL CHECK (char_length(display_name) BETWEEN 1 AND 120),
    given_name     TEXT,
    family_name    TEXT,
    email          TEXT,
    town           TEXT,
    region         TEXT,
    country        TEXT,
    time_zone      TEXT,
    picture        BYTEA CHECK (octet_length(picture) <= 2097152),
    picture_type   TEXT CHECK (picture_type IN ('image/png', 'image/jpeg', 'image/webp')),
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK ((picture IS NULL) = (picture_type IS NULL))
);
