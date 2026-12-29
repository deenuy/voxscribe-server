-- Personal agents (VOX-PAG): a name, a face, a manner, skills and the places it looks in. Personal product only.
-- It is no role of the team (VOX-AGT-002) and holds no right of its own: what it may do is what Vox may do, or less.
--   preset     which ready-made one it began as. NULL: the person made it
--   manner     how it writes and what it minds, in the person's words
--   skills     names of skills (052). The first is begun with by itself in a new chat when `leads` is true
--   places     ids of GET /v1/ask that it looks in. Empty: everything that is connected
CREATE TABLE IF NOT EXISTS personal_agents (
    id          UUID PRIMARY KEY,
    tenant      TEXT,
    preset      TEXT,
    name        TEXT NOT NULL,
    purpose     TEXT NOT NULL,
    shape       TEXT NOT NULL,
    colour      TEXT NOT NULL,
    manner      TEXT NOT NULL DEFAULT '',
    skills      TEXT[] NOT NULL DEFAULT '{}',
    leads       BOOLEAN NOT NULL DEFAULT false,
    places      TEXT[] NOT NULL DEFAULT '{}',
    starters    TEXT[] NOT NULL DEFAULT '{}',
    position    INTEGER NOT NULL DEFAULT 0,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    changed_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS personal_agents_name ON personal_agents (lower(name));

-- A chat belongs to the agent that it was begun with. When the agent is deleted the chat stays, and is Vox's.
ALTER TABLE ask_runs ADD COLUMN IF NOT EXISTS agent_id UUID REFERENCES personal_agents (id) ON DELETE SET NULL;
CREATE INDEX IF NOT EXISTS ask_runs_agent ON ask_runs (agent_id, created_at DESC) WHERE agent_id IS NOT NULL;
