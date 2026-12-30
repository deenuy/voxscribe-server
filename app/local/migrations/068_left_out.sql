-- A turn that held something the person had forgotten since: it stays in their chat history, and does not go along with later questions as
-- "what was said a moment ago" (app/local/assembled.py). A column is only added.
ALTER TABLE ask_runs ADD COLUMN IF NOT EXISTS left_out BOOLEAN NOT NULL DEFAULT false;
