-- Quiet days (VOX-RPL-018): days on which Vox makes no check-in. Tables and columns are only added.
--   quiet_days                        a day or a stretch of days, both ends in it, with a word of the person's for it
--   checkin_settings.quiet_weekdays   weekdays that are always quiet, Monday is 0
--   checkin_settings.back_on          the day the person said that they are back: it is not quiet, whatever weekday it is
CREATE TABLE IF NOT EXISTS quiet_days (
    id       UUID PRIMARY KEY,
    from_day DATE NOT NULL,
    to_day   DATE NOT NULL CHECK (to_day >= from_day),
    label    TEXT NOT NULL DEFAULT '',
    made_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
ALTER TABLE checkin_settings ADD COLUMN IF NOT EXISTS quiet_weekdays SMALLINT[] NOT NULL DEFAULT '{}';
ALTER TABLE checkin_settings ADD COLUMN IF NOT EXISTS back_on DATE;
