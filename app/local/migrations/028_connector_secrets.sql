-- Connector secrets, encrypted (VOX-TLS-023). One row per connector in each tenant's schema.
--   tenant      the tenant key; NULL with isolation off
--   ciphertext  the secret, encrypted and authenticated; bound to the tenant and the connector
--   key_id      which key encrypted it (a digest of the key, never the key). The key itself is in the
--               keychain of the machine that runs the engine, so this table alone reveals no secret.

CREATE TABLE IF NOT EXISTS connector_secrets (
    connector   TEXT PRIMARY KEY,
    tenant      TEXT,
    ciphertext  BYTEA NOT NULL,
    nonce       BYTEA NOT NULL,
    key_id      TEXT NOT NULL,
    saved_at    TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);
