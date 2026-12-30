-- Routines that research (VOX-GOL-005): a time that was cut off goes on where it was and tells nothing twice; a time that the person
-- asked for can be said aloud; and what the person said of a find is kept. Everything here is added.
--
-- routine_runs, added:
--   looked_at     what it found is stored whole. From here on it is only told, never looked for again
--   announce      the person asked to be told aloud about this time, although they started it themselves
-- routine_items, added:
--   saved_at      the person said "save it"
--   skipped_at    the person said "skip that"

ALTER TABLE routine_runs ADD COLUMN IF NOT EXISTS looked_at TIMESTAMPTZ;
ALTER TABLE routine_runs ADD COLUMN IF NOT EXISTS announce BOOLEAN NOT NULL DEFAULT false;

ALTER TABLE routine_items ADD COLUMN IF NOT EXISTS saved_at TIMESTAMPTZ;
ALTER TABLE routine_items ADD COLUMN IF NOT EXISTS skipped_at TIMESTAMPTZ;
