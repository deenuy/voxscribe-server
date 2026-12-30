-- How Vox is a companion (VOX-PSN-010). Added columns only.
--   personal_style.relationship  what the person is to Vox, in their words ("best friend"); empty: nothing is said of it
--   personal_style.teasing       off, light or cheeky
ALTER TABLE personal_style ADD COLUMN IF NOT EXISTS relationship TEXT NOT NULL DEFAULT '';
ALTER TABLE personal_style ADD COLUMN IF NOT EXISTS teasing TEXT NOT NULL DEFAULT 'cheeky' CHECK (teasing IN ('off', 'light', 'cheeky'));
