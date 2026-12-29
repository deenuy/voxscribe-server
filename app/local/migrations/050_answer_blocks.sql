-- The blocks of an answer and what may be asked next (VOX-ANS). The text of the answer stays in `answer`.
ALTER TABLE ask_runs ADD COLUMN IF NOT EXISTS blocks JSONB NOT NULL DEFAULT '[]';
ALTER TABLE ask_runs ADD COLUMN IF NOT EXISTS follow_ups JSONB NOT NULL DEFAULT '[]';
