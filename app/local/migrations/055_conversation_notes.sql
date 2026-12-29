-- Short notes on what the person talked about with Vox (VOX-PSN-005). Personal product only, and off until the person turns them on.
-- A note is no fact of the shared memory (032): it says what a conversation was about, and nothing takes it for true.
--   kind, ref   ask: the thread of ask_runs; voice: the meeting with its turns
--   at          when the last thing was said that the note has read
--   note        NULL: read, and there was nothing to note, or the person deleted it. The row stays, so that it is not written again
--   gone        the person deleted it. Nothing more of this conversation is noted
-- memory_settings.notes_since   since when conversations may be read. NULL: off. What was said before is never read
CREATE TABLE IF NOT EXISTS conversation_notes (
    kind     TEXT NOT NULL CHECK (kind IN ('ask', 'voice')),
    ref      TEXT NOT NULL,
    at       TIMESTAMPTZ NOT NULL,
    note     TEXT,
    edited   BOOLEAN NOT NULL DEFAULT false,
    gone     BOOLEAN NOT NULL DEFAULT false,
    made_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (kind, ref)
);
CREATE INDEX IF NOT EXISTS conversation_notes_at ON conversation_notes (at DESC) WHERE note IS NOT NULL;
ALTER TABLE memory_settings ADD COLUMN IF NOT EXISTS notes_since TIMESTAMPTZ;
