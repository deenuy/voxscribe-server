-- The harness of routines that research (VOX-GOL-005): a graph whose steps are stored, so that a time goes on where it stopped;
-- finds with the words of the page that each fact was read from, a score and a reason; what each step did, what was checked after
-- each time, and what the person said of a find. Everything here is added. A routine from before looks for job postings, as it did.
--
-- routines, added:
--   item_type        which kind of thing it looks for: the name of a file in app/local/ask/routines/item_types/
--   filters          {locations, exclude, max_age_days}. Empty: read from the instruction by rule, as before
-- routine_runs, added:
--   status           ok, partial (a limit of the time ran out before all was looked at), empty, failed. NULL: a time from before
--   outputs          {card, voice}: the card and the spoken script, made by code from the same finds as the text
-- routine_items, added:
--   evidence         {field: the words of the page it was read from}
--   score, reason    the points for the order, and why, by code
-- routine_run_steps  one row for each step of a time, and for each find in a step: how it ended, how long it took, a code when it
--                    failed. Never a word of a page or of the person
-- routine_eval_results   what was checked by code after each time: one row per check, with counts
-- routine_item_feedback  what the person said of a find: save, skip, up, down
-- routine_checkpoints, routine_writes    the state of a time's graph after each step (graph_library.py Checkpoints). Gone when the
--                    time has ended

ALTER TABLE routines ADD COLUMN IF NOT EXISTS item_type TEXT NOT NULL DEFAULT 'job_posting';
ALTER TABLE routines ADD COLUMN IF NOT EXISTS filters JSONB NOT NULL DEFAULT '{}';

ALTER TABLE routine_runs ADD COLUMN IF NOT EXISTS status TEXT;
ALTER TABLE routine_runs ADD COLUMN IF NOT EXISTS outputs JSONB NOT NULL DEFAULT '{}';

ALTER TABLE routine_items ADD COLUMN IF NOT EXISTS evidence JSONB NOT NULL DEFAULT '{}';
ALTER TABLE routine_items ADD COLUMN IF NOT EXISTS score REAL;
ALTER TABLE routine_items ADD COLUMN IF NOT EXISTS reason TEXT NOT NULL DEFAULT '';

CREATE TABLE IF NOT EXISTS routine_run_steps (
    run_id       UUID NOT NULL REFERENCES routine_runs (id) ON DELETE CASCADE,
    tenant       TEXT,
    node         TEXT NOT NULL,
    item_key     TEXT NOT NULL DEFAULT '',
    round        SMALLINT NOT NULL DEFAULT 0,
    status       TEXT NOT NULL,
    model        TEXT,
    tokens       INTEGER,
    latency_ms   INTEGER NOT NULL DEFAULT 0,
    error        TEXT,
    at           TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (run_id, node, item_key, round)
);

CREATE TABLE IF NOT EXISTS routine_eval_results (
    run_id       UUID NOT NULL REFERENCES routine_runs (id) ON DELETE CASCADE,
    tenant       TEXT,
    name         TEXT NOT NULL,
    passed       BOOLEAN NOT NULL,
    detail       JSONB NOT NULL DEFAULT '{}',
    at           TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (run_id, name)
);

CREATE TABLE IF NOT EXISTS routine_item_feedback (
    routine_id   UUID NOT NULL REFERENCES routines (id) ON DELETE CASCADE,
    tenant       TEXT,
    item_key     TEXT NOT NULL,
    action       TEXT NOT NULL,
    at           TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (routine_id, item_key, action)
);

CREATE TABLE IF NOT EXISTS routine_checkpoints (
    run_id      UUID NOT NULL REFERENCES routine_runs (id) ON DELETE CASCADE,
    ns          TEXT NOT NULL,
    id          TEXT NOT NULL,
    parent      TEXT,
    kind        TEXT NOT NULL,
    body        BYTEA NOT NULL,
    metadata    JSONB NOT NULL,
    PRIMARY KEY (run_id, ns, id)
);
CREATE TABLE IF NOT EXISTS routine_writes (
    run_id      UUID NOT NULL REFERENCES routine_runs (id) ON DELETE CASCADE,
    ns          TEXT NOT NULL,
    checkpoint  TEXT NOT NULL,
    task        TEXT NOT NULL,
    idx         INTEGER NOT NULL,
    channel     TEXT NOT NULL,
    kind        TEXT NOT NULL,
    body        BYTEA NOT NULL,
    PRIMARY KEY (run_id, ns, checkpoint, task, idx)
);
