-- The warm opener and closer of Ask and voice (VOX-PSN-006, VOX-PSN-007, VOX-PSN-008). Columns are only added.
--   personal_style.greetings           off, light (an opener) or warm (an opener and a closer). Off until the templates pass their tests
--   personal_style.use_name            whether the name is said at all
--   personal_style.preferred_name      the name to say; empty: the given name of the profile
--   personal_style.speak_while_working voice only: a ready acknowledgement is spoken while Vox works
--   ask_runs.closer                    the closer of an answer, when it has one (a card stands behind it)
ALTER TABLE personal_style ADD COLUMN IF NOT EXISTS greetings TEXT NOT NULL DEFAULT 'off' CHECK (greetings IN ('off', 'light', 'warm'));
ALTER TABLE personal_style ADD COLUMN IF NOT EXISTS use_name BOOLEAN NOT NULL DEFAULT true;
ALTER TABLE personal_style ADD COLUMN IF NOT EXISTS preferred_name TEXT NOT NULL DEFAULT '' CHECK (char_length(preferred_name) <= 40);
ALTER TABLE personal_style ADD COLUMN IF NOT EXISTS speak_while_working BOOLEAN NOT NULL DEFAULT false;
ALTER TABLE ask_runs ADD COLUMN IF NOT EXISTS closer TEXT;
