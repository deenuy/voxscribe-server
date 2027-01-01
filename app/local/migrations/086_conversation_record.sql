-- The record of a conversation, written while it goes on (app/local/record/). What was said stays where it is: a spoken conversation in meetings,
-- turns and replies, a typed one in ask_runs. Here is only what those do not hold, and no word of anybody.
--
-- conversation_records   one row for each conversation, from its beginning. kind and ref name it: voice and meetings.id, or chat and ask_runs.thread_id
--   last_at              when something last happened in it
--   ended_how            closed: the person ended it. timeout: nothing more came. engine_error: nothing more came after an answer that failed.
--                        crash: the engine was gone in the middle. engine_stopped: it was stopped on purpose in the middle, for an update.
--                        replaced: too many were open. unknown: its end was not written down. Empty: it goes on
--   client               the program that the person used: its name, version, commit and kind of computer. Never the computer's own name
--   models               for each job the model, and where the model server tells them its digest and how much it reads at once
--   settings_hash        a digest of the settings that shape an answer: two conversations with the same one had the same setup
--   test_run, test       the run of a test that it belongs to; whether it was held in the trial space
--
-- turn_records           one row for each turn, from the moment its words are there. turn_id is turns.id or ask_runs.id
--   state                open: it is being answered. complete, interrupted, failed, stopped. unfinished: the engine was gone before its end
--   route, route_why     who answered, and by what it was chosen
--   sure                 how sure speech to text was of the words, from 0 to 1, as the client says
--   first_ms             from the request to the first sentence, by the engine's clock
--   pause_ms ... voice_ms   the client's own times, as it reports them after a reply (turns/heard.py)
--   left_out             so many messages of the conversation did not go along, because it was too long
--   audio_file, audio_until    the recording on the client, if the person chose to keep them, and when it is deleted
--   trace_id             its trace (trace_records, and the same one in a viewer)
--
-- conversations, conversation_messages   views over both and over what was said, for reading: nothing is stored in them

CREATE TABLE IF NOT EXISTS conversation_records (
    kind           TEXT NOT NULL CHECK (kind IN ('voice', 'chat')),
    ref            TEXT NOT NULL,
    tenant         TEXT,
    began_at       TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    last_at        TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    ended_at       TIMESTAMPTZ,
    ended_how      TEXT CHECK (ended_how IN ('closed', 'timeout', 'crash', 'engine_error', 'engine_stopped', 'replaced', 'unknown')),
    engine_version TEXT,
    engine_commit  TEXT,
    client         JSONB NOT NULL DEFAULT '{}',
    models         JSONB NOT NULL DEFAULT '{}',
    persona        TEXT,
    prompt_version TEXT,
    settings_hash  TEXT,
    test_run       TEXT,
    test           BOOLEAN NOT NULL DEFAULT false,
    PRIMARY KEY (kind, ref),
    CHECK ((ended_at IS NULL) = (ended_how IS NULL))
);
CREATE INDEX IF NOT EXISTS conversation_records_open ON conversation_records (last_at) WHERE ended_at IS NULL;
CREATE INDEX IF NOT EXISTS conversation_records_newest ON conversation_records (began_at DESC);

CREATE TABLE IF NOT EXISTS turn_records (
    turn_id      TEXT PRIMARY KEY,
    kind         TEXT NOT NULL CHECK (kind IN ('voice', 'chat')),
    ref          TEXT NOT NULL,
    at           TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    ended_at     TIMESTAMPTZ,
    state        TEXT NOT NULL DEFAULT 'open' CHECK (state IN ('open', 'complete', 'interrupted', 'failed', 'stopped', 'unfinished')),
    route        TEXT,
    route_why    TEXT,
    error_code   TEXT,
    sure         REAL CHECK (sure BETWEEN 0 AND 1),
    first_ms     INTEGER,
    pause_ms     INTEGER,
    written_ms   INTEGER,
    sound_ms     INTEGER,
    network_ms   INTEGER,
    voice_ms     INTEGER,
    left_out     INTEGER,
    audio_file   TEXT,
    audio_until  TIMESTAMPTZ,
    trace_id     TEXT
);
CREATE INDEX IF NOT EXISTS turn_records_of ON turn_records (kind, ref, at);
CREATE INDEX IF NOT EXISTS turn_records_open ON turn_records (at) WHERE state = 'open';

CREATE OR REPLACE VIEW conversations AS
SELECT ref AS id, kind AS mode, began_at AS started_at, ended_at, round(extract(epoch FROM coalesce(ended_at, last_at) - began_at)::numeric, 1) AS length_s, ended_how,
       client ->> 'app' AS app, client ->> 'version' AS app_version, client ->> 'commit' AS app_commit, client ->> 'computer' AS device,
       engine_version, engine_commit, models, persona, prompt_version, settings_hash, test_run, test
FROM conversation_records;

-- One row for each message, as it was said: the person's words and what was answered.
CREATE OR REPLACE VIEW conversation_messages AS
WITH said AS (
    SELECT 'voice' AS mode, t.meeting_id AS conversation_id, t.id AS turn_id, t.started_at::timestamptz AS heard_at, t.ended_at::timestamptz AS answered_at, t.user_text AS heard,
           p.text AS answer, coalesce(p.barge_in, false) AS interrupted, p.model, t.left_out AS not_used,
           (SELECT a.good FROM ask_runs a WHERE a.turn_id = t.id ORDER BY a.created_at LIMIT 1) AS good
    FROM turns t LEFT JOIN LATERAL (SELECT r.text, r.barge_in, r.model FROM replies r WHERE r.meeting_id = t.meeting_id AND r.turn_n = t.turn_n ORDER BY r.created_at LIMIT 1) p ON true
    UNION ALL
    SELECT 'chat', a.thread_id::text, a.id::text, a.created_at, a.finished_at, a.question, a.answer, a.interrupted, a.model, a.left_out, a.good
    FROM ask_runs a WHERE a.turn_id IS NULL AND a.modality = 'text'
)
SELECT s.mode, s.conversation_id, s.turn_id, m.who, m.text, m.at, s.interrupted, s.model, s.not_used, s.good, r.state, r.route, r.route_why, r.error_code, r.sure,
       r.written_ms, r.first_ms, r.sound_ms, r.pause_ms + r.sound_ms AS waited_ms, u.tokens_in, u.tokens_out, r.left_out, r.audio_file, r.audio_until,
       coalesce(r.trace_id, replace(s.turn_id, '-', '')) AS trace_id
FROM said s
LEFT JOIN turn_records r ON r.turn_id = s.turn_id
LEFT JOIN LATERAL (SELECT max(x.tokens_in) AS tokens_in, sum(x.tokens_out) AS tokens_out FROM ai_usage x
                   WHERE x.trace_id = replace(s.turn_id, '-', '') AND x.kind = 'chat' AND x.feature <> 'memory') u ON true
CROSS JOIN LATERAL (VALUES ('person', s.heard, s.heard_at), ('vox', s.answer, s.answered_at)) AS m (who, text, at)
WHERE m.who = 'person' OR m.text IS NOT NULL AND m.text <> '';
CREATE INDEX IF NOT EXISTS ai_usage_trace ON ai_usage (trace_id) WHERE trace_id IS NOT NULL;
