# agent schema

**Signed off 2026-11-29 (PD-6, #153), implemented in PD-21 (#168)** as
[`src/agent/db/schema.sql`](../src/agent/db/schema.sql). PD-21 added the `reasoning` block and
`conversations.history_cut_seq`, agreed with the owner on 2026-11-30. PD-35 (#239) added
`conversations.history_reasoning_from_seq`, agreed with the owner on #168 on 2026-12-01. PD-33
(#234) added `runs.preloaded`, agreed with the owner on 2026-12-08. Per
[`../../../.claude/rules/data-schema.md`](../../../.claude/rules/data-schema.md), this document
describes what exists and has to keep matching that file. For *why the service is laid out
this way*, see [`architecture.md`](architecture.md) ("Persistence") and
[`observability.md`](observability.md) ("Fields PD-6's schema must hold"). This document turns
those conceptual entities into tables.

Seven tables, all user-owned and all under row-level security:

- `conversations`: a chat, pinned to a persona.
- `messages`: its ordered turns, with content as blocks.
- `runs`: one per user turn.
- `model_calls`: one per model-call attempt, the consumption record.
- `consent_changes`: each user's AI-processing consent, as an append-only log.
- `pedro_model_preferences`: each user's optional model choice.
- `pedro_preferences`: each user's answer language.

Decided with the owner while drafting (2026-11-28 and 2026-11-29):

- row-level security on every table;
- content blocks as a `JSONB` array;
- UUID ids for conversations and `BIGSERIAL` ids for the other original tables;
- consent as an append-only log;
- persona on `conversations` only;
- `page_context` and `consent_change_id` on `runs`;
- one running run per conversation, enforced by a partial unique index;
- messages, model calls and consent changes append-only, enforced by RLS;
- `agent_cross_user` with a column-level `UPDATE` on `runs` for the startup sweep;
- message roles `user`, `assistant`, `tool`;
- `CHECK` constraints on closed sets, app validation for open-ended values.

## Role and schema

Schema `agent` in `app-postgres`, owned by a non-superuser role `agent`. `agent db init` creates
both through the admin-role step `portfolio db init` uses (`APP_POSTGRES_ADMIN_DATABASE_URL`, see
[`../../portfolio/docs/deployment.md`](../../portfolio/docs/deployment.md)). The schema's owner
is the only role that can reach it, which fences it from `portfolio`'s tables and from theirs. Table
names are unqualified, because the `agent` role's `search_path` resolves `"$user"` first.

The same step creates:

- **`agent_cross_user`**: `BYPASSRLS`, for the two cross-user paths (see "Row-level security").
- **role and schema `phoenix`**, which Phoenix's own migrations fill. Nothing in `agent`'s schema
  references it: a span is exported later, or dropped (see "No `spans` table").

All of `agent`'s tables live in `app-postgres`. `user_id` is the UUID `auth` issues at signup,
stored as a trusted plain column with no foreign key, as in `portfolio`: there's no local `users`
table, and `agent` never connects to `auth`'s database.

## `conversations`

One row per chat.

| Column | Type | Notes |
|---|---|---|
| `id` | `UUID PRIMARY KEY DEFAULT gen_random_uuid()` | `web` puts it in URLs. A UUID doesn't reveal how many conversations exist or invite guessing a neighbour's id. RLS is what actually protects the rows, and this just makes guessing pointless. |
| `user_id` | `UUID NOT NULL` | The owner. Never changes, which is what makes the copy on `model_calls` safe. |
| `persona` | `VARCHAR(50) NOT NULL` | e.g. `'pedro'`. Pinned at creation (`architecture.md`, "Personas"). Validated against the persona registry in code, not a `CHECK`, like `portfolio`'s `accounts.broker`, so adding a persona isn't a migration. |
| `title` | `VARCHAR(200)` | Nullable. How a title gets set (by the user, or generated) isn't designed yet; see open items. |
| `created_at` | `TIMESTAMPTZ NOT NULL DEFAULT now()` | |
| `history_cut_seq` | `INTEGER CHECK (history_cut_seq >= 0)` | The `seq` of the first message still replayed after the history was last cut. `NULL` means never cut. Set by the driver when the context assembler reports a cut (PD-12, PD-32). See "The history cut point" below. |
| `updated_at` | `TIMESTAMPTZ NOT NULL DEFAULT now()` | Bumped by the service when a message is added, so "recent conversations" sorts by activity. |
| `history_reasoning_from_seq` | `INTEGER CHECK (history_reasoning_from_seq >= 0)` | The `seq` of the user message of the turn that last cut the history. Replayed messages below it go without their reasoning. `NULL` until the first cut. Written with `history_cut_seq`, in one `UPDATE` (PD-35). See "The history cut point" below. |

Indexes: `(user_id, updated_at DESC)` for "list my conversations".

**The history cut point** (agreed with the owner, 2026-11-30, PD-21). When the replayed history
outgrows its budget, it's cut once, down to half the budget, and every later turn starts at the
same message until the next overflow (PD-32, #228). Storing the cut means a turn reads it rather
than walking the whole history to recompute it. It's a `seq`, not a `messages.id`, because replay
is ordered by `seq`. It points at a message the driver has already written, but there's no foreign
key: `(conversation_id, seq)` isn't the target of one, and the cut only ever moves forward.
The service only accepts a cut on a `user` row. A cut on a `tool` row would replay a tool result
without the tool call it answers, which the provider refuses. A cut past the last message would
empty the history for good, since the cut can't move back.

`history_reasoning_from_seq` goes with it. A cut changes what comes before every turn it keeps,
which invalidates their signed reasoning, so from the turn that cuts on, the kept turns are
replayed without it. The column holds that turn's user message, so it's a `user` row at or after
`history_cut_seq`. Like the cut, it only moves forward, since reasoning once left out can't come
back. Both are `NULL` until the first cut and are written together. It was added after the table
(`ALTER TABLE ... ADD COLUMN IF NOT EXISTS`), so a database created before PD-35 gains it on the
next `agent db init`, and it's the last column in either case.

**Persona is stored here, not on each run.** A conversation is pinned to its persona, so a copy on
`runs` could never differ. `observability.md`'s field list had persona on `runs`. This proposal
moves it here.

## `messages`

One row per message in a conversation, in order.

| Column | Type | Notes |
|---|---|---|
| `id` | `BIGSERIAL PRIMARY KEY` | Internal. A span refers to content by this id (`observability.md`, "Never logged, never traced"). |
| `conversation_id` | `UUID NOT NULL REFERENCES conversations(id)` | |
| `seq` | `INTEGER NOT NULL CHECK (seq >= 0)` | Position in the conversation, from 0. `UNIQUE (conversation_id, seq)`. History is replayed in this order, not by `created_at`, because two messages written in the same transaction share a timestamp. |
| `role` | `VARCHAR(20) NOT NULL CHECK (role IN ('user', 'assistant', 'tool'))` | `tool` holds the tool results the app produced, kept apart from what the user typed. The normalized `Message` type has only `user` and `assistant`, with tool results in a `user` message as Anthropic's wire format has them, so the codec (`conversations/codec.py`) maps a `tool` row to a `user` `Message` holding only `tool_result` blocks, and back. This is a `CHECK` rather than app validation because `agent` defines this closed set itself and the runner branches on it, unlike a registry key. |
| `content` | `JSONB NOT NULL CHECK (jsonb_typeof(content) = 'array')` | The ordered content blocks: `text`, `tool_call`, `tool_result`, `reasoning`, and later `action_proposal`. Each is an object with a `type`. Shapes are validated by the codec's pydantic block models (`conversations/codec.py`) when the row is written and when it's read, not by Postgres. `action_proposal` is reserved: until proposal tools exist there's no type for it, and the codec refuses it. A `reasoning` block is `{"type": "reasoning", "provider": str, "payload": {...}}`; see "The `reasoning` block" below. A `tool_result` block is `{"type": "tool_result", "call_id": str, "content": str, "is_error": bool, "untrusted_paths": [str, ...], "truncated": bool}`; see "The `tool_result` block" below. |
| `content_version` | `SMALLINT NOT NULL` | The block-schema version the row was written with, so a later change to a block's shape can still read old rows. `1` at launch. Separate from each action proposal's own per-kind version. |
| `run_id` | `BIGINT REFERENCES runs(id)` | The run that produced this message. `NULL` for a `user` message, which is written before its run exists. |
| `incomplete` | `BOOLEAN NOT NULL DEFAULT false` | `true` when an assistant message was cut off (a disconnect, a tripped budget, the output-length limit), so the record shows what the user actually saw (`architecture.md`, "Failure isolation and limits"). |
| `created_at` | `TIMESTAMPTZ NOT NULL DEFAULT now()` | |

`CHECK ((role = 'user') = (run_id IS NULL))`: a user message has no producing run, and every other
message has one.

**What isn't stored here:**

- **Preloaded tool results** (v1: the holdings), in `messages`. They're fetched at the start of
  each turn (`tools-and-loop.md`, "Holdings are preloaded, not chosen"), and a turn that showed
  them stores them on its run, `runs.preloaded`, not as a message. A turn that didn't show them
  stores nothing, so the figures it used are the newest copy before it.
- **The system prompt.** `runs.prompt_hash` names it, and the versioned prompt file holds the
  text.

**The `tool_result` block** (decided with the owner, PD-12):

- `content` is the tool's own content, serialized as JSON (`tools/limits.py`'s `serialized`, the
  same bytes the size cap measured). It's never the labelled envelope the model was shown: rows
  would then depend on the envelope's format, and replay would take a stored string's labels on
  trust.
- `untrusted_paths` is the `ToolResult`'s list of untrusted fields, e.g.
  `["holdings[].account_label"]`, and `[]` when there are none. Replay labels those fields again,
  exactly as in the turn that ran the tool (`architecture.md`, "History replay"). Without it, a
  replayed result could only be labelled whole.
- `truncated` is the `ToolResult`'s flag: the tool dropped rows to stay under the size cap. Replay
  puts it in the envelope, so a partial result still says so turns later. Without it the model
  would be shown the same rows with no marker and could present them as complete. Only
  `truncated` is stored, not the live status: `is_error` already separates ok from failed, and a
  refusal's content carries its code.
- Both arrived before any row was written, so `content_version` stays `1`.

**The `reasoning` block** (agreed with the owner, 2026-11-30, PD-21):

- An assistant message is stored with its full content in the order the model produced it:
  reasoning, text and tool calls (the runner's `Step.assistant_content`). Claude's thinking blocks
  are signed and have to be sent back unchanged on later turns. Dropping them would make the model
  work its reasoning out again on every turn, at extra output cost (PD-13, #160).
- `provider` names the adapter that produced it. An adapter replays only its own provider's blocks.
- `payload` is the adapter's opaque `ReasoningBlock.payload`, stored as received and never reshaped.
  JSONB keeps its JSON value, not its bytes: key order and whitespace are normalized. That's enough,
  because the adapter re-serializes the payload into its request, and the signature is a string
  value inside it.
- It's content: it goes to the database, never to logs or spans.
- `content_version` stays `1`, because no rows existed when the block was added.

**Writing order, which avoids a circular foreign key:**

1. In one transaction: the user message (`run_id NULL`), then the run (`user_message_id` → it),
   with status `running`. The message can't be empty or only whitespace: the provider refuses an
   empty text block, so one stored row would break every later replay of the conversation.
2. As the run ends: the assistant and tool messages, each with `run_id`, and the run's final
   status.

`schema.sql` creates `messages` first and adds its `run_id` foreign key once `runs` exists.

**JSONB, not a `message_blocks` child table** (decided with the owner). A message is always read
and written whole, and history replay hands it straight to the `Message` type. A child table would
mostly be nullable columns, since a tool call, a tool result and a proposal have little in common,
and every read would need a join. The trade-off is that Postgres doesn't enforce block shapes. The
pydantic model does, at both ends.

## `runs`

One per user turn, written when the user's message is saved and updated when the turn ends.

| Column | Type | Notes |
|---|---|---|
| `id` | `BIGSERIAL PRIMARY KEY` | Internal, logged as `run=<id>`. |
| `conversation_id` | `UUID NOT NULL REFERENCES conversations(id)` | |
| `user_message_id` | `BIGINT NOT NULL UNIQUE REFERENCES messages(id)` | The message this run answers. `UNIQUE`: one run per user message. |
| `consent_change_id` | `BIGINT REFERENCES consent_changes(id)` | The consent row in force when the run was resolved. `NULL` means the user had never chosen, so the policy was the default `off`. That makes "what had this user agreed to when this ran" a lookup. It's why consent is a log. |
| `catalogue_model_id` | `VARCHAR(100)` | The model the consent check resolved to. `NULL` when none was resolved (`consent_required`, `no_permitted_model`, `provider_consent_required`, `model_unavailable`). Each attempt records its own model on `model_calls`. |
| `adapter` | `VARCHAR(50)` | e.g. `'anthropic'`. `NULL` when no model was resolved. |
| `prompt_hash` | `CHAR(64)` | SHA-256 hex of the persona prompt file's content (`architecture.md`, "Personas"). `NULL` only when the run ended before a prompt was assembled. |
| `page_context` | `JSONB` | The schema-validated page description `web` sent with the message (route, parameters, account filter). Kept so an answer about "this backtest" can be explained later. It's descriptive, holds no figures, and is `NULL` when `web` sent none. |
| `trace_id` | `BYTEA CHECK (octet_length(trace_id) = 16)` | The run's OpenTelemetry trace id, the link to Phoenix. A plain reference with no foreign key. `NULL` when tracing is off, because the API's invalid all-zero id would link to nothing. Tracing is off when no OTLP endpoint is configured (neither `OTEL_EXPORTER_OTLP_ENDPOINT` nor `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT`), the default, or when `OTEL_SDK_DISABLED=true`. |
| `status` | `VARCHAR(20) NOT NULL DEFAULT 'running' CHECK (status IN ('running', 'completed', 'failed'))` | A consent refusal or a tripped budget is `completed`: the run ended as designed, and `outcome` says how. The outcome fixes the status, checked in code: `answered`, `consent_required`, `no_permitted_model`, `provider_consent_required`, `model_unavailable` and `budget_exceeded:<which>` are `completed`, and `provider_unavailable`, `aborted`, `error:<type>` and `interrupted` are `failed`. |
| `outcome` | `VARCHAR(64)` | The `run_finished` outcome (`observability.md`, "Log lines"): `answered`, `budget_exceeded:<which>`, `consent_required`, `no_permitted_model`, `provider_consent_required`, `model_unavailable`, `provider_unavailable`, `aborted`, `error:<type>`, and `interrupted` from the startup sweep. Validated in code, because `<which>` and `<type>` are open-ended. |
| `started_at` | `TIMESTAMPTZ NOT NULL DEFAULT now()` | |
| `finished_at` | `TIMESTAMPTZ` | |
| `preloaded` | `JSONB CHECK (jsonb_typeof(preloaded) = 'array')` | The preloaded tool results (v1: the holdings) the turn showed with its message, so later turns replay them in place (PD-33). `NULL` when the turn showed none, because they matched the newest copy the history replays, or when the run ended before the preload ran. Written when the run closes, in the transaction that stores its messages. See "The `preloaded` value" below. Added with `ALTER TABLE ... ADD COLUMN IF NOT EXISTS`, so `agent db init` adds it to an existing database. |

Constraints and indexes:

- `CHECK ((status = 'running') = (outcome IS NULL))` and `CHECK ((status = 'running') =
  (finished_at IS NULL))`: a finished run always says how and when it finished.
- **`UNIQUE (conversation_id) WHERE status = 'running'`**, a partial unique index. It enforces "one
  concurrent run per conversation" (`architecture.md`, "Failure isolation and limits") in the
  database. A second message while a run is streaming fails its insert, so two requests racing
  past an application-level check can't both start a run.
- `(status, started_at) WHERE status = 'running'`, for the startup sweep.

**No token or cost totals.** They're SUMs over `model_calls` (`.claude/rules/consumption.md`).

### The `preloaded` value

An array with one object per preloaded tool, in the order the persona preloads them:
`{"tool": str, "content": str, "is_error": bool, "untrusted_paths": [str, ...], "truncated":
bool}`. It's the `tool_result` block's shape with the tool's name in place of a call id, since a
preloaded call has none. `content` is the tool's own content serialized as JSON, **as a string**,
never the envelope the model was shown, for the reasons the `tool_result` block gives. Holding it
as JSON inside jsonb would let jsonb reorder its keys and normalize its numbers, and the replay
would no longer be the bytes the model saw before its signed reasoning (`architecture.md`, "A
changed preload"). The codec (`conversations/codec.py`) validates the shape on write and on read,
and refuses an empty array: a turn that showed nothing stores `NULL`.

Rejected: *a hash of the previous preload on `conversations`*, the column the "treat a changed
preload like a cut" design needed. It would say that the holdings changed, but not what the model
was shown, so replay couldn't keep them in place.

## `model_calls`

One per call to a `ChatModel`, retries included, written as each attempt finishes. The fields and
the reasoning are in [`observability.md`](observability.md) ("Token accounting", "Cost",
"Fields PD-6's schema must hold"). This section fixes the types.

| Column | Type | Notes |
|---|---|---|
| `id` | `BIGSERIAL PRIMARY KEY` | |
| `run_id` | `BIGINT NOT NULL REFERENCES runs(id)` | |
| `user_id` | `UUID NOT NULL` | Copied from the conversation so the per-user daily budget, checked before every turn, doesn't join through `runs → conversations`. A conversation's owner never changes, so the copy can't go stale, and the RLS policy below rejects a row whose `run_id` isn't the user's own. |
| `trace_id` | `BYTEA CHECK (octet_length(trace_id) = 16)` | The `chat` span's trace. No foreign key. `NULL` when tracing is off (no OTLP endpoint configured, or `OTEL_SDK_DISABLED=true`; see `runs.trace_id`). |
| `span_id` | `BYTEA CHECK (octet_length(span_id) = 8)` | The `chat` span. `NULL` when tracing is off (no OTLP endpoint configured, or `OTEL_SDK_DISABLED=true`; see `runs.trace_id`). |
| `step` | `SMALLINT NOT NULL CHECK (step >= 1)` | The loop step, from 1. Step 0 is the preloaded tools, which make no model call. |
| `attempt` | `SMALLINT NOT NULL CHECK (attempt >= 1)` | `UNIQUE (run_id, step, attempt)`. |
| `catalogue_model_id` | `VARCHAR(100) NOT NULL` | |
| `provider_model` | `VARCHAR(100) NOT NULL` | The provider's own model name the catalogue entry mapped to. |
| `input_tokens` | `INTEGER NOT NULL DEFAULT 0 CHECK (input_tokens >= 0)` | Uncached input. |
| `output_tokens` | `INTEGER NOT NULL DEFAULT 0 CHECK (output_tokens >= 0)` | Thinking included. |
| `cache_read_tokens` | `INTEGER NOT NULL DEFAULT 0 CHECK (cache_read_tokens >= 0)` | |
| `cache_write_tokens` | `INTEGER NOT NULL DEFAULT 0 CHECK (cache_write_tokens >= 0)` | All TTLs. |
| `cache_write_1h_tokens` | `INTEGER NOT NULL DEFAULT 0 CHECK (cache_write_1h_tokens >= 0)` | The longer-retention subset (Anthropic 1-hour, OpenAI 12-hour). The catalogue model identifies the provider. `CHECK (cache_write_1h_tokens <= cache_write_tokens)`. |
| `cost_usd` | `NUMERIC NOT NULL CHECK (cost_usd >= 0)` | Unconstrained `NUMERIC` holds the exact `Decimal` product of integer counts and the catalogue's prices, so rounding happens only on display. A fixed scale would round every row and let the error add up across a month. |
| `pricing_version` | `VARCHAR(50) NOT NULL` | The catalogue pricing the cost was computed with. |
| `status` | `VARCHAR(20) NOT NULL CHECK (status IN ('ok', 'error', 'aborted'))` | |
| `stop_reason` | `VARCHAR(50)` | The normalized stop reason. `NULL` when the attempt didn't reach a stop. |
| `latency_ms` | `INTEGER NOT NULL CHECK (latency_ms >= 0)` | |
| `started_at` | `TIMESTAMPTZ NOT NULL` | |
| `finished_at` | `TIMESTAMPTZ NOT NULL` | The day a call belongs to, as a UTC day. |

Indexes: `(user_id, finished_at)` for the daily budget and `agent usage --user`. `run_id` is
covered by the unique key.

**`INTEGER`, not `BIGINT`, for counts.** One call's counts are bounded by a context window, which
is far below 2^31. Totals are SUMs, and Postgres returns `SUM(integer)` as `bigint`.

**Written once, never updated.** The RLS policies give this table no `UPDATE` or `DELETE` (below),
so a recorded spend can't be rewritten.

## `consent_changes`

One row per consent choice a user makes. Their current policy is their latest row, and a user
with no rows has the default, `off`.

| Column | Type | Notes |
|---|---|---|
| `id` | `BIGSERIAL PRIMARY KEY` | What `runs.consent_change_id` references. |
| `user_id` | `UUID NOT NULL` | |
| `policy` | `VARCHAR(20) NOT NULL CHECK (policy IN ('off', 'local_only', 'cloud_allowed'))` | `architecture.md`, "Consent and model routing". |
| `text_version` | `VARCHAR(50) NOT NULL` | The version of the consent text `web` showed when the user chose. |
| `set_at` | `TIMESTAMPTZ NOT NULL DEFAULT now()` | |

Indexes: `(user_id, set_at DESC, id DESC)`. The current policy is the first row in that order, and
`id` breaks a tie between two changes in the same instant.

**An append-only log, not one row per user** (decided with the owner). Overwriting would lose what
a user had agreed to when a past run sent their portfolio to a cloud provider. With a log, each run
points at the exact row in force. The table has no `UPDATE` or `DELETE` policy, so the database
enforces the append-only part.

## `pedro_model_preferences`

One optional row per user. No row means Pedro uses the first eligible model in his policy.
The user ID comes from a verified delegated token.

| Column | Type | Notes |
|---|---|---|
| `user_id` | `UUID PRIMARY KEY` | Auth's user ID, with no cross-database foreign key. |
| `catalogue_model_id` | `VARCHAR(100) NOT NULL` | A catalogue ID. The API validates it against Pedro's policy on write, and routing checks it again against the current policy and consent. |

Saving an explicit model upserts the row. Reset deletes the caller's row. The schema is
additive and requires no backfill. Historical runs already record the actual model selected.

## Row-level security

The same mechanism as `portfolio`'s (TA-6, [`../../portfolio/docs/schema.md`](../../portfolio/docs/schema.md),
"Row-level security"):

- Every table has `ENABLE` and `FORCE ROW LEVEL SECURITY`. `FORCE` is needed because `agent` owns
  the tables, and an owner skips RLS without it.
- Every policy compares against the session setting `app.user_id`, as
  `NULLIF(current_setting('app.user_id', true), '')::uuid`, which a per-user connection sets.
- No user set means no rows, and inserts fail with `InsufficientPrivilege`.

| Table | Rule | Commands |
|---|---|---|
| `conversations` | `user_id = <current>` | `SELECT`, `INSERT`, `UPDATE` (title, `history_cut_seq`, `history_reasoning_from_seq`, `updated_at`) |
| `messages` | `conversation_id IN (SELECT id FROM conversations WHERE user_id = <current>)`; on `INSERT`, also a non-null `run_id` is a run of the same conversation | `SELECT`, `INSERT` |
| `runs` | the same as `messages`; on `INSERT`, also `user_message_id` is a message of the same conversation | `SELECT`, `INSERT`, `UPDATE` (status, outcome, finished_at, trace_id) |
| `model_calls` | `user_id = <current> AND run_id IN (SELECT id FROM runs)` | `SELECT`, `INSERT` |
| `consent_changes` | `user_id = <current>` | `SELECT`, `INSERT` |
| `pedro_model_preferences` | `user_id = <current>` | `SELECT`, `INSERT`, `UPDATE`, `DELETE` |

- **Child tables check ownership through `conversations`**, not a copied `user_id`, for the
  reason `portfolio`'s schema gives. The subquery uses `conversations`' `user_id` index.
- **`model_calls` checks both.** Its own `user_id` serves the budget query. The `run_id IN (SELECT
  id FROM runs)` part (itself filtered by `runs`' policy) stops a row from claiming the user's id
  under another user's run, since a foreign-key check alone ignores RLS.
- **`runs` and `messages` check their cross-references the same way.** A run's `user_message_id`
  must be a message of the run's own conversation, and a message's `run_id` a run of its own
  conversation. Without that, a run could point at another user's message. Since
  `user_message_id` is `UNIQUE`, that would also block that user's own run from being written.
- **The columns listed under `UPDATE` are kept by the service, not the database.** A policy
  restricts rows, not columns, and the `agent` role owns the tables, so a column-level grant
  wouldn't bind it. The policies still stop an update from moving a row to another user.
- **No `DELETE` policy anywhere, and no `UPDATE` policy on the append-only tables.**
  With `FORCE`, a command that has no policy matches no rows. Messages, model calls and consent
  changes are therefore append-only in the database, not just by convention. A deletion flow, once
  decided, adds the policies it needs.

**`agent_cross_user`** (`BYPASSRLS`). Two paths need every user's rows:

- **`agent usage`** with no `--user` (`observability.md`, "Consumption report"): `SELECT` on
  `runs` and `model_calls` only.
- **The startup sweep**, in which `agent serve` marks runs left `running` past the wall-clock
  budget as `failed` / `interrupted`: a column-level `UPDATE (status, outcome, finished_at)` on
  `runs`.

That makes the role not quite read-only, unlike `portfolio_cross_user`. The column-level grant
keeps it to closing a run: it can't touch content, consent or spend. It has no schema of its own,
so `db init` sets its `search_path` to `agent`. It's named by `AGENT_CROSS_USER_DATABASE_URL`, given
only to `agent-api` (for the sweep) and to whoever runs the report.

**Not governed by RLS:** `TRUNCATE`, DDL, foreign-key checks, superusers and `agent_cross_user`.

## No `spans` table

Spans live in Phoenix, in the `phoenix` schema, under migrations Phoenix owns (PD-5,
`observability.md`, "Phoenix stores and shows the spans"). `runs.trace_id` and `model_calls`'
`trace_id`/`span_id` are plain references. Nothing here requires a span to exist, since the
batch processor can drop one.

## Evals write nothing here

The eval harness runs the same runner with an in-memory `UsageRecorder` and no conversation store
(`.claude/rules/consumption.md`, `conversation-recording.md`). Nothing in these tables comes from
an eval run.

## Rejected alternatives

- **A `message_blocks` child table**: see `messages`.
- **One consent row per user**: see `consent_changes`.
- **UUID keys everywhere.** They're wider keys and indexes on the highest-volume table
  (`model_calls`) for ids no URL ever shows.
- **`BIGSERIAL` for conversations too.** It matches `portfolio`, but a sequential id in a URL shows
  how many conversations exist.
- **Token and cost totals on `runs`.** A second copy of what `model_calls` already holds, which can
  disagree with it (`.claude/rules/consumption.md`).
- **A `spans` table filled by our own exporter**: rejected in PD-5 (`observability.md`,
  "Rejected alternatives").
- **Application-level filtering only, without RLS.** One query missing its `WHERE user_id` would
  show one user another's conversation, and conversation content includes their portfolio figures.

## Open items, carried forward rather than resolved here

- **Retention and deletion** (`architecture.md`, "Open questions"). Foreign keys use the default
  `NO ACTION`, so nothing cascades: a deletion flow has to delete children explicitly, and choosing
  `ON DELETE CASCADE` later is a migration. Whether `model_calls` rows outlive a deleted
  conversation, so spend stays countable, is part of that decision.
- **Conversation titles.** Who sets them, and whether a generated title costs a model call (which
  would then need a run of its own, since no model call runs without a recorded run).
- **Validating `user_id` against `auth`.** It's not checked at write time, the same open item as
  `portfolio`'s.

## Pedro reply language (PD-28)

`pedro_preferences` stores the current setting. `user_id` is a UUID primary key and uses
the verified auth subject without a cross-service foreign key. `reply_language` is non-null
text constrained to `en` or `pt`. A missing row resolves to English. Saving atomically upserts
the caller's row. Forced row-level security restricts select, insert and update to
`app.user_id`. The table has no delete policy or cross-user grants.

`runs.reply_language` is nullable text constrained to the same codes. It records the value used
to assemble a model-backed run alongside its prompt hash. Historical runs and runs refused before
model selection have null here. The initializer adds the table and column idempotently and
existing users need no backfill.
