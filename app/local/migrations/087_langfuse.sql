-- Traces that have to be deleted in Langfuse (app/local/observability/langfuse.py): identifiers only. What is deleted here is deleted there too, also when
-- Langfuse does not answer at that moment: the row waits until it did.
--   trace_id   the same in both: the identifier of the turn, the question or the run without its dashes
--   at         when it was asked for. A row stays for a while after the deletion, because a step that was on its way can arrive after it
CREATE TABLE IF NOT EXISTS langfuse_deletions (
    trace_id TEXT PRIMARY KEY,
    at       TIMESTAMPTZ NOT NULL DEFAULT now()
);
