-- What an answer used of what is remembered, and what was kept in it: one row for each answer that did either. For the line
-- under the answer and for "used in 12 answers this month". Identifiers and codes only: neither the question nor a
-- remembered word. Kept for as many days as USE_DAYS says (app/local/memory_store/records.py), and gone with its conversation.
--
--   session_id  the conversation: a thread of Ask, or a conversation by voice
--   turn_id     the answer in a conversation by voice
--   run_id      the answer of Ask
--   agent       who answered; `engine` for the assistant itself
--   looked      whether memory was looked at. A row that says no is for a later choice of when to look (VOX-AGT-023)
--   rule        how the use was told: cited (Ask), read_out (a rule said the item), in_words (the item's own words are in
--               the reply), kept (nothing was used, something was stored)
--   found       how many items the answer was given
--   item_ids    the items it used
--   kept_ids    the items that were stored in it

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
    item_ids    UUID[] NOT NULL DEFAULT '{}',
    kept_ids    UUID[] NOT NULL DEFAULT '{}',
    at          TIMESTAMPTZ NOT NULL,
    CHECK (turn_id IS NOT NULL OR run_id IS NOT NULL)
);

CREATE INDEX IF NOT EXISTS memory_uses_session ON memory_uses (session_id, at);
CREATE INDEX IF NOT EXISTS memory_uses_age ON memory_uses (at);
