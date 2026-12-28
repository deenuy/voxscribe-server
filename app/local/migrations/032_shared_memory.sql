-- Shared memory (ADR 0006, VOX-AGT-013, VOX-CTL-005). Reached only through
-- app/local/memory_store/store.py, which holds the rules on scope, trust and superseding.
--
-- The tenant boundary is the one every table has: the rows are in the tenant's own schema, which
-- the connection pool selects (app/local/tenancy.py). There is no row-level security beside it.
--
-- memory_items
--   scope          who it is about or for: person, tenant, agent (one role's own), shared (only by
--                  grant) or session. person, agent and session_id name which one
--   type           episodic, semantic (subject and predicate say what the fact is about),
--                  procedural, pinned_profile
--   content        the remembered words; NULL once deleted
--   content_hash   SHA-256 of the normalised content, to find a repeat; NULL once deleted
--   embedding      of the engine's embedding model, like source_chunks, with the model's name beside
--                  it; NULL until it is made. An item without one is still found by its words
--   trust          set from source_kind by the store, never by a caller
--   written_by     the role that wrote it; NULL when the owner or the engine did
--   root_id        the first item of its version chain (its own id for a first version)
--   supersedes_id  the version this one replaced
--   state          active; quarantined (waits for the owner); conflict (contradicts an active fact);
--                  superseded
--   confirmations  for a fact the engine drew from episodes: how often later episodes gave it again
--   cites          the episodes a fact was drawn from; a cited episode does not expire
--   consolidated_at  when an episode was last read for facts
--   deleted_at     the owner deleted it, or it expired: the row stays as a tombstone with no words, no subject, no
--                  source and no embedding, emptied in the same transaction
-- memory_grants    lets one role read another's items. Only the coordinator grants; scope_filter
--                  says which items. owner_approved is needed to share a routine
-- memory_events    one row per read, write and control. Identifiers, a digest salted with the item's
--                  id and the kind of source: never a remembered word
--
-- content is stored as it is, like a transcript. ADR 0006 asks for a key per tenant, so that destroying
-- the key also covers backups; that is not done here.

CREATE TABLE IF NOT EXISTS memory_items (
    id             UUID PRIMARY KEY,
    tenant         TEXT,
    scope          TEXT NOT NULL CHECK (scope IN ('person', 'tenant', 'agent', 'shared', 'session')),
    person         TEXT,
    agent          TEXT,
    session_id     TEXT,
    type           TEXT NOT NULL CHECK (type IN
                       ('episodic', 'semantic', 'procedural', 'pinned_profile')),
    subject        TEXT,
    predicate      TEXT,
    content        TEXT,
    content_hash   TEXT,
    embedding      vector(768),
    embedding_model  TEXT,
    trust          TEXT NOT NULL CHECK (trust IN
                       ('owner_asserted', 'user_stated', 'agent_inferred', 'external_untrusted')),
    source_kind    TEXT NOT NULL,
    source_ref     TEXT,
    written_by     TEXT,
    root_id        UUID NOT NULL,
    supersedes_id  UUID,
    state          TEXT NOT NULL CHECK (state IN
                       ('active', 'quarantined', 'conflict', 'superseded')),
    created_at     TIMESTAMPTZ NOT NULL,
    valid_from     TIMESTAMPTZ NOT NULL,
    valid_to       TIMESTAMPTZ,
    confirmed_at   TIMESTAMPTZ,
    confirmations  SMALLINT NOT NULL DEFAULT 0,
    cites          UUID[] NOT NULL DEFAULT '{}',
    consolidated_at  TIMESTAMPTZ,
    deleted_at     TIMESTAMPTZ,
    CHECK (deleted_at IS NOT NULL OR content IS NOT NULL),
    CHECK (scope NOT IN ('agent', 'shared') OR agent IS NOT NULL),
    CHECK (scope <> 'session' OR session_id IS NOT NULL)
);

CREATE INDEX IF NOT EXISTS memory_items_newest ON memory_items (created_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS memory_items_root ON memory_items (root_id);
CREATE INDEX IF NOT EXISTS memory_items_hash ON memory_items (content_hash);
CREATE INDEX IF NOT EXISTS memory_items_fact ON memory_items (subject, predicate)
    WHERE type = 'semantic';
CREATE INDEX IF NOT EXISTS memory_items_words ON memory_items USING GIN (to_tsvector('english', content));
CREATE INDEX IF NOT EXISTS memory_items_embedding ON memory_items USING HNSW (embedding vector_cosine_ops);
CREATE INDEX IF NOT EXISTS memory_items_unembedded ON memory_items (created_at)
    WHERE embedding IS NULL AND deleted_at IS NULL;

CREATE TABLE IF NOT EXISTS memory_grants (
    id              UUID PRIMARY KEY,
    tenant          TEXT,
    grantor         TEXT NOT NULL,
    grantee         TEXT NOT NULL,
    scope_filter    JSONB NOT NULL,      -- {"agent": whose items, "type": one type or absent}
    owner_approved  BOOLEAN NOT NULL DEFAULT FALSE,
    created_at      TIMESTAMPTZ NOT NULL,
    expires_at      TIMESTAMPTZ NOT NULL,
    revoked_at      TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS memory_events (
    seq           BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    id            UUID NOT NULL UNIQUE,
    tenant        TEXT,
    actor         TEXT NOT NULL,         -- owner, engine or the role
    operation     TEXT NOT NULL CHECK (operation IN
                      ('write', 'read', 'correct', 'confirm', 'delete', 'expire', 'export', 'grant',
                       'revoke')),
    item_ids      UUID[] NOT NULL DEFAULT '{}',
    grant_id      UUID,
    content_hash  TEXT,
    source_kind   TEXT,
    at            TIMESTAMPTZ NOT NULL
);
