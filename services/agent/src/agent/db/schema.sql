-- agent's tables on app-postgres. docs/schema.md is the signed-off column-level reasoning;
-- docs/architecture.md ("Persistence") is why the service is laid out this way.
--
-- Every statement is guarded (IF NOT EXISTS, or a DO $$ block checking the current state), so
-- `agent db init` is safe to rerun against any database, new or existing.
--
-- Unqualified table names on purpose: db/init.py applies this file as the `agent` role, whose
-- default search_path resolves "$user" to the `agent` schema it owns, not `public`. init.py
-- creates that role and schema before it runs this file.
--
-- user_id is the UUID auth issues at signup: a trusted plain column, not a foreign key. There is
-- no local users table, and agent never connects to auth's database.
--
-- Foreign keys keep the default NO ACTION: nothing cascades until retention and deletion are
-- decided (docs/schema.md, "Open items").

CREATE TABLE IF NOT EXISTS conversations (
    id               UUID          PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id          UUID          NOT NULL,
    persona          VARCHAR(50)   NOT NULL,
    title            VARCHAR(200),
    -- The seq of the first message still replayed after the history was last cut (PD-12, PD-32).
    -- NULL means never cut.
    history_cut_seq  INTEGER       CHECK (history_cut_seq >= 0),
    created_at       TIMESTAMPTZ   NOT NULL DEFAULT now(),
    updated_at       TIMESTAMPTZ   NOT NULL DEFAULT now()
);

-- The seq of the user message of the turn that last cut the history (PD-32, PD-35): replayed
-- messages below it go without their reasoning. NULL until the first cut. Added after the table,
-- so a database created before it gains the column on the next `agent db init`.
ALTER TABLE conversations ADD COLUMN IF NOT EXISTS
    history_reasoning_from_seq  INTEGER  CHECK (history_reasoning_from_seq >= 0);

CREATE INDEX IF NOT EXISTS idx_conversations_user_updated
    ON conversations (user_id, updated_at DESC);

-- AI-processing consent as an append-only log: the current policy is a user's latest row.
-- Created before runs, which reference it.
CREATE TABLE IF NOT EXISTS consent_changes (
    id            BIGSERIAL     PRIMARY KEY,
    user_id       UUID          NOT NULL,
    policy        VARCHAR(20)   NOT NULL
                  CHECK (policy IN ('off', 'local_only', 'cloud_allowed')),
    text_version  VARCHAR(50)   NOT NULL,
    set_at        TIMESTAMPTZ   NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_consent_changes_user_latest
    ON consent_changes (user_id, set_at DESC, id DESC);

-- Optional current choice. The allowed models come from Pedro's policy, which can change
-- independently of stored preferences.
CREATE TABLE IF NOT EXISTS pedro_model_preferences (
    user_id             UUID          PRIMARY KEY,
    catalogue_model_id  VARCHAR(100)  NOT NULL
);

-- messages.run_id and runs.user_message_id reference each other. messages is created first,
-- without its run_id foreign key, which is added below once runs exists.
CREATE TABLE IF NOT EXISTS messages (
    id               BIGSERIAL     PRIMARY KEY,
    conversation_id  UUID          NOT NULL REFERENCES conversations (id),
    seq              INTEGER       NOT NULL CHECK (seq >= 0),
    role             VARCHAR(20)   NOT NULL CHECK (role IN ('user', 'assistant', 'tool')),
    -- Ordered content blocks. Their shapes are validated in code (conversations/codec.py) on
    -- write and on read, not here.
    content          JSONB         NOT NULL CHECK (jsonb_typeof(content) = 'array'),
    content_version  SMALLINT      NOT NULL,
    run_id           BIGINT,
    incomplete       BOOLEAN       NOT NULL DEFAULT false,
    created_at       TIMESTAMPTZ   NOT NULL DEFAULT now(),
    UNIQUE (conversation_id, seq),
    CHECK ((role = 'user') = (run_id IS NULL))
);

CREATE TABLE IF NOT EXISTS runs (
    id                  BIGSERIAL     PRIMARY KEY,
    conversation_id     UUID          NOT NULL REFERENCES conversations (id),
    user_message_id     BIGINT        NOT NULL UNIQUE REFERENCES messages (id),
    consent_change_id   BIGINT        REFERENCES consent_changes (id),
    catalogue_model_id  VARCHAR(100),
    adapter             VARCHAR(50),
    prompt_hash         CHAR(64),
    page_context        JSONB,
    trace_id            BYTEA         CHECK (octet_length(trace_id) = 16),
    status              VARCHAR(20)   NOT NULL DEFAULT 'running'
                        CHECK (status IN ('running', 'completed', 'failed')),
    outcome             VARCHAR(64),
    started_at          TIMESTAMPTZ   NOT NULL DEFAULT now(),
    finished_at         TIMESTAMPTZ,
    CHECK ((status = 'running') = (outcome IS NULL)),
    CHECK ((status = 'running') = (finished_at IS NULL))
);

-- The preloaded results the turn showed with its message (PD-33): an array of
-- {tool, content, is_error, untrusted_paths, truncated}, content being the tool's JSON as a
-- string so jsonb can't change it. NULL when the turn showed none, because they matched the newest
-- copy in the replayed history. Shapes are validated in code (conversations/codec.py). Added after
-- the table, so a database created before it gains the column on the next `agent db init`.
ALTER TABLE runs ADD COLUMN IF NOT EXISTS
    preloaded  JSONB  CHECK (jsonb_typeof(preloaded) = 'array');

-- One running run per conversation, enforced here so two racing requests can't both start one.
CREATE UNIQUE INDEX IF NOT EXISTS idx_runs_one_running_per_conversation
    ON runs (conversation_id) WHERE status = 'running';
-- For the startup sweep of runs left running.
CREATE INDEX IF NOT EXISTS idx_runs_running_started
    ON runs (status, started_at) WHERE status = 'running';

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'messages_run_id_fkey'
          AND conrelid = 'messages'::regclass
    ) THEN
        ALTER TABLE messages
            ADD CONSTRAINT messages_run_id_fkey FOREIGN KEY (run_id) REFERENCES runs (id);
    END IF;
