-- One Vox behind voice and writing (VOX-RPL, VOX-PSN). A column is only added.
--   ask_runs.modality   how the question was asked: "text" (typed, and every row before this), or "voice": a turn of a spoken
--                       conversation, kept as a row so that it shows in the chat history
ALTER TABLE ask_runs ADD COLUMN IF NOT EXISTS modality TEXT NOT NULL DEFAULT 'text' CHECK (modality IN ('text', 'voice'));
