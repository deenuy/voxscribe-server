-- What a connector's tools said of themselves when they were approved (VOX-TLS-022 item 8). The release of the engine
-- approves a tool by the digest in connectors/catalog.py. When the server behind it changes a tool, it is not called until
-- the person has seen the change and approved that very version.
--
--   approved_by   'owner': the person pressed Approve for this digest. Only such a row lets a changed tool be used
--                 'release': the version that the catalog names, kept so that a later change can be shown beside it
--   definition    the tool as its server listed it: name, description and schemas. No argument and no answer

CREATE TABLE IF NOT EXISTS tool_definitions (
    tenant       TEXT,
    connector    TEXT NOT NULL,
    remote       TEXT NOT NULL,             -- the server's own name of the tool
    digest       TEXT NOT NULL,
    definition   JSONB NOT NULL,
    approved_by  TEXT NOT NULL CHECK (approved_by IN ('owner', 'release')),
    approved_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (connector, remote, digest)
);
