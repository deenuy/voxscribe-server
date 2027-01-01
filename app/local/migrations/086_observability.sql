-- One record for voice and chat (app/local/record/, docs/record.md). What was said stays where it is and is stored once: a spoken conversation in
-- meetings, turns and replies, a typed one in ask_runs. New tables hold what those do not. Views bring both together under one set of names, with
-- mode voice or chat. Nothing is removed or changed for what reads the old tables.
--
--   asked for              what it is here
--   conversations          view     over conversation_records
--   turns                  view     conversation_messages, one row for each message (the name turns belongs to the spoken turns)
--   tool_calls             table    as it was. View conversation_tools has the names that were asked for
--   egress_log             table    of migration 084, with allowed_by_rule
--   memory_changes         view     over the memory log, which gets the turn that caused an entry
--   agent_events           view     over the runs, the handoffs, the work and the tasks of the agents, which have their times already
--   system_health          table    new
--   conversation_summary   table    new
--
-- No new table holds a word of a conversation but conversation_summary.

-- ── a conversation ──────────────────────────────────────────────────────────
-- kind and ref name it: voice and meetings.id, or chat and ask_runs.thread_id. The row is there from its beginning.
--   last_at         when something last happened in it
--   end_reason      user_closed: they ended it. timeout: nothing more came. engine_error: nothing more came after an answer that failed. crash: the
--                   engine was gone in the middle. engine_stopped: it was stopped on purpose in the middle, for an update. replaced: too many were
--                   open. unknown: its end was not written down. Empty: it goes on
--   client          the program that the person used: name, version, commit and kind of computer. Never the computer's own name
--   models          for each job the model, and where the model server tells them its digest and how much it reads at once
--   config_hash     a digest of the settings that shape an answer: two conversations with the same one had the same setup
--   travel_mode     whether speed was to be left out of the judgement. test: held in the trial space
--   replayed        filled in afterwards from what older rows know (record/backfill.py): what was not kept then is empty
CREATE TABLE IF NOT EXISTS conversation_records (
    kind            TEXT NOT NULL CHECK (kind IN ('voice', 'chat')),
    ref             TEXT NOT NULL,
    tenant          TEXT,
    began_at        TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    last_at         TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    ended_at        TIMESTAMPTZ,
    end_reason      TEXT CHECK (end_reason IN ('user_closed', 'timeout', 'crash', 'engine_error', 'engine_stopped', 'replaced', 'unknown')),
    engine_version  TEXT,
    engine_commit   TEXT,
    client          JSONB NOT NULL DEFAULT '{}',
    models          JSONB NOT NULL DEFAULT '{}',
    persona_version TEXT,
    prompt_version  TEXT,
    config_hash     TEXT,
    test_run_id     TEXT,
    test            BOOLEAN NOT NULL DEFAULT false,
    travel_mode     BOOLEAN,
    replayed        BOOLEAN NOT NULL DEFAULT false,
    PRIMARY KEY (kind, ref),
    CHECK ((ended_at IS NULL) = (end_reason IS NULL))
);
CREATE INDEX IF NOT EXISTS conversation_records_open ON conversation_records (last_at) WHERE ended_at IS NULL;
CREATE INDEX IF NOT EXISTS conversation_records_newest ON conversation_records (began_at DESC);

