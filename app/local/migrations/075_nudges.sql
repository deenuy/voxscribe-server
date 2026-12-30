-- Nudges (VOX-AGT-025): one useful next step at a good moment. Tables, columns and an allowed value are only added.
--   nudges        each thing that was noticed, once: `dedupe_key` names the occasion, so a restart tells nothing twice
--     payload     its contract: reason, what it rests on (sources and digests), the words for the screen and for the ear, the answers.
--                 The words of a calendar entry or a promise stand here and in no log or event. Emptied after 30 days
--     status      waiting: not told yet. asking: a voice client was asked. delivered: told, and it stands on Home. briefing: it matters little
--                 and waits for the next brief. briefed: the brief had it. skipped: this kind comes less often. done, dismissed, never: the
--                 person's answer. expired, withdrawn: past its end, or not so any more
--     response    do, later, dismiss or never; empty: none
--     sample      the person asked to see what one is like: it counts for no limit and teaches nothing
--   nudge_prefs   each kind: switched on or off, how often (1 is always, 0.5 every second one), dismissals in a row
--   proactive_settings.nudge_spoken   whether a nudge may also be said aloud. Off until the person turns it on
CREATE TABLE IF NOT EXISTS nudges (
    id            UUID PRIMARY KEY,
    kind          TEXT NOT NULL CHECK (kind IN ('meeting_soon', 'time_to_leave', 'conflict', 'commitment_due', 'waiting_reply', 'free_block', 'errand')),
    dedupe_key    TEXT NOT NULL UNIQUE,
    priority      SMALLINT NOT NULL CHECK (priority BETWEEN 0 AND 100),
    payload       JSONB NOT NULL DEFAULT '{}',
    status        TEXT NOT NULL CHECK (status IN ('waiting', 'asking', 'delivered', 'briefing', 'briefed', 'skipped', 'done', 'dismissed', 'never', 'expired', 'withdrawn')),
    deliver_after TIMESTAMPTZ NOT NULL,
    expires_at    TIMESTAMPTZ NOT NULL,
    delivered_at  TIMESTAMPTZ,
    response      TEXT NOT NULL DEFAULT '' CHECK (response IN ('', 'do', 'later', 'dismiss', 'never')),
    sample        BOOLEAN NOT NULL DEFAULT FALSE,
    made_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS nudges_open ON nudges (deliver_after) WHERE status IN ('waiting', 'asking', 'delivered', 'briefing');
CREATE INDEX IF NOT EXISTS nudges_told ON nudges (delivered_at DESC) WHERE delivered_at IS NOT NULL;

CREATE TABLE IF NOT EXISTS nudge_prefs (
    kind      TEXT PRIMARY KEY,
    enabled   BOOLEAN NOT NULL DEFAULT TRUE,
    weight    REAL NOT NULL DEFAULT 1 CHECK (weight > 0 AND weight <= 1),
    credit    REAL NOT NULL DEFAULT 0,
    dismissed SMALLINT NOT NULL DEFAULT 0
);

ALTER TABLE proactive_settings ADD COLUMN IF NOT EXISTS nudge_spoken BOOLEAN NOT NULL DEFAULT FALSE;

ALTER TABLE notifications DROP CONSTRAINT IF EXISTS notifications_kind_check;
ALTER TABLE notifications ADD CONSTRAINT notifications_kind_check
    CHECK (kind IN ('reminder', 'timer', 'brief', 'interview', 'appointment', 'watch', 'routine', 'work', 'nudge'));
