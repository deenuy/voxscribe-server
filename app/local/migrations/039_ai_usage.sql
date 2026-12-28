-- What the engine used its AI models for (docs/usage.md). Three tables, none with a word of anybody: names of models,
-- codes, counts, times and identifiers.
--
-- ai_usage         one row for one call of a model, written when the call is over, however it ended. Never changed: the
--                  trigger refuses it. A row is removed when it is too old, after its day was summed up, and by an erase.
--   estimated      the model server gave no count of the tokens, so they were worked out from the length of the text
--   own_machine    the model ran on the owner's own machine, so it cost time and no money
--   cost_micros    millionths of `currency`; NULL when no price is known, which is not 0
--   rate_version   the version of the rates that the cost was worked out with
--   trace_id, turn_id, run_id   what the call was part of, by value. A scheduled job has a trace only
--
-- ai_usage_days    the sums of a day whose calls are gone. The day is one of the person's own time zone.
-- ai_usage_limits  the person's own limits. An empty feature is everything; an amount of money is in millionths.

CREATE TABLE IF NOT EXISTS ai_usage (
    id             UUID PRIMARY KEY,
    at             TIMESTAMPTZ NOT NULL,        -- when it began
    tenant         TEXT,
    provider       TEXT NOT NULL,
    model          TEXT NOT NULL,
    feature        TEXT NOT NULL,
    kind           TEXT NOT NULL CHECK (kind IN ('chat', 'embedding', 'speech', 'transcription')),
    own_machine    BOOLEAN NOT NULL,
    tokens_in      BIGINT NOT NULL CHECK (tokens_in >= 0),
    tokens_out     BIGINT NOT NULL CHECK (tokens_out >= 0),
    tokens_cached  BIGINT CHECK (tokens_cached BETWEEN 0 AND tokens_in),
    estimated      BOOLEAN NOT NULL,
    duration_ms    INTEGER NOT NULL CHECK (duration_ms >= 0),
    status         TEXT NOT NULL CHECK (status IN ('ok', 'failed', 'stopped', 'refused')),
    error_code     TEXT,
    rate_version   TEXT,
    cost_micros    BIGINT CHECK (cost_micros >= 0),
    currency       TEXT,
    trace_id       TEXT,
    turn_id        TEXT,
    run_id         UUID
);

CREATE INDEX IF NOT EXISTS ai_usage_newest ON ai_usage (at DESC, id DESC);
CREATE INDEX IF NOT EXISTS ai_usage_turn ON ai_usage (turn_id) WHERE turn_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS ai_usage_run ON ai_usage (run_id) WHERE run_id IS NOT NULL;

CREATE OR REPLACE FUNCTION ai_usage_is_written_once() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'a row of ai_usage is never changed';
END
$$;

CREATE OR REPLACE TRIGGER ai_usage_written_once BEFORE UPDATE ON ai_usage
    FOR EACH ROW EXECUTE FUNCTION ai_usage_is_written_once();

CREATE TABLE IF NOT EXISTS ai_usage_days (
    day              DATE NOT NULL,
    tenant           TEXT,
    provider         TEXT NOT NULL,
    model            TEXT NOT NULL,
    feature          TEXT NOT NULL,
    kind             TEXT NOT NULL,
    own_machine      BOOLEAN NOT NULL,
    currency         TEXT NOT NULL DEFAULT '',
    calls            BIGINT NOT NULL,
    failed           BIGINT NOT NULL,
    stopped          BIGINT NOT NULL,
    refused          BIGINT NOT NULL,
    estimated_calls  BIGINT NOT NULL,
    unpriced_calls   BIGINT NOT NULL,
    tokens_in        BIGINT NOT NULL,
    tokens_out       BIGINT NOT NULL,
    tokens_cached    BIGINT NOT NULL,
    duration_ms      BIGINT NOT NULL,
    cost_micros      BIGINT NOT NULL,
    PRIMARY KEY (day, provider, model, feature, kind, own_machine, currency)
);

CREATE TABLE IF NOT EXISTS ai_usage_limits (
    tenant      TEXT,
    feature     TEXT NOT NULL DEFAULT '',
    period      TEXT NOT NULL CHECK (period IN ('day', 'month')),
    measure     TEXT NOT NULL CHECK (measure IN ('tokens', 'money')),
    amount      BIGINT NOT NULL CHECK (amount > 0),
    currency    TEXT,
    on_reach    TEXT NOT NULL CHECK (on_reach IN ('warn', 'stop')),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (feature, period, measure),
    CHECK ((measure = 'money') = (currency IS NOT NULL))
);
