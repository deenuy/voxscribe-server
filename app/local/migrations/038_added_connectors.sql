-- MCP servers the person added themselves (VOX-TLS-027). Its key, when it has one, is in connector_secrets under the name
-- 'added:' and the id. Reached through app/local/connectors/added.py, which holds the rules on addresses and approval.
--
--   address   https on the public internet, or http on the engine's own computer
--   tools     what the person saw and ticked: name, a digest of the whole definition, its summary, the schema of its
--             arguments, and whether the assistant may use it. One whose digest differs later is not called
--   reason    why the last visit failed, a code; NULL when it went well

CREATE TABLE IF NOT EXISTS added_connectors (
    id          UUID PRIMARY KEY,
    tenant      TEXT,
    title       TEXT NOT NULL CHECK (char_length(title) BETWEEN 1 AND 60),
    address     TEXT NOT NULL UNIQUE,
    tools       JSONB NOT NULL,
    reason      TEXT,
    checked_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    added_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