END
$$;

-- One row per model-call attempt, retries included: the consumption record. Written once.
CREATE TABLE IF NOT EXISTS model_calls (
    id                     BIGSERIAL     PRIMARY KEY,
    run_id                 BIGINT        NOT NULL REFERENCES runs (id),
    user_id                UUID          NOT NULL,
    trace_id               BYTEA         CHECK (octet_length(trace_id) = 16),
    span_id                BYTEA         CHECK (octet_length(span_id) = 8),
    step                   SMALLINT      NOT NULL CHECK (step >= 1),
    attempt                SMALLINT      NOT NULL CHECK (attempt >= 1),
    catalogue_model_id     VARCHAR(100)  NOT NULL,
    provider_model         VARCHAR(100)  NOT NULL,
    input_tokens           INTEGER       NOT NULL DEFAULT 0 CHECK (input_tokens >= 0),
    output_tokens          INTEGER       NOT NULL DEFAULT 0 CHECK (output_tokens >= 0),
    cache_read_tokens      INTEGER       NOT NULL DEFAULT 0 CHECK (cache_read_tokens >= 0),
    cache_write_tokens     INTEGER       NOT NULL DEFAULT 0 CHECK (cache_write_tokens >= 0),
    cache_write_1h_tokens  INTEGER       NOT NULL DEFAULT 0 CHECK (cache_write_1h_tokens >= 0),
    -- Unconstrained NUMERIC: the exact Decimal product, rounded only on display.
    cost_usd               NUMERIC       NOT NULL CHECK (cost_usd >= 0),
    pricing_version        VARCHAR(50)   NOT NULL,
    status                 VARCHAR(20)   NOT NULL CHECK (status IN ('ok', 'error', 'aborted')),
    stop_reason            VARCHAR(50),
    latency_ms             INTEGER       NOT NULL CHECK (latency_ms >= 0),
    started_at             TIMESTAMPTZ   NOT NULL,
    finished_at            TIMESTAMPTZ   NOT NULL,
    UNIQUE (run_id, step, attempt),
    CHECK (cache_write_1h_tokens <= cache_write_tokens)
);

CREATE INDEX IF NOT EXISTS idx_model_calls_user_finished
    ON model_calls (user_id, finished_at);

-- Row-level security. FORCE because the agent role owns these tables, and an owner skips RLS
-- otherwise. Every policy reads the transaction-local app.user_id that db/session.py sets; with
-- none set a table shows no rows and refuses inserts.
--
-- One policy per allowed command. A command with no policy matches no rows, so messages,
-- model_calls and consent_changes are append-only. Child tables check their owner through
-- conversations rather than a copied user_id.
--
-- DROP + CREATE rather than a guard: a rerun rewrites each policy to this file's definition.
-- ENABLE/FORCE are already idempotent. agent_cross_user (BYPASSRLS) and its grants are set up by
-- db/init.py, since this file runs as the agent role.

ALTER TABLE conversations ENABLE ROW LEVEL SECURITY;
ALTER TABLE conversations FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS conversations_select ON conversations;
CREATE POLICY conversations_select ON conversations FOR SELECT
    USING (user_id = NULLIF(current_setting('app.user_id', true), '')::uuid);
DROP POLICY IF EXISTS conversations_insert ON conversations;
CREATE POLICY conversations_insert ON conversations FOR INSERT
    WITH CHECK (user_id = NULLIF(current_setting('app.user_id', true), '')::uuid);
DROP POLICY IF EXISTS conversations_update ON conversations;
CREATE POLICY conversations_update ON conversations FOR UPDATE
    USING (user_id = NULLIF(current_setting('app.user_id', true), '')::uuid)
    WITH CHECK (user_id = NULLIF(current_setting('app.user_id', true), '')::uuid);

ALTER TABLE messages ENABLE ROW LEVEL SECURITY;
ALTER TABLE messages FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS messages_select ON messages;
CREATE POLICY messages_select ON messages FOR SELECT
    USING (conversation_id IN (
        SELECT id FROM conversations
        WHERE user_id = NULLIF(current_setting('app.user_id', true), '')::uuid));
