-- The colour of the avatar (VOX-PSN). A column is only added.
--   personal_style.avatar_colour   "match": that of the chosen agent, and Vox's own without one; else the id of a colour. The app has the
--                                  list of them and takes one that it does not know for "match"
ALTER TABLE personal_style ADD COLUMN IF NOT EXISTS avatar_colour TEXT NOT NULL DEFAULT 'match' CHECK (avatar_colour ~ '^[a-z][a-z0-9-]{0,31}$');
