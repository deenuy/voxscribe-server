-- Skills (VOX-SKL): ways of working that are written down once and used again. Personal product only.
--
-- skills            one row for each skill of the person, and one for each that comes with VoxScribe and was turned on or off
--   body            the text that is used now (app/local/ask/skills/format.py). NULL: it comes with VoxScribe, and the row only says whether it is on
--   origin          written: by the person here;  imported: a file from elsewhere, which is off until they have read it and turned it on
--   file            the name of the file that it came in
--   notes           what was found when it was read in, as sentences for the person: what it asks for that Vox does not do, and what was left out
-- skill_versions    every text that was saved, never changed afterwards. `files`: [{path, text}], the texts that came along with it. No script is kept
CREATE TABLE IF NOT EXISTS skills (
    name        TEXT PRIMARY KEY,
    tenant      TEXT,
    body        TEXT,
    active      BOOLEAN NOT NULL DEFAULT true,
    origin      TEXT NOT NULL DEFAULT 'written' CHECK (origin IN ('written', 'imported')),
    file        TEXT,
    notes       TEXT[] NOT NULL DEFAULT '{}',
    version     INTEGER NOT NULL DEFAULT 1,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    changed_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS skill_versions (
    skill       TEXT NOT NULL REFERENCES skills (name) ON UPDATE CASCADE ON DELETE CASCADE,
    number      INTEGER NOT NULL,
    tenant      TEXT,
    body        TEXT NOT NULL,
    files       JSONB NOT NULL DEFAULT '[]',
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (skill, number)
);
