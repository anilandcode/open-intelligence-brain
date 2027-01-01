# Architecture

## Trust boundary

The application is a governed knowledge system, not a chat wrapper around a folder. Source text is untrusted data. It cannot approve itself, establish identity, change policy, or authorize a tool.

```mermaid
flowchart LR
    A[Source] --> B[Extraction]
    B --> C[Proposal]
    C --> D{Human review}
    D -->|approve exact wording| E[Canonical knowledge]
    D -->|reject| F[Audit history]
    E --> G[Search and grounded answers]
    A --> H[Exact evidence]
    H --> G
```

## Workspaces

A workspace is one company's Brain. It is the outermost boundary: every source,
proposal and approved item belongs to exactly one, and no query may read a row
without naming the workspace it is allowed to see.

- `workspaces`: stable company identity, unique slug, display name.
`workspace_grants`: which principal reaches which workspace, and with which
role (`owner`, `admin`, `member`). A principal is currently an opaque token,
not a person, because the local demo has no identity provider. That token is
never part of the shipped interface: the browser bundle is built without one and
the page asks for it at runtime, then sends it as `X-Brain-Token`. A token
compiled into the JavaScript would be readable by anyone who loaded the page, so
no `VITE_*` credential may exist.

Inside a workspace, `sensitivity` on the source is the second half of read
authority: `public` < `internal` < `private`, with a `member` ceiling of
`internal` and an `owner`/`admin` ceiling of `private`. Knowledge and proposals
carry no sensitivity column of their own and reach it through `source_id`, so a
child row can never disagree with its parent about how private it is. An
external retrieval engine's metadata filter narrows a query but does not
authorise it, so this check is applied on our read path, after the engine
answers.

Hashed API credentials may add a nullable `max_sensitivity` ceiling. The
effective read ceiling is the lower of the role ceiling and credential ceiling;
it never elevates a member to private access. `ReadScope.of(access)` carries
that intersection through REST, Mem0, and MCP reads. OAuth rows retain the
originating credential id and ceiling, and both token verification and refresh
check that the credential is still active.

Studio interviews, drafts and harness turns contain conversational text and
remain available under the existing role-based behavior. An explicit
credential ceiling below private hides those records without changing the
access of members or admins whose credentials have no ceiling.

`workspace_id` is stored on the root tables only — `sources`, `proposals`,
`knowledge`, `audit_events`. Child tables (`source_versions`, `source_spans`,
`proposal_evidence`, `knowledge_revisions`) are reached through their parent, so
a child can never disagree with its own parent about who owns it.

Reading is scoped by two things, never by one:

1. The workspace resolves the principal, so one company's token reads one
   company's rows and nothing else.
2. A record that exists in another workspace is reported as **404, not 403**,
   because confirming its existence would leak it.

Answers and search never fall back to another workspace: if the question has no
match in the caller's own workspace, the Brain abstains.

Exports are per workspace and carry the workspace id. A restore refuses a
backup that belongs to a different workspace rather than silently re-homing it
into the caller's. Moving a Brain is an explicit transfer instead: an owner or
admin of a new, empty workspace confirms the source workspace id, every row is
re-keyed with its citations, evidence and revisions intact, and grants, keys,
members, sessions and audit actor ids stay behind.

Restore and transfer treat only `token.*` audit actions as empty-workspace
metadata. Those access-management audit rows are retained; any other audit
action still blocks a restore or transfer into that workspace.

## Current components

