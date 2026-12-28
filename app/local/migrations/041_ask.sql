-- Ask VoxScribe: a question and its checked answer (app/local/ask/).
--
-- ask_runs           one question. Its row is there from the start, so a page that is left or an engine that stops never
--                    loses it: `answer` is NULL while it is made, and stays NULL when it was stopped or cut off.
--   thread_id        the first question of the conversation. That row has the pin
--   asked_of         the sources the person narrowed to; empty: everything that is connected
--   sources          for each place: number, kind, title, page, section and what opens it. NOT the text of the passage,
--                    which is read again when a citation is opened
--   checks           what the support check found
--   gaps             the parts of the question that nothing was found for
--   notices          what could not be looked at, and why
--   good, reasons, comment    the person's thumb
--
-- ask_searches       words that were searched for without a model, for the list of recent questions
-- ask_library_reads  how many characters of book text Ask read, and when: the library allows a number of them a day

CREATE TABLE IF NOT EXISTS ask_runs (
    id           UUID PRIMARY KEY,
    thread_id    UUID NOT NULL,
    question     TEXT NOT NULL,
    asked_of     TEXT[] NOT NULL DEFAULT '{}',
    answer       TEXT,
    sources      JSONB NOT NULL DEFAULT '[]',
    steps        JSONB NOT NULL DEFAULT '[]',
    checks       JSONB NOT NULL DEFAULT '{}',
    gaps         TEXT[] NOT NULL DEFAULT '{}',
    notices      JSONB NOT NULL DEFAULT '[]',
    model        TEXT,
    latency_ms   INTEGER,
    good         BOOLEAN,
    reasons      TEXT[] NOT NULL DEFAULT '{}',
    comment      TEXT,
    pinned       BOOLEAN NOT NULL DEFAULT false,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at  TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS ask_runs_thread ON ask_runs (thread_id, created_at);
CREATE INDEX IF NOT EXISTS ask_runs_newest ON ask_runs (created_at DESC);
CREATE INDEX IF NOT EXISTS ask_runs_words ON ask_runs USING GIN (to_tsvector('english', question || ' ' || coalesce(answer, '')));

CREATE TABLE IF NOT EXISTS ask_searches (
    id           UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    query        TEXT NOT NULL UNIQUE,
    results      INTEGER NOT NULL,
    pinned       BOOLEAN NOT NULL DEFAULT false,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS ask_library_reads (
    at           TIMESTAMPTZ NOT NULL DEFAULT now(),
    chars        INTEGER NOT NULL CHECK (chars > 0)
);
CREATE INDEX IF NOT EXISTS ask_library_reads_at ON ask_library_reads (at);
