-- Skills (VOX-SKL): ways of working that are written down once and used again. Personal product only.
--   body      the text of a skill of the person's own (app/local/ask/skills/format.py). NULL: one that comes with VoxScribe, whose row only says whether it is on
CREATE TABLE IF NOT EXISTS skills (
    name        TEXT PRIMARY KEY,
    tenant      TEXT,
    body        TEXT,
    active      BOOLEAN NOT NULL DEFAULT true,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    changed_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