-- ── a turn ──────────────────────────────────────────────────────────────────
-- turn_id is turns.id or ask_runs.id. The row is there from the moment its words are.
--   state           open: it is being answered. complete, interrupted, failed, stopped. unfinished: the engine was gone before its end
--   route, route_reason     who answered, and by what it was chosen
--   asr_confidence  how sure speech to text was of the words, from 0 to 1, as the client says
--   first_ms, token_ms      from the request to the first sentence, and to the model's first word, by the engine's clock
--   pause_ms ... voice_ms   the client's own times, as it reports them after a reply (turns/heard.py)
--   left_out        so many messages of the conversation did not go along, because it was too long
--   audio_*         the recording on the client, if the person chose to keep them: its name there, where the words stand in it, when it is deleted
CREATE TABLE IF NOT EXISTS turn_records (
    turn_id         TEXT PRIMARY KEY,
    kind            TEXT NOT NULL CHECK (kind IN ('voice', 'chat')),
    ref             TEXT NOT NULL,
    at              TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    ended_at        TIMESTAMPTZ,
    state           TEXT NOT NULL DEFAULT 'open' CHECK (state IN ('open', 'complete', 'interrupted', 'failed', 'stopped', 'unfinished')),
    route           TEXT,
    route_reason    TEXT,
    error_code      TEXT,
    asr_confidence  REAL CHECK (asr_confidence BETWEEN 0 AND 1),
    first_ms        INTEGER,
    token_ms        INTEGER,
    pause_ms        INTEGER,
    written_ms      INTEGER,
    sound_ms        INTEGER,
    network_ms      INTEGER,
    voice_ms        INTEGER,
    left_out        INTEGER,
    audio_path      TEXT,
    audio_start_ms  INTEGER,
    audio_end_ms    INTEGER,
    audio_until     TIMESTAMPTZ,
    trace_id        TEXT
);
CREATE INDEX IF NOT EXISTS turn_records_of ON turn_records (kind, ref, at);
CREATE INDEX IF NOT EXISTS turn_records_open ON turn_records (at) WHERE state = 'open';
CREATE INDEX IF NOT EXISTS turn_records_trace ON turn_records (trace_id);

-- ── what was there and gets one thing more ──────────────────────────────────
ALTER TABLE egress_log ADD COLUMN IF NOT EXISTS allowed_by_rule TEXT;      -- the rule that let it go (egress/rules.py): a code
ALTER TABLE memory_events ADD COLUMN IF NOT EXISTS turn_id TEXT;           -- the spoken turn or the question that caused it
CREATE INDEX IF NOT EXISTS memory_events_turn ON memory_events (turn_id) WHERE turn_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS ai_usage_trace ON ai_usage (trace_id) WHERE trace_id IS NOT NULL;

-- ── the machine ─────────────────────────────────────────────────────────────
-- One row a minute from each computer, also while nobody talks, and one at once for each change of its network. The computer writes it to a file of
-- its own first.
--   machine         mac_mini: the engine's. macbook: the client's
--   reason          sample, or change; `changed` says what: link, kind, address, router, internet, channel, access_point, audio_device
--   conversation_id, mode   the spoken conversation that was open, if one was
--   ollama_queue    model calls of the engine that wait for their first word. model_load_ms: the longest load of a model since the row before
--   audio_device    the kind of device (built-in, usb, bluetooth, virtual) and a short digest. Never its name
--   address_hash, access_point      short digests with a salt of that computer, so that a change shows. No network name, no address
--   peer_rtt_ms     there and back between the two computers, measured by the client
CREATE TABLE IF NOT EXISTS system_health (
    id              UUID PRIMARY KEY,
    sampled_at      TIMESTAMPTZ NOT NULL,
    machine         TEXT NOT NULL CHECK (machine IN ('mac_mini', 'macbook')),
    reason          TEXT NOT NULL CHECK (reason IN ('sample', 'change')),
    changed         TEXT[] NOT NULL DEFAULT '{}',
    conversation_id TEXT,
    mode            TEXT CHECK (mode IN ('voice', 'chat')),
    cpu_pct         REAL,
    gpu_pct         REAL,
    ram_mb          INTEGER,
    swap_mb         INTEGER,
    ollama_queue    INTEGER,
    model_load_ms   INTEGER,
    audio_device    TEXT,
    link_up         BOOLEAN,
    link_kind       TEXT CHECK (link_kind IN ('wifi', 'cable', 'other')),
    signal_dbm      INTEGER,
    channel         INTEGER,
    address_hash    TEXT,
    access_point    TEXT,
    router_ok       BOOLEAN,
    internet_ok     BOOLEAN,
    peer_rtt_ms     REAL
);
CREATE INDEX IF NOT EXISTS system_health_newest ON system_health (sampled_at DESC);
CREATE INDEX IF NOT EXISTS system_health_of ON system_health (conversation_id, sampled_at) WHERE conversation_id IS NOT NULL;

