-- A spoken yes or no (VOX-AGT-006 item 3). Which conversation and which turn decided a proposal, by
-- value; NULL when the app or the engine did. The receipt of an approved change names that turn, so the
-- gate lets that turn, and no other, say that the change was made.

ALTER TABLE proposals ADD COLUMN IF NOT EXISTS decided_session TEXT;
ALTER TABLE proposals ADD COLUMN IF NOT EXISTS decided_turn TEXT;
