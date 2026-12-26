-- Per-tenant Caramel-2 voice choice (VOX-SPK-007): stored separately from the Kokoro
-- voice_id so each provider keeps its own choice and switching providers does not
-- overwrite the other. Added additively to migration 022: existing rows get an empty
-- default and continue to work against an engine that has not yet written this column.

ALTER TABLE assistant_profiles ADD COLUMN IF NOT EXISTS caramel_voice_id TEXT NOT NULL DEFAULT '';