-- ── the summary ─────────────────────────────────────────────────────────────
-- Written when a conversation ends, however it ended. The numbers at once, by code. The words later, by the model on this machine, while nobody talks.
--   latency_*       what the person waited: by voice from their last word to the first sound where the client told it, else from the request to the
--                   first sentence
--   latency_drift_pct       the median of the last five minutes against that of the first five, in percent. Empty below ten minutes
--   silences_over_8s        answers that were waited for longer than that
--   interruptions_handled   of those that were tried, after how many the conversation went on
--   summary_text    of a typed conversation. A spoken one has its summary in summaries.overview
--   mood_tone       a few words on the tone of the talk. Only with VOXSCRIBE_CONVERSATION_TONE on. Nothing on health, no judgement of anybody
--   embedding       of the summary, for a search by meaning. Never of the transcript
CREATE TABLE IF NOT EXISTS conversation_summary (
    kind                  TEXT NOT NULL CHECK (kind IN ('voice', 'chat')),
    conversation_id       TEXT NOT NULL,
    made_at               TIMESTAMPTZ NOT NULL DEFAULT now(),
    turns_user            INTEGER,
    turns_vox             INTEGER,
    latency_p50_ms        INTEGER,
    latency_p95_ms        INTEGER,
    latency_max_ms        INTEGER,
    latency_drift_pct     REAL,
    silences_over_8s      INTEGER,
    interruptions_tried   INTEGER,
    interruptions_handled INTEGER,
    errors                INTEGER,
    searches              INTEGER,
    tokens_total          BIGINT,
    agents_spawned        JSONB NOT NULL DEFAULT '[]',
    words_at              TIMESTAMPTZ,
    words_tries           SMALLINT NOT NULL DEFAULT 0,
    topics                JSONB NOT NULL DEFAULT '[]',
    summary_text          TEXT,
    follow_ups            JSONB NOT NULL DEFAULT '[]',
    mood_tone             TEXT,
    embedding             vector(768),
    embedding_model       TEXT,
    PRIMARY KEY (kind, conversation_id)
);

