-- When memory was asked, and what was used (VOX-AGT-023 item 6). One row per answer that reached the question
-- whether to look, and per step of a run. Identifiers and codes only: neither the question nor a remembered word.
-- An answer given by a rule before that (the clock, a reminder) has no row. Kept for as many days as
-- app/local/memory_store/records.py says.
--
--   rule      why it looked or did not (app/local/memory_store/when.py)
--   found     how many items the search brought back, before the choice
--   item_ids  the items that were given to the model or read out

CREATE TABLE IF NOT EXISTS memory_uses (
    id          UUID PRIMARY KEY,
    tenant      TEXT,
    session_id  TEXT,
    turn_id     TEXT,
    run_id      TEXT,
    agent       TEXT NOT NULL,
    looked      BOOLEAN NOT NULL,
    rule        TEXT NOT NULL,
    found       INTEGER NOT NULL,
    item_ids    UUID[] NOT NULL,
    at          TIMESTAMPTZ NOT NULL
);

CREATE INDEX IF NOT EXISTS memory_uses_turn ON memory_uses (turn_id);
CREATE INDEX IF NOT EXISTS memory_uses_run ON memory_uses (run_id);
CREATE INDEX IF NOT EXISTS memory_uses_age ON memory_uses (at);
