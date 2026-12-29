-- Files the engine keeps itself: sent to it by an app that runs on another machine (app/local/kept_files.py).
--
-- sources
--   digest   SHA-256 of the file. The same file is kept once, however often and under whatever name it is sent
--   bytes    its size
-- Both are NULL for what the engine only reads where it lies: a file or folder on its own disk, a web page.

ALTER TABLE sources ADD COLUMN IF NOT EXISTS digest TEXT;
ALTER TABLE sources ADD COLUMN IF NOT EXISTS bytes BIGINT;
CREATE UNIQUE INDEX IF NOT EXISTS sources_digest ON sources (digest) WHERE digest IS NOT NULL;
