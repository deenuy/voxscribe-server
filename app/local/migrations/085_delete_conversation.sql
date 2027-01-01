-- Deleting a conversation takes all of it (app/local/forget_conversation.py).
--
-- deleted_conversations  which ones were deleted, and when: identifiers, and no word. After a backup was restored, the engine finds those that it brought
--                        back and deletes them again. kind and ref: voice and meetings.id, or chat and ask_runs.thread_id
--
-- And a second, narrow door in the two ledgers that only ever grow: the gate records (migration 021) and the run journal (migration 030).
--
-- voxscribe.deleted_conversation holds the identifiers of the one conversation that is being deleted, and of the background runs it began, with
-- commas between them. It is set with SET LOCAL, so it ends with that transaction. A DELETE passes for the rows of exactly those and for no other.
-- UPDATE and TRUNCATE pass as little as before, and the door for erasing everything is the same as it was.

CREATE TABLE IF NOT EXISTS deleted_conversations (
    kind TEXT NOT NULL CHECK (kind IN ('voice', 'chat')),
    ref  TEXT NOT NULL,
    at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (kind, ref)
);

CREATE OR REPLACE FUNCTION gate_records_append_only() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP IN ('DELETE', 'TRUNCATE')
       AND current_setting('voxscribe.erase_tenant_data', true) = 'on' THEN
        RETURN OLD;
    END IF;
    IF TG_OP = 'DELETE' THEN
        IF OLD.session_id = ANY (string_to_array(current_setting('voxscribe.deleted_conversation', true), ',')) THEN
            RETURN OLD;
        END IF;
    END IF;
    RAISE EXCEPTION 'gate_records is append-only: % refused', TG_OP
        USING ERRCODE = 'restrict_violation';
END;
$$;

CREATE OR REPLACE FUNCTION run_journal_append_only() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP IN ('DELETE', 'TRUNCATE')
       AND current_setting('voxscribe.erase_tenant_data', true) = 'on' THEN
        RETURN OLD;
    END IF;
    IF TG_OP = 'DELETE' THEN
        IF OLD.run_id::text = ANY (string_to_array(current_setting('voxscribe.deleted_conversation', true), ',')) THEN
            RETURN OLD;
        END IF;
    END IF;
    RAISE EXCEPTION 'run_journal is append-only: % refused', TG_OP
        USING ERRCODE = 'restrict_violation';
END;
$$;
