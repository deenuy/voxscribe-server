-- The avatar that Vox wears in every window (VOX-PSN). A column is only added.
--   personal_style.avatar   the id of a character. The app has the list of them and shows Classic for one that it does not know, so the
--                           engine keeps the id as it is and a new character needs no change here
ALTER TABLE personal_style ADD COLUMN IF NOT EXISTS avatar TEXT NOT NULL DEFAULT 'classic' CHECK (avatar ~ '^[a-z][a-z0-9-]{0,31}$');
