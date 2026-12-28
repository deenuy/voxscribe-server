-- Trace records and evaluation results (VOX-OBS). PL87 writes them; GET /v1/traces/status counts
-- them.
--
--   attributes            names, counts and codes only: never a prompt, an argument or a result
--   exported_at           when the trace viewer took the record; NULL while it waits
--   instructions_version  with model and tool_versions, what a pass was recorded for: a change of
--                         any of the three needs a new pass before a model may choose a tool

CREATE TABLE IF NOT EXISTS trace_records (
    trace_id        TEXT NOT NULL,
    span_id         TEXT NOT NULL,
    tenant          TEXT,
    parent_span_id  TEXT,
    run_id          UUID,                -- agent_runs.id, by value
    name            TEXT NOT NULL,
    kind            TEXT NOT NULL,
    started_at      TIMESTAMPTZ NOT NULL,
    duration_ms     INTEGER,
    status          TEXT,
    attributes      JSONB NOT NULL DEFAULT '{}',
    exported_at     TIMESTAMPTZ,
    PRIMARY KEY (trace_id, span_id)
);

CREATE INDEX IF NOT EXISTS trace_records_waiting ON trace_records (started_at)
    WHERE exported_at IS NULL;

CREATE TABLE IF NOT EXISTS eval_results (
    id                    BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    tenant                TEXT,
    suite                 TEXT NOT NULL,
    model                 TEXT NOT NULL,
    instructions_version  TEXT NOT NULL,
    tool_versions         JSONB NOT NULL DEFAULT '{}',
    scores                JSONB NOT NULL DEFAULT '{}',
    passed                BOOLEAN NOT NULL,
    at                    TIMESTAMPTZ NOT NULL
);

CREATE INDEX IF NOT EXISTS eval_results_latest ON eval_results (suite, model, at DESC);
