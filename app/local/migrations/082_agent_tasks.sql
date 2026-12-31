-- Work that an agent does in a process of its own (app/local/harness/). Personal product only. Everything here is added.
--
-- agent_tasks        one piece of work, handed over by the engine: {goal, inputs, deadline, reply_to}
--   agent, spec_version   whose work it is (a definition in a file), and which version of the definition did it
--   key                the same work twice is one row, such as "routine:<id>:<number>"
--   shadow             it is looked at and never told: nobody relays its result
--   state              queued, working; done, failed, cancelled, withdrawn (the engine took it back and does it itself)
--   status             of a result: ok, partial, empty, failed, needs_input
--   lease_by           the one worker that may write to it. A worker whose lease ran out can write no more, not even its result
--   attempts           how often it was begun. After the third stop in the middle it has failed
--   memory_version     which version of what the agent has learned it worked with
-- agent_checkpoints, agent_writes     the state of its graph after each step, as work_checkpoints and work_writes (049) are for long work
-- agent_workers      the process that works, when it was last there and which version of the program it runs
-- live_presence      one row: a person is talking or waiting for an answer now. Written by the engine, read by the worker before
--                    and during each call of a model. It holds no word and no name

CREATE TABLE IF NOT EXISTS agent_tasks (
    id              UUID PRIMARY KEY,
    tenant          TEXT,
    agent           TEXT NOT NULL,
    spec_version    INTEGER NOT NULL,
    key             TEXT NOT NULL UNIQUE,
    goal            TEXT NOT NULL,
    inputs          JSONB NOT NULL DEFAULT '{}',
    reply_to        JSONB NOT NULL DEFAULT '{}',
    shadow          BOOLEAN NOT NULL DEFAULT false,
    state           TEXT NOT NULL DEFAULT 'queued' CHECK (state IN ('queued', 'working', 'done', 'failed', 'cancelled', 'withdrawn')),
    step            TEXT NOT NULL DEFAULT '',
    progress        JSONB NOT NULL DEFAULT '{}',
    status          TEXT CHECK (status IN ('ok', 'partial', 'empty', 'failed', 'needs_input')),
    result          JSONB,
    error           TEXT,
    attempts        INTEGER NOT NULL DEFAULT 0,
    memory_version  INTEGER,
    cancel_asked    BOOLEAN NOT NULL DEFAULT false,
    not_before      TIMESTAMPTZ,
    deadline        TIMESTAMPTZ,
    lease_by        UUID,
    lease_until     TIMESTAMPTZ,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    started_at      TIMESTAMPTZ,
    ended_at        TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS agent_tasks_open ON agent_tasks (created_at) WHERE state IN ('queued', 'working');
CREATE INDEX IF NOT EXISTS agent_tasks_of ON agent_tasks (agent, created_at DESC);

CREATE TABLE IF NOT EXISTS agent_checkpoints (
    work_id     UUID NOT NULL REFERENCES agent_tasks (id) ON DELETE CASCADE,
    ns          TEXT NOT NULL,
    id          TEXT NOT NULL,
    parent      TEXT,
    kind        TEXT NOT NULL,
    body        BYTEA NOT NULL,
    metadata    JSONB NOT NULL DEFAULT '{}',
    PRIMARY KEY (work_id, ns, id)
);
CREATE TABLE IF NOT EXISTS agent_writes (
    work_id     UUID NOT NULL REFERENCES agent_tasks (id) ON DELETE CASCADE,
    ns          TEXT NOT NULL,
    checkpoint  TEXT NOT NULL,
    task        TEXT NOT NULL,
    idx         INTEGER NOT NULL,
    channel     TEXT NOT NULL,
    kind        TEXT NOT NULL,
    body        BYTEA NOT NULL,
    PRIMARY KEY (work_id, ns, checkpoint, task, idx)
);

CREATE TABLE IF NOT EXISTS agent_workers (
    name        TEXT PRIMARY KEY,
    version     TEXT NOT NULL,
    beat_at     TIMESTAMPTZ NOT NULL
);

CREATE TABLE IF NOT EXISTS live_presence (
    only_row    BOOLEAN PRIMARY KEY DEFAULT true CHECK (only_row),
    busy        BOOLEAN NOT NULL,
    until_at    TIMESTAMPTZ NOT NULL,       -- how long `busy` counts when the engine says nothing more
    last_at     TIMESTAMPTZ                 -- when somebody was last there
);
