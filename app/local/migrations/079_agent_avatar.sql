-- An agent may wear one of the avatars instead of its simple face (VOX-PAG). Its colour colours both. Empty: the simple face, as before.
ALTER TABLE personal_agents ADD COLUMN IF NOT EXISTS avatar TEXT NOT NULL DEFAULT '';
