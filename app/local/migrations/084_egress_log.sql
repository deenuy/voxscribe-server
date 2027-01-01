-- What left this machine (app/local/egress/): one row for each request to somebody else's computer, written BEFORE it is made. No row, no call.
--
--   kind           what it is for: web_search, page, job_board, google_maps, openstreetmap, weather, films, news, phone, connector, ...
--   destination    the host that is asked. For a service beside the engine that asks the internet for us, who is behind it
--   address        where exactly, without who signs in there and without what stands behind the question mark
--   sent           the exact text: what stood behind the question mark, and the body. A key is never in it ("[key]"), and a header is never written
--   chars, digest  how long it was and its SHA-256, so that a row can be checked and one that was cut (64 KiB) says so
--   cause          what it was done for, and cause_ref which one: turn (turns.id), ask (ask_runs.id), run (agent_runs.id), routine, watch, notice,
--                  work, agent.<name>. Empty: nobody said, such as a page of the app that looks whether a key works
--   session_id, turn_id     the spoken conversation and turn behind it, when there is one
--   outcome        answered, failed or stopped; empty when it is not known: the engine was stopped in the middle
--   test           done in the trial space (tenancy.TRIAL)
--
-- The words of a person can be in it, so it is theirs like a conversation is: erase and export have it by themselves (routers/data.py), and with
-- a conversation its rows go, by the triggers below, whoever deletes it. Written once: afterwards only the outcome is filled in, and words that
-- were forgotten are taken out.

CREATE TABLE IF NOT EXISTS egress_log (
    id           UUID PRIMARY KEY,
    at           TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    tenant       TEXT,
    kind         TEXT NOT NULL,
    destination  TEXT NOT NULL,
    method       TEXT,
    address      TEXT,
    sent         TEXT NOT NULL,
    chars        INTEGER NOT NULL CHECK (chars >= 0),
    digest       TEXT NOT NULL,
    cause        TEXT,
    cause_ref    TEXT,
    session_id   TEXT,
    turn_id      TEXT,
    test         BOOLEAN NOT NULL DEFAULT false,
    outcome      TEXT CHECK (outcome IN ('answered', 'failed', 'stopped')),
    status_code  INTEGER,
    error_code   TEXT,
    duration_ms  INTEGER CHECK (duration_ms >= 0),
    ended_at     TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS egress_log_newest ON egress_log (at DESC);
CREATE INDEX IF NOT EXISTS egress_log_cause ON egress_log (cause_ref) WHERE cause_ref IS NOT NULL;
CREATE INDEX IF NOT EXISTS egress_log_session ON egress_log (session_id) WHERE session_id IS NOT NULL;

CREATE OR REPLACE FUNCTION egress_log_written_once() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.id = OLD.id AND NEW.at = OLD.at AND NEW.kind = OLD.kind AND NEW.destination = OLD.destination AND (NEW.digest = OLD.digest OR NEW.digest = '') AND NEW.chars = OLD.chars
       AND (NEW.sent = OLD.sent OR NEW.sent = '[removed]') AND (NEW.address IS NOT DISTINCT FROM OLD.address OR NEW.address = '[removed]')
       AND (OLD.outcome IS NULL OR NEW.outcome IS NOT DISTINCT FROM OLD.outcome) THEN
        RETURN NEW;
    END IF;
    RAISE EXCEPTION 'egress_log is written once' USING ERRCODE = 'restrict_violation';
END;
$$;
CREATE OR REPLACE TRIGGER egress_log_no_change BEFORE UPDATE ON egress_log FOR EACH ROW EXECUTE FUNCTION egress_log_written_once();

-- A conversation that is deleted takes along what it sent out. A spoken one is a row of meetings, and since migration 060 also rows of ask_runs.
CREATE OR REPLACE FUNCTION egress_log_follows_meeting() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    DELETE FROM egress_log WHERE session_id = OLD.id;
    RETURN NULL;
END;
$$;
CREATE OR REPLACE TRIGGER egress_log_goes_with_meeting AFTER DELETE ON meetings FOR EACH ROW EXECUTE FUNCTION egress_log_follows_meeting();

CREATE OR REPLACE FUNCTION egress_log_follows_ask() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    DELETE FROM egress_log WHERE cause_ref = OLD.id::text OR OLD.turn_id IS NOT NULL AND turn_id = OLD.turn_id;
    RETURN NULL;
END;
$$;
CREATE OR REPLACE TRIGGER egress_log_goes_with_ask AFTER DELETE ON ask_runs FOR EACH ROW EXECUTE FUNCTION egress_log_follows_ask();