DROP POLICY IF EXISTS messages_insert ON messages;
-- run_id must be a run of the same conversation: the foreign key alone ignores RLS.
CREATE POLICY messages_insert ON messages FOR INSERT
    WITH CHECK (conversation_id IN (
        SELECT id FROM conversations
        WHERE user_id = NULLIF(current_setting('app.user_id', true), '')::uuid)
        AND (run_id IS NULL
             OR run_id IN (
                 SELECT id FROM runs WHERE runs.conversation_id = messages.conversation_id)));

ALTER TABLE runs ENABLE ROW LEVEL SECURITY;
ALTER TABLE runs FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS runs_select ON runs;
CREATE POLICY runs_select ON runs FOR SELECT
    USING (conversation_id IN (
        SELECT id FROM conversations
        WHERE user_id = NULLIF(current_setting('app.user_id', true), '')::uuid));
DROP POLICY IF EXISTS runs_insert ON runs;
-- user_message_id must be a message of the same conversation: the foreign key alone ignores RLS,
-- and since the column is UNIQUE, a run claiming another conversation's message would also block
-- that conversation's own run.
CREATE POLICY runs_insert ON runs FOR INSERT
    WITH CHECK (conversation_id IN (
        SELECT id FROM conversations
        WHERE user_id = NULLIF(current_setting('app.user_id', true), '')::uuid)
        AND user_message_id IN (
            SELECT id FROM messages WHERE messages.conversation_id = runs.conversation_id));
DROP POLICY IF EXISTS runs_update ON runs;
CREATE POLICY runs_update ON runs FOR UPDATE
    USING (conversation_id IN (
        SELECT id FROM conversations
        WHERE user_id = NULLIF(current_setting('app.user_id', true), '')::uuid))
    WITH CHECK (conversation_id IN (
        SELECT id FROM conversations
        WHERE user_id = NULLIF(current_setting('app.user_id', true), '')::uuid));

ALTER TABLE model_calls ENABLE ROW LEVEL SECURITY;
ALTER TABLE model_calls FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS model_calls_select ON model_calls;
CREATE POLICY model_calls_select ON model_calls FOR SELECT
    USING (user_id = NULLIF(current_setting('app.user_id', true), '')::uuid
           AND run_id IN (SELECT id FROM runs));
DROP POLICY IF EXISTS model_calls_insert ON model_calls;
CREATE POLICY model_calls_insert ON model_calls FOR INSERT
    WITH CHECK (user_id = NULLIF(current_setting('app.user_id', true), '')::uuid
                AND run_id IN (SELECT id FROM runs));

ALTER TABLE consent_changes ENABLE ROW LEVEL SECURITY;
ALTER TABLE consent_changes FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS consent_changes_select ON consent_changes;
CREATE POLICY consent_changes_select ON consent_changes FOR SELECT
    USING (user_id = NULLIF(current_setting('app.user_id', true), '')::uuid);
DROP POLICY IF EXISTS consent_changes_insert ON consent_changes;
CREATE POLICY consent_changes_insert ON consent_changes FOR INSERT
    WITH CHECK (user_id = NULLIF(current_setting('app.user_id', true), '')::uuid);


ALTER TABLE pedro_model_preferences ENABLE ROW LEVEL SECURITY;
ALTER TABLE pedro_model_preferences FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS pedro_model_preferences_owner ON pedro_model_preferences;
CREATE POLICY pedro_model_preferences_owner ON pedro_model_preferences
    USING (user_id = NULLIF(current_setting('app.user_id', true), '')::uuid)
    WITH CHECK (user_id = NULLIF(current_setting('app.user_id', true), '')::uuid);

-- PD-28: the current answer language and the language used by each new model-backed run.
CREATE TABLE IF NOT EXISTS pedro_preferences (
    user_id UUID PRIMARY KEY,
    reply_language TEXT NOT NULL CHECK (reply_language IN ('en', 'pt'))
);

ALTER TABLE runs ADD COLUMN IF NOT EXISTS reply_language TEXT
    CHECK (reply_language IN ('en', 'pt'));

ALTER TABLE pedro_preferences ENABLE ROW LEVEL SECURITY;
ALTER TABLE pedro_preferences FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS pedro_preferences_select ON pedro_preferences;
CREATE POLICY pedro_preferences_select ON pedro_preferences FOR SELECT
    USING (user_id = NULLIF(current_setting('app.user_id', true), '')::uuid);
DROP POLICY IF EXISTS pedro_preferences_insert ON pedro_preferences;
CREATE POLICY pedro_preferences_insert ON pedro_preferences FOR INSERT
    WITH CHECK (user_id = NULLIF(current_setting('app.user_id', true), '')::uuid);
DROP POLICY IF EXISTS pedro_preferences_update ON pedro_preferences;
CREATE POLICY pedro_preferences_update ON pedro_preferences FOR UPDATE
    USING (user_id = NULLIF(current_setting('app.user_id', true), '')::uuid)
    WITH CHECK (user_id = NULLIF(current_setting('app.user_id', true), '')::uuid);
