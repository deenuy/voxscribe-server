-- How trace records reach the viewer, and what never did (VOX-OBS-003, VOX-OBS-010).
--
--   claimed_at     when the record was put into a request to the viewer. With exported_at NULL, nobody
--                  knows whether the viewer took it: the engine asks the viewer before it sends it again
--   trace_losses   records removed by age or size before the viewer had them, counted
--
-- A record is never changed after it is written. Only the two delivery marks move, and a trigger
-- refuses any other update.

ALTER TABLE trace_records ADD COLUMN IF NOT EXISTS claimed_at TIMESTAMPTZ;

CREATE INDEX IF NOT EXISTS trace_records_age ON trace_records (started_at);

CREATE TABLE IF NOT EXISTS trace_losses (
    reason  TEXT PRIMARY KEY,
    tenant  TEXT,
    n       BIGINT NOT NULL
);

CREATE OR REPLACE FUNCTION trace_records_only_marks() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF to_jsonb(NEW) - 'claimed_at' - 'exported_at' IS DISTINCT FROM to_jsonb(OLD) - 'claimed_at' - 'exported_at' THEN
        RAISE EXCEPTION 'a trace record is not changed after it is written'
            USING ERRCODE = 'restrict_violation';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER trace_records_no_change
    BEFORE UPDATE ON trace_records
    FOR EACH ROW EXECUTE FUNCTION trace_records_only_marks();