- React/TypeScript web application with modular CSS architecture.
- FastAPI API with 50+ endpoints covering sources, proposals, knowledge, workspaces, events, turns, proactivity, studio, routines, and usage.
- SQLAlchemy persistence with SQLite locally and PostgreSQL in Compose.
- Deterministic extraction provider for offline reliability.
- Temporary-fact expiry suggestions are deterministic proposal metadata; reviewers confirm them, and expired knowledge remains in history but is excluded from current reads.
- Engine abstraction (`engine.py`) with `DeterministicEngine` (local, always available) and `SupermemoryEngine` (hosted, optional, using Supermemory's v5 API; self-hosted deployments require `supermemory-server` ≥ 0.0.9). Engine failures degrade to empty, never block reads.
- Harness layer: event intake (`harness.py`), deterministic triage with policy enforcement (`triage.py`), and turn orchestration with budgets, steering, suspension, and cooperative cancellation (`turns.py`).
- Workspace isolation (`access.py`) with role-based access control, sensitivity scoping, and expiring/scoped tokens.
- Full-text search (`retrieval.py`): SQLite FTS5/BM25 and a PostgreSQL expression GIN index rank approved wording, evidence excerpts, source titles, tags, and linked entity names and aliases. The derived `knowledge.search_text` powers PostgreSQL and the ILIKE fallback; both indexes stay in sync when knowledge or its links change. A stale `SEARCH_INDEX_VERSION` triggers a rebuild at boot. Ranked reads apply workspace and source sensitivity before selecting results. MCP search reports normalized relevance scores; keyword matches require more than question framing, and vector matches must clear a minimum cosine similarity.
- **Hybrid retrieval** (`embeddings.py` + `retrieval.py`): cosine similarity over compatible, current vectors is fused with the full-text rank via reciprocal-rank fusion. With embeddings enabled, approval embeds new knowledge, an opt-in background startup job fills missing or stale vectors, and admins can reindex on demand (`POST /api/v1/knowledge/reindex`). The default provider selection uses a configured, eligible OpenAI-compatible endpoint; local ONNX inference requires explicit opt-in and runs without credentials. Unavailable or disabled embeddings leave full-text and concept retrieval intact. The lexical `HashingEmbedder` is a test-only utility, not a semantic fallback.
- **Bi-temporal knowledge & Conflict Radar** (`models.py`, `services.py`, `retrieval.py`): canonical items track `valid_from`, `valid_to`, and `superseded_by` lineage. Append-only `knowledge_edges` store typed `updates`, `extends`, and `derives` history; updates supersede an item, extends preserves both current items, and derives is an inferred fact grounded in at least two approved premises. Inferred facts remain visibly marked and can only become canonical through review. Queries accept `as_of` (point-in-time historical search) and `include_superseded`. At ingestion, incoming proposals are checked against existing canonical knowledge on the same subject to surface `conflict_with_id` and `conflict_note` before approval.
- **Native AI extraction & exact-span gate** (`llm_extractor.py`): `LLMExtractionEngine` extracts structured candidate claims and enforces `verify_span` — every candidate's `source_excerpt` must exist verbatim in the raw source text with exact byte offsets (`start_offset`, `end_offset`) or be deterministically rejected.
- **Deterministic policy auto-approval** (`models.py`, `services.py`): per-workspace `WorkspacePolicy` (`GET/PUT /api/v1/workspaces/{slug}/policy`) selects `always_review`, `by_sensitivity`, `trusted_keys`, or `auto_approve_all`; type, critic, and conflict gates remain deterministic, and the legacy enabled flag stays synchronized. Only a human owner/admin can change the mode or mark an API key trusted. Mem0 adds follow the same policy and additionally need `reviews:write` to be auto-approved.
- **Knowledge graph** (`graph.py`): `GET /api/v1/graph` returns sources and approved knowledge with stored `updates`, `extends`, and `derives` edges, plus explicitly heuristic `sibling` and `similar` links. Stored edges are scope-narrowed to readable endpoints; inferred nodes are marked. The console Brain Graph view renders it.
- **Richer extraction** (`extraction.py`): semantic chunking (Supermemory `code-chunk` `ChunkOptions` strategy — boundary-respecting paragraph→sentence splits, size cap, overlap) plus summarize/tag fallbacks mirroring the hosted engine's derived shape. `add_source_version` enriches each proposal with a `summary` + `tags` for the reviewer — proposal metadata only, never canonical.
- **Model-written claims & relations** (`llm.py` + `claims.py`): with `BRAIN_LLM_BASE_URL` set (any OpenAI-compatible `/chat/completions`), intake asks the model for self-contained claims with verbatim quote checking against the source text. Strict term supersets can be proposed as `extends`; changed facts are proposed as `update` or `contradiction`. Approval alone stores canonical knowledge and typed edges.
- **Dreaming** (`dreaming.py`): source intake coalesces into a debounced, leased workspace run. Every pass deterministically annotates possible duplicates and refreshes pending relations; an optional model may add bounded inferred proposals from current canonical premises. Dreaming never approves proposals or writes canonical knowledge; without a model, only the deterministic steps run.
- **Entities** (`entities.py`): people, companies, projects and topics. Intake suggests them on each proposal (from the chat model, and by matching names and aliases the workspace already knows); the reviewer edits the list, and approval links the item to them (`knowledge_entities`). An entity is visible only through readable knowledge linked to it, so a name that appears only in private material never reaches a member; unlinked entities are visible to owners and admins. Reviewers can add, rename (the old name becomes an alias), and merge entities; each change is audited. `GET /api/v1/entities`, `GET /api/v1/knowledge?entity=`, the graph's `mentions` edges and the MCP `entity_profile` tool all read through the same rule.
- **Multi-item grounding** (`services.py`): when no single item covers a whole question, `answer_question` may cite up to three that together cover every topic term and number in it. All must be about one same named subject (a capitalised word in the question, or a known person, company or project, which may come from the source title or entity links), and each must add a term of its own. Any leftover term means the usual abstention. Candidates come from the caller's scoped search.
- **Written answers** (`answers.py`): `answer_question` still decides whether approved knowledge answers a question, reranking the matches by how much of the question each covers. With a chat model configured (`BRAIN_LLM_WRITE_ANSWERS`, on by default), the model writes the answer from those items only, citing item ids per sentence. Each sentence is checked: it must cite an item it was given, most of its content words must appear in the cited items, and every number must appear in them. Failing sentences are dropped and counted; if none survive, the answer quotes the approved statements as before.
- **Question test set** (`answer_eval.py`): owners and admins keep questions with known answers (the approved items a correct answer cites, or "should not answer"). A run asks each through `answer_question` and reports pass rate, recall@8, MRR, correct abstentions, false answers and questions whose expected items are gone. Runs are stored for comparison (`/api/v1/eval/*`), and `python -m brain.answer_eval <workspace>` prints the same report.
- **Keeping knowledge current** (`gardening.py`): approved items carry optional `as_of`, `review_by` and `expires_at` dates plus `last_reviewed_at`, all set by a reviewer and never by a model. A claim that looks time-sensitive (a price, owner, plan or "currently" statement, or flagged by the model) gets a review-by date `BRAIN_DEFAULT_REVIEW_DAYS` out when approved, and approving an update restarts its clock. Expired items stay in the Brain but are never cited as answers; due items are cited with a flag, and agents see both in `search_brain` and `context_pack`. The gardening report (due, expired, source changed, conflicts, duplicates, unused) is scoped like every read and can be sent weekly through Hermes (`docs/operations.md`).
- **Fact check and retiring** (`checkup.py`): `GET /api/v1/knowledge/checkup` lists canonical items with no `last_reviewed_at`, worst wording first, with the reasons and the full source sentence as an editable suggestion. That date is set by approving an item on its own, revising it or marking it reviewed, never by bulk or automatic approval. Retiring sets `status` to `retired`: every read that feeds search, answers, agents or the graph filters on `canonical` (or `canonical` and `superseded` for history), so the item drops out while its row, revisions and evidence remain. A retired item must be restored before it can be reviewed or revised.
- **Agent working memory** (`scratchpad.py`, `vectors.py`): `AgentNote` rows are per-author (the credential's preview), expire, and are excluded from every knowledge read; promoting one calls `create_source_with_proposals`. `search_sources` matches sentence spans of each readable source's latest version and labels a hit "approved" only when a canonical item's current revision rests on a span with the same text. On PostgreSQL with the `vector` extension, `ensure_pgvector` (run at startup) adds `knowledge.embedding_vec`, a trigger that mirrors `knowledge.embedding` into it, a backfill and an HNSW cosine index per dimension in use; `retrieval.vector_search` then ranks in SQL under the same scope clause as keyword search, inside a savepoint, and falls back to the in-process cosine path on any failure. A new embedding dimension gets its index at the next restart.
- **Today and the "couldn't answer" log** (`unanswered.py`): `/api/v1/chat` and MCP `ask_brain` pass every result to `record_answer`, which upserts an `UnansweredQuestion` keyed by the question's sorted significant terms when the answer is not grounded, and marks it answered when a later asking is. Recording never raises into the answer path. The log is owner/admin only because questions can name private things. `build_today` assembles the Overview's Today list from scoped reads (pending proposals, gardening, the log for admins, failing watches, recent sources and approvals, live agent notes).
- **Agent orchestrator** (`orchestrator.py`, `agents_registry.py`): `agent_definitions` is the per-workspace registry of the versioned built-in agents (Researcher, Summarizer, Verifier), each with a fixed tool-class list; `approval`, `canonical_write` and direct `external_write` are refused for every agent. A dispatch (`POST /api/v1/agent-runs`, MCP `agent_run_dispatch`) stores one root `agent_runs` row on a job with the routing decision (rule, reason, fallbacks) and one child row per planned agent; the plan is chosen by fixed rules at dispatch and never re-decided. A run reads through the intersection of the caller's role and sensitivity, the job's sensitivity and each agent's ceiling, re-resolved from the stored credential or user at execution so a revoked credential stops the run. The worker leases a root, records every delivery as an append-only `run_attempts` row, reuses completed child output after a restart, and commits each result only while it still holds the lease, so a duplicate delivery cannot write twice. Step, time, spend and fan-out budgets are enforced by the executor, not the agent. A finished run writes an unreviewed job checkpoint and artifact only; it never creates a proposal or canonical knowledge. Sending a draft outside goes through `staged_actions` and waits for a person's approval like any other write.
- **External workers and parallel sub-runs** (`work.py`, `orchestrator.py`): a dispatch may name `external_agents` (Researcher, Summarizer; never the Verifier, and only where the registry's `external_allowed` permits). When the orchestrator reaches such a step it marks the `agent_runs` row `executor = external`, releases the root to a waiting state and polls; an outside client holding `work:execute` and `memory:read` claims it (`POST /api/v1/agent-work/claim`, MCP `agent_work_claim`), renews with heartbeats, and reports a result. A claim is one atomic update, records a `run_attempts` row, and returns a random lease token whose SHA-256 alone is stored; heartbeat, result and release are fenced on that hash and an unexpired lease, so a worker that lost its lease cannot write, and a repeated result changes nothing. A worker sees only work whose run sensitivity its own credential may read, and every call re-resolves the dispatcher's authority, so a revoked dispatcher stops claimed work. A result is data, not authority: unknown fields are refused, Researcher evidence is rebuilt from canonical rows the run's scope can read, and Summarizer claims may cite only evidence the Researcher step produced; the built-in Verifier then checks the draft. An unclaimed step falls back to the built-in agent after `external_claim_timeout_seconds` when set. A Researcher question that decomposes into independent sub-questions fans out to depth-2 `agent_runs` rows (bounded by the fan-out budget); the orchestrator runs them at once on a bounded thread pool (`parallelism`), each on its own read-only session, charges one shared budget ledger, and commits every result itself under the root lease. A restart reuses finished sub-runs and retries only the unfinished ones.
- **Plugins** (`plugins/`): JSON manifests declare each plugin's services, tools and exact outbound hosts; tools carry a risk class (`read`, `write`, `destructive`, `external-send`) and a fixed handler. Plugins and services are off per workspace until an owner or admin enables them. Provider tokens for saved `connections` live in `vault_entries`, AES-GCM encrypted with workspace, user and connection associated data; the wrapping key may come from `BRAIN_VAULT_KEY`, `BRAIN_VAULT_KEYS`, OCI KMS, or the default private `~/.brain-vault-key` file (an explicitly configured `BRAIN_VAULT_KEY` wins). Tokens are refreshed server-side and never returned; transient provider failures preserve the active connection, while definitive OAuth rejection marks it for reconnect. Manifest-defined HTTP tools run through the bounded egress client and an active connection owned by the caller, or through an explicit grant scoped to the exact credential, connection and tool. Human tool discovery and detail share the unconnected-tool policy; API-key discovery and detail remain grant-bound. Reads require `tools:run` and return untrusted provider content; optional capture creates a private source with proposals, never canonical knowledge. Non-read tools require `reviews:write` and go through `staged_actions`; HTTP writes bind the staged payload to a deterministic rendered-request digest, and approval re-resolves the tool and requires the provider connection's owner. Unknown write outcomes are final and must be checked at the provider before any manual retry. Privacy-minimal `tool_calls` rows keep argument names and hashes, not values or results. Workspace-scoped `plugin_oauth_apps` hold encrypted client secrets with workspace/plugin-bound AAD; console credentials take precedence over `BRAIN_PLUGIN_OAUTH_CLIENTS`. OAuth plugins connect through `/api/v1/plugins/{id}/oauth/start` and the provider's redirect to `/oauth/callback`; the callback carries no Brain credential, so the single-use, hashed `oauth_states` row alone decides whose connection it creates. `sync.pull` tools run as `sync_jobs` in the worker: each pull lands through `create_source_with_proposals` or `add_source_version` with auto-approval off, and `synced_items` maps provider ids to sources so a changed item adds a version and a deleted source is not brought back.
- **Remote MCP plugins and proxy tools**: admins import remote servers into workspace-scoped `mcp_servers` / `mcp_server_tools`; the curated Connectors catalog installs fixed hosted HTTPS endpoints through provider OAuth dynamic client registration. Imported tools stay pending review and dynamic tools never enter the global plugin registry. Refresh hashes canonical tool definitions; changed definitions stop being runnable, and staged MCP writes pin the server, URL, remote name, arguments and definition hash until approval. Admin bulk enable only activates eligible pending-review tools without screening flags and compares the definition hash and screening state before each update. Only owner/admin OAuth callbacks refresh shared tool definitions; members can manage only their personal aliases. MCP reads use the bounded egress client and return trimmed, untrusted results. OAuth uses public PKCE clients and an RFC 8707 resource bound to the server URL; access and refresh tokens remain in the per-connection vault. The optional static-plugin HTTP proxy is synthesized only from declared hosts, uses existing connection scopes, and its separate service is off by default; reads run and writes require owner approval.
- **Model providers** (`model_router.py`, `model_providers_api.py`): each workspace may register an ordered chain of model endpoints with a pool of vault-sealed keys each. `llm.get_chat_model` and `engine.workspace_engine` resolve the chain under the caller's database session; a configured chain replaces the `BRAIN_LLM_*` endpoint rather than adding to it, so source text only goes where the workspace listed. Wire formats (OpenAI chat, OpenAI Responses, Anthropic Messages) are adapters keyed by `ModelProvider.kind`. Model output is still untrusted and becomes proposals only.
- **Provider triggers** (`plugins/triggers.py`, `triggers_api.py`): push watches and signed webhooks are opt-in. Google notifications contain no content and only set an idle/error sync job due; the worker fetches through the existing governed sync path. Landed items produce title-only provider events, which are never mentions or direct messages and remain quiet under the default channel policy. Calendar/Drive use HTTPS watch callbacks and Gmail uses an authenticated Pub/Sub push subscription; `watch_channels` store token hashes and Gmail account email. Webhook secrets are AES-GCM encrypted with workspace-bound associated data, shown once, signature-checked, and deduplicated in `webhook_deliveries`. See [Google push setup](google-push-setup.md).
- **Content connectors** (`connectors.py`, run as read tools of the content plugins): `POST /api/v1/connectors/{provider}/ingest` fetches documents from Google Drive, Notion, OneDrive, GitHub (`owner/repo/blob/branch/path` or Issue/PR), and Slack (`channel_id` / thread `ts`) and hands them to `create_source_with_proposals`, so external content becomes a source + proposals for human review — never canonical.
- **Chat export imports** (`chat_imports.py`): `POST /api/v1/import/chats/preview` inspects ChatGPT and Claude JSON/ZIP exports without writes; `POST /api/v1/import/chats` stages selected turns as transcript sources through `create_source_with_proposals`. Assistant turns are opt-in and imports do not auto-approve, so imported material remains a source and proposal until reviewed.
- **Encrypted backups & reviewed source deletion** (`services.py`): [Schema v4 workspace backups](export-format.md) support optional Fernet (AES-128-CBC + HMAC-SHA256) passphrase encryption with PBKDF2-HMAC-SHA256 (`POST /api/v1/export` with a JSON passphrase body, or `GET /api/v1/export` with the `X-Brain-Encryption-Passphrase` header for ASCII/Latin-1 passphrases; `POST /api/v1/restore/preview`; `POST /api/v1/restore`). Export query passphrases are rejected. Reviewed source deletion (`DELETE /api/v1/sources/{id}`) fails closed with HTTP 409 whenever canonical knowledge or revision history references the source.
- **Ecosystem SDKs, CLI & Mem0 shim** (`mem0_shim.py`, `sdks/python`, `sdks/typescript`): Drop-in `/v1/memories` compatibility router, Python SDK + `openbrain` CLI (`openbrain status|search|ask|ingest|import-chats|review|policy|reindex|export|graph|delete-source`), and TypeScript SDK.
- **Agent access** (`credentials.py`, `usage.py`): per-key sensitivity ceilings intersect role access; OAuth credentials are bound to their originating API key and are invalidated on revoke. `GET /api/v1/agents/activity` returns workspace-scoped, ceiling-filtered reads with non-secret actor labels. The Python SDK and `openbrain agents list|create|revoke|activity` manage keys and activity.
- **REST read scopes** (`access.py`, `main.py`): read routes require their operation scope (with `admin` as an override); existing scoped API keys are marked for legacy broad reads once and owners/admins can restrict them to their scopes.
- MCP HTTP adapter (`mcp_http.py`) exposing read-only tools (`search_brain` with `as_of`, `list_pending_reviews`, `get_knowledge`, `get_evidence`, `get_profile`, `build_context_package`, `list_entities`, `entity_profile`) over HTTP for remote agents. Every tool implementation takes an explicit `ReadScope` (`*_scoped` functions in `mcp_server.py`); the HTTP transport passes the resolved caller's scope, the stdio server passes the local owner scope.
- Hosted Streamable HTTP MCP (`mcp_hosted.py` + `mcp_oauth.py`) at `/mcp` with OAuth 2.1 (dynamic registration, paste-token consent, PKCE) and dual Bearer auth (OAuth tokens or raw Brain API keys). Read tools query canonical knowledge; `capture_source` is proposal-only intake (never canonical/approving). Per-key provider tools are discovered through `find_tools`; granted reads are labelled untrusted, and writes only stage for approval by the provider connection's owner. `connect_link` only opens the console and never starts OAuth. Approval stays in the console. DB-backed tokens survive Cloud Run scale-to-zero. A `mcp_connections` telemetry table records each client that authenticates (OAuth **or** direct bearer, labelled by user-agent) and `GET /api/v1/mcp/connections` exposes it to owners/admins — always with `token_preview`-masked principals, never a credential.
- Intelligence Studio (`studio.py`, `studio_api.py`) with guided interview sessions and draft builder.
- Background worker (`worker.py`) for durable turn processing with lease-based claiming.
- Decision provider interface (`decision.py`) with deterministic and Jev shadow adapters.
- Critic pass (`critic.py`) for evidence gap detection and quality signals on proposals.
- Daily routines (`routines.py`) for scheduled digest delivery.
- Usage tracking (`usage.py`) for knowledge citation and reuse analytics.
- Agent read activity (`UsageEvent.actor`) records a safe key preview, owner/user identity, or local MCP label; raw credentials are never stored.
- Held-out evaluation (`evaluation.py`) for Jev promotion decisions.
- Hermes messaging (`messaging.py`) for digest and alert delivery.
- Database migration support (`migrate.py`) for workspace, engine-link, and grant columns.
- Read-only stdio MCP server for compatible local agents.
- Optional virtual folders (`BRAIN_FS_ENABLED=true`): hosted and stdio
  `brain_shell` interpret a bounded, read-only command set over live scoped
  database records, without creating files or calling an engine. Knowledge,
  history, and raw sources remain separate; citations use immutable source
  versions and spans. Capture via MCP never auto-approves proposals.
- Single-image Dockerfile for Cloud Run deployment with Cloud Build configs
  (rollback path). The live home is an Oracle Always Free VM: Caddy TLS in
  front of `brain.trulyagentic.io` (console + API + MCP) and
  `bridge.trulyagentic.io` (the mcp-auth-bridge broker), with local
  PostgreSQL 18 on the same box.
- Self-hosted LLM proxy (`engine/`) for optional engine deployment.

### mcp-auth-bridge control plane

Open Brain drives a separate OAuth/tool broker (`mcp-auth-bridge`) over a
first-party service credential: `bridge_client.py` starts connect flows, redeems
the broker's single-use session as the signed-in user, lists connected accounts
(the broker masks all credential material), and executes staged tool calls
inside pinned MCP sessions. Approval is the only path to a write: a staged
action moves PENDING to EXECUTING by atomic conditional update, so a
double-clicked Approve is a 409, never a duplicate post. The integration is
optional and offline by default (`BRAIN_MAB_BRIDGE_URL` empty means 503).
Bridge accounts are owned by `user:<workspace_id>:<user_id>` for people and
`token:<workspace_id>:<credential_id>` for hashed API keys, so no two
credentials or workspaces share connected accounts. Legacy plaintext grants
have no credential id and get 403 `bridge_requires_api_key_or_session`.

## Tool platform hardening

- New provider credentials use envelope encryption: random DEKs seal tokens,
  and the active key from `BRAIN_VAULT_KEYS` (or optional OCI KMS) wraps each
  DEK. `BRAIN_VAULT_KEY` remains a backward-compatible single-key setting,
  including format-1 reads; new writes still use format 2 with its derived key
  id. Existing rows need no migration before they can be read.
- Workspace `tool_policies` are checked during discovery, execution, staging
  and approval. Approval re-checks the staged arguments against current rules.
- Provider text is screened for hidden controls and known injection patterns.
  Tool results keep advisory flag codes; flagged provider events are not
  investigated automatically.
- Read and stage budgets count `tool_calls` per workspace and credential or
  user, so limits work across API and worker processes.
- PostgreSQL RLS is optional (`BRAIN_DB_RLS=on`) and applies to the listed
  operational tables only. Request access resolution sets session-level
  `brain.workspace_id`; pool checkin clears it. The setting is off by default.

See [key rotation and RLS operations](security-hardening-ops.md) for deployment
and recovery procedures.

## Invariants

1. Raw sources, proposals, and canonical knowledge use different tables.
2. Only `POST /api/v1/proposals/{id}/approve` can create canonical knowledge.
3. The approval references one proposal and creates a new canonical ID.
4. A proposal cannot be approved twice.
5. Grounded answers query only `canonical` knowledge.
6. Every citation points to the original source ID, title, and exact excerpt.
7. The deterministic extractor does not pretend to be AI inference.
8. Every source change creates a new version and hash; old evidence remains addressable.
9. Every canonical wording change creates a new knowledge revision.
10. Optional providers must not become required for reading, review, or export.
11. Agent tools cannot approve proposals or mutate canonical knowledge.
12. Every source, proposal and approved item belongs to exactly one workspace.
13. No read crosses a workspace boundary; another workspace's record is reported as not found, never as forbidden.
14. Grounded answers and canonical search never fall back to another workspace: they abstain instead.
15. A backup carries its workspace and cannot be restored into a different one. Moving it to another workspace is a separate, admin-confirmed transfer into an empty workspace that re-keys every row and carries no credential.
16. Adding a workspace column never drops or rewrites existing provenance-bearing data.
17. No read returns a row above the caller's sensitivity ceiling. A record inside the caller's own workspace that they may not read is reported as not found, for the same reason as 13.
18. Every collection query is narrowed by a `ReadScope` carrying the caller's role, not by a bare `workspace_id` string.
19. Engine health is observed, not assumed. An engine that answers requests and accepts documents but derives nothing reports `degraded`, which is distinct from `unavailable`. Reachability is not usefulness: without this, a deployment with no model provider accepts every source, returns success, and produces an empty proposal queue with no signal that anything failed.
20. The readiness probe writes only to a dedicated healthcheck container, never a company's, and its result is cached because it sits on the overview request path.
21. The engine is an implementation, not a dependency. With nothing configured the product runs on deterministic local extraction and makes no network calls. A self-hosted engine needs no account or key from anyone, because it prints its own on first boot.
22. Engine-derived facts enter only as proposals, and each carries evidence — a source version at minimum — so an inference is never approved against a citation that does not exist.
23. Identity is an assertion from an identity provider, verified at the boundary before it becomes a row. Nothing in a request body, a query parameter, or model output can name a user or grant them access. A Google ID token (implicit `id_token` flow) is accepted only with the single-use nonce the server issued for that redirect (`POST /api/v1/auth/nonce`): its `nonce` claim must match, and login consumes the nonce, so a captured token cannot be replayed.
24. A human credential and a machine credential are not interchangeable. `users`/`workspace_members` describe people; `api_credentials` (and legacy `workspace_grants`) describe opaque machine keys. Neither may be substituted for the other, and an audit event says which class acted (`actor_kind`/`actor_id`).
25. Identity is optional. With no provider configured every read, review, and export works exactly as before on machine credentials alone (invariant 10).
26. A session secret is never stored — only its hash. A database read, an export, or a backup must not yield a usable credential. The same rule applies to machine API keys: only SHA-256 digests live in `api_credentials`.
27. Login grants identity, not reach. A session reaches a workspace only through `workspace_members`, resolved per request, so revoking a membership or deactivating a person takes effect immediately without touching an open session.
28. A request carries exactly one credential class. A session and a machine token travel in different headers and are never interchangeable; a request bearing both is refused rather than resolved by preference.
29. An audit event names a caller, and never a raw credential. `actor_kind` is `user`, `token`, or `system`; a `token` is recorded only as a non-recoverable preview, so an audit table can never become a store of live credentials. Work nobody asked for (engine derivation, startup backfill) records `system` rather than borrowing a human or a token that did not act.
30. Nothing may claim an actor it cannot name. Rows written before attribution existed resolve to `system`, not to a plausible person.
31. Machine credential scopes are real. Hashed `api_credentials` may carry a scope set; write and admin routes call `require_scope`. Empty/unrestricted means owner-class ops for that principal. Legacy `workspace_grants` remain operation-unrestricted for the bootstrap owner token only.
32. A hashed credential's optional `max_sensitivity` intersects, never raises, its role ceiling, and the same ceiling follows linked OAuth access and refresh tokens until revocation or expiry.
33. Read activity records only a non-secret actor label and is returned to owners/admins within the same workspace and readable sensitivity scope.

## Data model

- `workspaces`: one company, the outermost scoping boundary.
- `users`: a human identity, keyed on the identity provider's stable
  `(provider, provider_subject)` pair. Email is display metadata, never a key.
- `workspace_members`: a person's access to one workspace and the role they
  hold there — the human counterpart to a machine grant.
- `user_sessions`: one human sign-in. Stores only a SHA-256 hash of the session
  secret; the raw value exists solely in the login response. Proves WHO is
  asking and never grants reach on its own.
- `login_nonces`: single-use sign-in nonces for provider redirects. Stores only
  a SHA-256 hash and a short expiry; a login consumes its row.
- `workspace_grants`: legacy MACHINE principal (bootstrap owner token). Still
  accepted; free-form `scope` is listed only. Prefer `api_credentials`.
- `api_credentials`: preferred machine keys. Raw `brn_live_…` secret returned
  once; only SHA-256 `key_hash` is stored. Soft-revoke via `revoked_at`.
- `api_credential_scopes`: optional scope pins for a credential
  (`brain:read`, `brain:ask`, `sources:write`, `reviews:write`, `admin`, …).
- `sources`: stable source identity, original text, type, sensitivity, timestamp.
- `source_versions`: immutable content, SHA-256 hash, parser version, change note.
- `source_spans`: exact offsets, immutable excerpt, span hash, optional speaker.
- `proposals`: extracted candidate, rationale, exact excerpt, review state.
- `proposal_evidence`: exact source-version and span edge.
- `knowledge`: approved wording, evidence, version, approval timestamp.
- `knowledge_revisions`: append-only canonical wording history and provenance.
- `audit_events`: append-only domain event summary, each row naming who acted
  (`actor_kind`, `actor_id`) — see Invariant 29.
- `interview_sessions`: guided conversation metadata (topic, person, audience).
- `interview_questions`: ordinal questions with responses and extraction status.
- `drafts`: assembled output document (title, intent, audience).
- `draft_sections`: ordinal sections with content.
- `watch_channels`: provider watch identifiers, token hashes, sync job, expiry, and renewal state.
- `webhook_triggers`: owner-managed signed webhook metadata and encrypted secret.
- `webhook_deliveries`: accepted webhook delivery ids retained for a seven-day deduplication window.
- `draft_citations`: section-to-knowledge links for source mapping.

`migrate.add_workspace_columns` adds the workspace columns to an existing
database. `Base.metadata.create_all` creates missing tables but never alters an
existing one, so a deployment upgrading from a single-workspace schema needs the
migration before it can query the new column. It is additive and idempotent: it
never drops or rewrites a column, because `sources` and `knowledge` carry
provenance.

## Retrieval

The first release uses conservative keyword matching with simple token scoring. It returns an abstention when no approved item matches. This makes the trust workflow testable before introducing embeddings or rerankers.

Ranked search has two engine implementations behind one contract, selected by dialect: SQLite FTS5 (BM25) and PostgreSQL `tsvector` (ts_rank_cd). Both are regression-tested against the same corpus and questions on every push (`test_dialect_parity.py`, `test_restart_gate.py`), asserting equivalent recall, abstention decisions, sensitivity behaviour, and citation provenance. Ranking order need not be byte-identical — the two engines use different ranking models — but safety behaviour must be. The restart gate runs the full capture → approve → restart → search → grounded answer → citation lifecycle across two real application lifespans, because the ranked index is only built in `lifespan` and a broken one is indistinguishable from an empty one in any single-boot test.

Every read is scoped twice — once by workspace, once by sensitivity — before it
reaches a result, an answer, an agent tool, or the interface. See
`supermemory-core-spec.md` for the retrieval engine this is being built
towards.

Planned hybrid retrieval:

1. Authenticate and resolve the workspace.
2. Apply status, purpose, sensitivity, and temporal filters.
3. Combine full-text and local vector candidates.
4. Rerank only if evaluation demonstrates an improvement.
5. Expand permitted evidence and show conflicts.
6. Build a versioned context package.

## Provider boundary

Future generation, embedding, transcription, and Jev decision providers implement separate interfaces. Strict local mode must reject hosted requests before any network call. Provider failures cannot block access to existing knowledge.
