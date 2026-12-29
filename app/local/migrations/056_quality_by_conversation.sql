-- Quality by conversation (VOX-OBS-011). A question of Ask and the model calls it made share one trace identifier
-- (the question's identifier without its dashes), so the page finds a question's calls by that value. This index only
-- bounds that look-up. It adds nothing else and changes no row.

CREATE INDEX IF NOT EXISTS ai_usage_trace ON ai_usage (trace_id) WHERE trace_id IS NOT NULL;