-- ── one set of names for both ───────────────────────────────────────────────
CREATE OR REPLACE VIEW conversations AS
SELECT ref AS id, kind AS mode, began_at AS started_at, ended_at, round(extract(epoch FROM coalesce(ended_at, last_at) - began_at)::numeric, 1) AS duration_s,
       end_reason, client ->> 'version' AS app_version, coalesce(client ->> 'commit', engine_commit) AS commit_sha, replace(client ->> 'computer', '-', '_') AS device,
       nullif(concat_ws(' ', models #>> '{reply,name}', models #>> '{reply,digest}'), '') AS llm_model, models #>> '{speechToText,name}' AS asr_model,
       models #>> '{textToSpeech,name}' AS tts_model, models #>> '{turnDetector,name}' AS vad_model, models #>> '{wakeWord,name}' AS wake_model,
       persona_version, prompt_version, config_hash, test_run_id, travel_mode, client ->> 'app' AS app, engine_version, engine_commit, models, test, replayed
FROM conversation_records;

-- One row for each message. The times of one answer stand on Vox's row: pause_ms (silence until the turn was taken to be over), user_end_to_asr_ms (until
-- the words were written down), asr_to_first_token_ms, first_token_to_first_audio_ms. total_latency_ms is all of it, from the last word to the first sound;
-- for a chat from the question to the first words of the answer.
CREATE OR REPLACE VIEW conversation_messages AS
WITH said AS (
    SELECT 'voice' AS mode, t.meeting_id AS conversation_id, t.id AS turn_id, t.started_at::timestamptz AS heard_at,
           coalesce(p.played_at, t.ended_at)::timestamptz AS answered_at, t.user_text AS heard, p.text AS answer, coalesce(p.barge_in, false) AS interrupted, p.model,
           t.left_out AS taken_back, (SELECT a.good FROM ask_runs a WHERE a.turn_id = t.id ORDER BY a.created_at LIMIT 1) AS good
    FROM turns t
    LEFT JOIN LATERAL (SELECT r.text, r.barge_in, r.model, r.played_at FROM replies r WHERE r.meeting_id = t.meeting_id AND r.turn_n = t.turn_n
                       ORDER BY r.created_at LIMIT 1) p ON true
    UNION ALL
    SELECT 'chat', a.thread_id::text, a.id::text, a.created_at, a.finished_at, a.question, a.answer, a.interrupted, a.model, a.left_out, a.good
    FROM ask_runs a WHERE a.turn_id IS NULL AND a.modality = 'text'
)
SELECT s.turn_id || ':' || m.speaker AS id, s.mode, s.conversation_id,
       row_number() OVER (PARTITION BY s.mode, s.conversation_id ORDER BY s.heard_at, s.turn_id, m.place) AS seq,
       m.speaker, m.text, m.at AS created_at, s.turn_id,
       CASE WHEN s.mode = 'voice' AND m.place = 1 THEN s.heard END AS asr_text,
       CASE WHEN m.place = 1 THEN r.asr_confidence END AS asr_confidence,
       CASE WHEN m.place = 1 THEN r.audio_path END AS audio_path,
       CASE WHEN m.place = 1 THEN r.audio_start_ms END AS audio_start_ms,
       CASE WHEN m.place = 1 THEN r.audio_end_ms END AS audio_end_ms,
       m.place = 2 AND s.interrupted AS was_interrupted,
       CASE WHEN m.place = 2 THEN r.pause_ms END AS pause_ms,
       CASE WHEN m.place = 2 THEN r.written_ms END AS user_end_to_asr_ms,
       CASE WHEN m.place = 2 THEN r.token_ms END AS asr_to_first_token_ms,
       CASE WHEN m.place = 2 THEN greatest(0, r.sound_ms - coalesce(r.written_ms, 0) - r.token_ms) END AS first_token_to_first_audio_ms,
       CASE WHEN m.place = 2 THEN coalesce(r.pause_ms + r.sound_ms, r.first_ms) END AS total_latency_ms,
       CASE WHEN m.place = 2 THEN r.first_ms END AS first_sentence_ms,
       CASE WHEN m.place = 2 THEN u.tokens_in END AS tokens_in,
       CASE WHEN m.place = 2 THEN u.tokens_out END AS tokens_out,
       CASE WHEN m.place = 2 THEN round(100.0 * u.largest / nullif((CASE WHEN s.mode = 'voice' THEN c.models #>> '{reply,context}' ELSE c.models #>> '{answers,context}' END)::numeric, 0), 1) END
           AS context_used_pct,
       CASE WHEN m.place = 2 THEN r.left_out > 0 END AS context_truncated,
       CASE WHEN m.place = 2 THEN r.route END AS route,
       CASE WHEN m.place = 2 THEN r.route_reason END AS route_reason,
       CASE WHEN m.place = 2 THEN coalesce(r.error_code, u.error_code) END AS error_code,
       CASE WHEN m.place = 2 THEN u.retries END AS retries,
       CASE WHEN m.place = 2 AND s.good THEN 'up' WHEN m.place = 2 AND NOT s.good THEN 'down' END AS user_feedback,
       replace(s.turn_id, '-', '') AS trace_id,
       CASE WHEN m.place = 2 THEN s.model END AS model, r.state, s.taken_back
FROM said s
LEFT JOIN turn_records r ON r.turn_id = s.turn_id
LEFT JOIN conversation_records c ON c.kind = s.mode AND c.ref = s.conversation_id
LEFT JOIN LATERAL (SELECT sum(x.tokens_in) AS tokens_in, sum(x.tokens_out) AS tokens_out, max(x.tokens_in) FILTER (WHERE x.feature IN ('reply', 'ask')) AS largest,
                          count(*) FILTER (WHERE x.status = 'failed') AS retries, max(x.error_code) FILTER (WHERE x.status = 'failed') AS error_code
                   FROM ai_usage x WHERE x.trace_id = replace(s.turn_id, '-', '') AND x.kind = 'chat') u ON true
CROSS JOIN LATERAL (VALUES (1, 'user', s.heard, s.heard_at), (2, 'vox', s.answer, coalesce(s.answered_at, s.heard_at))) AS m (place, speaker, text, at)
WHERE m.place = 1 OR coalesce(m.text, '') <> '';

CREATE OR REPLACE VIEW conversation_tools AS
SELECT t.id, r.kind AS mode, r.ref AS conversation_id, t.turn_id, t.tool AS tool_name, t.args, nullif(concat_ws(', ', t.result_count || ' found', t.result_ref), '') AS result_summary,
       t.status, t.error_code, t.duration_ms, r.trace_id, t.called_at::timestamptz AS created_at
FROM tool_calls t JOIN turn_records r ON r.turn_id = t.turn_id;

-- Each fact that was read, added, changed or deleted, with the turn that caused it. A fact that is gone has no words any more.
CREATE OR REPLACE VIEW memory_changes AS
SELECT e.id || ':' || f.fact_id AS id, e.turn_id,
       CASE WHEN e.operation = 'read' THEN 'read' WHEN e.operation IN ('delete', 'expire') THEN 'delete' WHEN e.operation IN ('correct', 'confirm') OR i.supersedes_id IS NOT NULL THEN 'update'
            ELSE 'add' END AS action,
       f.fact_id, i.content AS fact_text, concat_ws(' ', e.actor, e.operation, e.source_kind) AS reason, e.at AS created_at
FROM memory_events e CROSS JOIN LATERAL unnest(e.item_ids) AS f (fact_id) LEFT JOIN memory_items i ON i.id = f.fact_id
WHERE e.operation IN ('read', 'write', 'correct', 'confirm', 'delete', 'expire')
UNION ALL
SELECT u.id || ':' || f.fact_id, coalesce(u.turn_id, u.run_id), 'read', f.fact_id, i.content, 'used in the answer', u.at
FROM memory_uses u CROSS JOIN LATERAL unnest(u.item_ids) AS f (fact_id) LEFT JOIN memory_items i ON i.id = f.fact_id;

-- What the agents did, for Vox as their chief: begun, on the way, handed over, done or failed.
CREATE OR REPLACE VIEW agent_events AS
SELECT a.id || ':spawned' AS id, a.session_id AS conversation_id, a.turn_id, 'coordinator' AS agent_name, 'spawned' AS event, a.request AS status_text, a.created_at
FROM agent_runs a
UNION ALL
SELECT a.id || ':ended', a.session_id, a.turn_id, coalesce(a.current_agent, 'coordinator'), CASE WHEN a.state IN ('failed', 'cancelled') THEN 'failed' ELSE 'done' END,
       coalesce(a.error_code, a.state), a.finished_at
FROM agent_runs a WHERE a.finished_at IS NOT NULL
UNION ALL
SELECT j.run_id || ':' || j.seq, a.session_id, a.turn_id, j.agent, 'handoff', j.outcome, j.at
FROM run_journal j JOIN agent_runs a ON a.id = j.run_id WHERE j.kind = 'handoff'
UNION ALL
SELECT w.id || ':spawned', w.thread_id::text, w.begun_by::text, 'work.' || w.kind, 'spawned', w.title, w.created_at
FROM works w
UNION ALL
SELECT w.id || ':now', w.thread_id::text, w.begun_by::text, 'work.' || w.kind, CASE WHEN w.state IN ('failed', 'stopped') THEN 'failed' WHEN w.state = 'done' THEN 'done' ELSE 'status' END,
       coalesce(nullif(w.reason, ''), nullif(w.doing, ''), w.state), coalesce(w.ended_at, w.started_at, w.created_at)
FROM works w WHERE w.state <> 'waiting'
UNION ALL
SELECT t.id || ':spawned', t.reply_to ->> 'thread', NULL, t.agent, 'spawned', t.goal, t.created_at
FROM agent_tasks t
UNION ALL
SELECT t.id || ':now', t.reply_to ->> 'thread', NULL, t.agent, CASE WHEN t.state IN ('failed', 'cancelled') THEN 'failed' WHEN t.ended_at IS NOT NULL THEN 'done' ELSE 'status' END,
       coalesce(t.error, t.step, t.status, t.state), coalesce(t.ended_at, t.started_at)
FROM agent_tasks t WHERE t.started_at IS NOT NULL OR t.ended_at IS NOT NULL;
