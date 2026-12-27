# Data model and database schema

The API stores governed knowledge in relational tables declared in [the core models](../api/brain/models.py), [plugin models](../api/brain/plugins/models.py), and domain-local modules. The inventory below comes from `Base.metadata` and its ORM mappings after loading `brain.main:app`; it lists every registered table and every **declared** foreign key. SQL types, nullability, unique constraints and defaults are defined in the source models. Some runtime links are validated by application code rather than database foreign keys.

## Invariants

1. **Separate the three layers.** Raw sources are evidence. Proposals are reviewable candidates, not facts. Only the approval path can promote a new candidate into canonical knowledge, including policy-driven approvals that use the same service. Restore and transfer reconstruct previously governed records rather than approving model output. Model output cannot dictate workspace, ownership, review status, or permissions.
2. **Keep provenance.** Do not overwrite a source's content in place: capture changed content in a new `source_versions` row with a new hash. Version-specific spans preserve exact offsets and excerpts; proposal evidence and canonical revisions keep the links needed to trace a citation to the original text. Explicit deletion and redaction have dedicated flows.
3. **Keep both kinds of history.** `knowledge.valid_from` and `valid_to` describe when a fact is valid; `superseded_by` links replacement records when supplied. Approval and revision history record what the Brain knew and when it recorded it. Use the search query parameters `as_of` for valid time and `known_at` for system time. Changes to canonical wording append a `knowledge_revisions` record. Reviewer-managed record fields such as `as_of`, `review_by` and `expires_at` are distinct from the validity interval.
4. **Scope reads and writes to the workspace.** The authenticated caller determines the workspace, roles and credential scopes. Children without their own workspace column are reached through scoped parents. Source sensitivity further restricts reads; a machine key may narrow but not raise its role's sensitivity ceiling. An external search filter is not an authorization decision.
5. **Restore only after preview, into an empty workspace.** See [operations](operations.md) and the [export format](export-format.md) for portability and restore details. See [architecture](architecture.md) and [the working agreement](../AGENTS.md) for the complete invariants.

## Core relationships

The diagram shows selected physical relationships; see the inventory for all declared keys.

```mermaid
erDiagram
    workspaces ||--o{ workspace_members : grants
    users ||--o{ workspace_members : joins
    workspaces ||--o{ api_credentials : issues
    api_credentials ||--o{ api_credential_scopes : restricts
    workspaces ||--o| workspace_policies : governs
    workspaces ||--o{ sources : owns
    workspaces ||--o{ proposals : owns
    workspaces ||--o{ knowledge : owns
    workspaces ||--o{ audit_events : records
    sources ||--o{ source_versions : preserves
    source_versions ||--o{ source_spans : contains
    sources ||--o{ proposals : yields
    proposals ||--o| proposal_evidence : cites
    source_versions ||--o{ proposal_evidence : supplies
    source_spans o|--o{ proposal_evidence : pinpoints
    proposals ||--o| knowledge : approves
    sources ||--o{ knowledge : supports
    knowledge ||--o{ knowledge_revisions : records
    knowledge ||--o{ knowledge_entities : classifies
    entities ||--o{ knowledge_entities : groups
    knowledge ||--o{ knowledge_edges : relates
```

## Registered tables

A dash means the ORM declares no foreign key. Multiple columns in a primary-key cell form a composite key.

### Identity and access

| Table | ORM model | Primary key | Foreign keys | Purpose |
| --- | --- | --- | --- | --- |
| `workspaces` | `Workspace` | `id` | — | Top-level tenancy and policy boundary. |
| `users` | `User` | `id` | — | Human identities keyed by provider and stable subject. |
| `workspace_members` | `WorkspaceMember` | `id` | `user_id` → `users.id`, `workspace_id` → `workspaces.id` | A person's workspace role. |
| `user_sessions` | `UserSession` | `id` | `user_id` → `users.id` | Sign-in lifetime and hashed session token. |
| `workspace_grants` | `WorkspaceGrant` | `id` | `workspace_id` → `workspaces.id` | Legacy machine principals and workspace roles. |
| `api_credentials` | `ApiCredential` | `id` | `owner_user_id` → `users.id`, `workspace_id` → `workspaces.id` | Hashed machine keys, workspace, revocation and trust settings. |
| `api_credential_scopes` | `ApiCredentialScope` | `credential_id`, `scope` | `credential_id` → `api_credentials.id` | Operation scopes attached to machine keys. |
| `workspace_policies` | `WorkspacePolicy` | `id` | `workspace_id` → `workspaces.id` | Deterministic workspace capture and approval policy. |

### Core memory and provenance

| Table | ORM model | Primary key | Foreign keys | Purpose |
| --- | --- | --- | --- | --- |
| `sources` | `Source` | `id` | `workspace_id` → `workspaces.id` | Stable raw content identity, original text and sensitivity. |
| `source_versions` | `SourceVersion` | `id` | `source_id` → `sources.id` | Immutable captures with content hashes and parser metadata. |
| `source_spans` | `SourceSpan` | `id` | `source_version_id` → `source_versions.id` | Offsets, hashes and exact excerpts from source versions. |
| `proposals` | `Proposal` | `id` | `conflict_with_id` → `knowledge.id`, `source_id` → `sources.id`, `workspace_id` → `workspaces.id` | Candidate claims, conflicts and review decisions. |
| `proposal_evidence` | `ProposalEvidence` | `proposal_id` | `proposal_id` → `proposals.id`, `source_span_id` → `source_spans.id`, `source_version_id` → `source_versions.id` | Evidence link from a proposal to a version and optional exact span. |
| `knowledge` | `Knowledge` | `id` | `proposal_id` → `proposals.id`, `source_id` → `sources.id`, `superseded_by` → `knowledge.id`, `workspace_id` → `workspaces.id` | Approved statements, lifecycle, time validity and retrieval fields. |
| `knowledge_revisions` | `KnowledgeRevision` | `id` | `knowledge_id` → `knowledge.id`, `source_id` → `sources.id`, `source_span_id` → `source_spans.id`, `source_version_id` → `source_versions.id` | Canonical wording history with source/version/span provenance. |
| `knowledge_edges` | `KnowledgeEdge` | `id` | `from_knowledge_id` → `knowledge.id`, `proposal_id` → `proposals.id`, `to_knowledge_id` → `knowledge.id`, `workspace_id` → `workspaces.id` | Explicit relationships between knowledge records. |
| `entities` | `Entity` | `id` | `workspace_id` → `workspaces.id` | Workspace names and aliases used to organize knowledge. |
| `knowledge_entities` | `KnowledgeEntity` | `knowledge_id`, `entity_id` | `entity_id` → `entities.id`, `knowledge_id` → `knowledge.id` | Many-to-many links between approved knowledge and entities. |
| `audit_events` | `AuditEvent` | `id` | `workspace_id` → `workspaces.id` | Actor-attributed domain audit records. |
| `dream_runs` | `DreamRun` | `id` | `workspace_id` → `workspaces.id` | Debounced background memory maintenance runs and results. |
| `agent_notes` | `AgentNote` | `id` | `promoted_source_id` → `sources.id`, `workspace_id` → `workspaces.id` | Expiring agent scratch notes, optionally promoted to sources. |
| `eval_questions` | `EvalQuestion` | `id` | `workspace_id` → `workspaces.id` | Ground-truth answer evaluation questions. |
| `eval_runs` | `EvalRun` | `id` | `workspace_id` → `workspaces.id` | Recorded evaluation runs and results. |
| `unanswered_questions` | `UnansweredQuestion` | `id` | `workspace_id` → `workspaces.id` | Questions without adequate evidence, with dismissal state. |

### Execution, jobs, agents and timeline

| Table | ORM model | Primary key | Foreign keys | Purpose |
| --- | --- | --- | --- | --- |
| `jobs` | `Job` | `id` | `workspace_id` → `workspaces.id` | Long-running workspace jobs and handoff state. |
| `job_checkpoints` | `JobCheckpoint` | `id` | `job_id` → `jobs.id` | Incremental job checkpoints for resume. |
| `job_artifacts` | `JobArtifact` | `id` | `job_id` → `jobs.id` | Content and evidence references attached to jobs. |
| `agent_definitions` | `AgentDefinition` | `id` | `workspace_id` → `workspaces.id` | Workspace configuration for available agent roles. |
| `agent_runs` | `AgentRun` | `id` | `job_id` → `jobs.id`, `parent_run_id` → `agent_runs.id`, `workspace_id` → `workspaces.id` | Dispatched agent runs, status and parent-run lineage. |
| `run_attempts` | `RunAttempt` | `id` | `run_id` → `agent_runs.id` | Individual execution attempts for a run. |
| `episodic_events` | `EpisodicEvent` | `id` | `job_id` → `jobs.id`, `knowledge_id` → `knowledge.id`, `revision_id` → `knowledge_revisions.id`, `source_id` → `sources.id`, `workspace_id` → `workspaces.id` | Timeline entries linking jobs, sources and approved knowledge/revisions. |

### Harness, events and turns

| Table | ORM model | Primary key | Foreign keys | Purpose |
| --- | --- | --- | --- | --- |
| `brain_events` | `BrainEvent` | `id` | `workspace_id` → `workspaces.id` | Incoming normalized events. |
| `turns` | `Turn` | `id` | `event_id` → `brain_events.id`, `workspace_id` → `workspaces.id` | Execution lifecycle for an event or work item, including lease state. |
| `work_items` | `WorkItem` | `turn_id` | `knowledge_id` → `knowledge.id`, `source_version_id` → `source_versions.id`, `turn_id` → `turns.id`, `workspace_id` → `workspaces.id` | Assigned goals and optional source/knowledge references. |
| `turn_steps` | `TurnStep` | `id` | `turn_id` → `turns.id` | Recorded steps in a turn. |
| `worker_heartbeat` | `WorkerHeartbeat` | `queue` | — | Worker liveness per queue. |
| `proactivity_settings` | `ProactivitySetting` | `id` | `workspace_id` → `workspaces.id` | Per-workspace channel triage policy. |

### Studio

| Table | ORM model | Primary key | Foreign keys | Purpose |
| --- | --- | --- | --- | --- |
| `interview_sessions` | `InterviewSession` | `id` | `source_id` → `sources.id`, `workspace_id` → `workspaces.id` | Interview metadata and resulting source link. |
| `interview_questions` | `InterviewQuestion` | `id` | `session_id` → `interview_sessions.id` | Ordered questions, responses and extraction state. |
| `drafts` | `Draft` | `id` | `workspace_id` → `workspaces.id` | Workspace draft document metadata. |
| `draft_sections` | `DraftSection` | `id` | `draft_id` → `drafts.id` | Ordered draft content. |
| `draft_citations` | `DraftCitation` | `id` | `knowledge_id` → `knowledge.id`, `section_id` → `draft_sections.id` | Links from draft sections to approved knowledge. |

### Plugins, connectors, vault and policies

| Table | ORM model | Primary key | Foreign keys | Purpose |
| --- | --- | --- | --- | --- |
| `connector_watches` | `ConnectorWatch` | `id` | `workspace_id` → `workspaces.id` | Provider folder watches for the connector intake path. |
| `watched_documents` | `WatchedDocument` | `id` | `source_id` → `sources.id`, `watch_id` → `connector_watches.id` | Watch-to-source mapping for tracked provider documents. |
| `plugins` | `Plugin` | `id` | `workspace_id` → `workspaces.id` | Workspace plugin enablement and configuration. |
| `plugin_tools` | `PluginTool` | `name` | — | Tool catalog schema entries. |
| `connections` | `PluginConnection` | `id` | `workspace_id` → `workspaces.id` | Workspace provider connections. |
| `plugin_oauth_apps` | `PluginOAuthApp` | `id` | `workspace_id` → `workspaces.id` | Workspace provider OAuth application configuration. |
| `vault_entries` | `VaultEntry` | `connection_id` | `connection_id` → `connections.id`, `workspace_id` → `workspaces.id` | Protected provider credentials by connection. |
| `oauth_states` | `OAuthState` | `state_hash` | `workspace_id` → `workspaces.id` | Hashed, expiring provider OAuth handoff state. |
| `sync_jobs` | `SyncJob` | `id` | `connection_id` → `connections.id`, `workspace_id` → `workspaces.id` | Provider sync schedules, cursors and state. |
| `synced_items` | `SyncedItem` | `id` | `sync_job_id` → `sync_jobs.id` | Provider items seen by a sync job. |
| `watch_channels` | `WatchChannel` | `id` | `workspace_id` → `workspaces.id` | Provider push watch identifiers, verification metadata and expiry. |
| `webhook_triggers` | `WebhookTrigger` | `id` | `workspace_id` → `workspaces.id` | Workspace webhook configuration and protected signing secret. |
| `webhook_deliveries` | `WebhookDelivery` | `id` | `trigger_id` → `webhook_triggers.id` | Accepted delivery identifiers for deduplication. |
| `tool_calls` | `ToolCall` | `id` | `workspace_id` → `workspaces.id` | Execution/audit records for connected tool calls. |
| `tool_grants` | `ToolGrant` | `id` | `workspace_id` → `workspaces.id` | Per-credential grants for a specific tool on a specific provider connection. |
| `tool_policies` | `ToolPolicy` | `id` | `workspace_id` → `workspaces.id` | Workspace rules for connected-tool access and staging, including recipient-domain and caller constraints. |
| `staged_actions` | `StagedAction` | `id` | — | Pending and resolved external actions subject to review. |
| `model_providers` | `ModelProvider` | `id` | — | Workspace model endpoints in fallback order. |
| `model_provider_keys` | `ModelProviderKey` | `id` | `provider_id` → `model_providers.id` | Vault-sealed API keys for a model endpoint. |
| `mcp_servers` | `McpServer` | `id` | `workspace_id` → `workspaces.id` | Workspace registrations for remote MCP servers. |
| `mcp_server_tools` | `McpServerTool` | `id` | `server_id` → `mcp_servers.id`, `workspace_id` → `workspaces.id` | Discovered tools and workspace reviews for each remote server. |

### Hosted MCP OAuth and connections

| Table | ORM model | Primary key | Foreign keys | Purpose |
| --- | --- | --- | --- | --- |
| `mcp_oauth_clients` | `McpOAuthClient` | `client_id` | — | Registered OAuth client metadata. |
| `mcp_oauth_pending` | `McpOAuthPending` | `id` | — | Pending authorization and consent requests. |
| `mcp_oauth_codes` | `McpOAuthCode` | `code` | — | One-time authorizations awaiting token exchange. |
| `mcp_oauth_tokens` | `McpOAuthTokenRow` | `token_hash` | — | Hashed access and refresh tokens with scope/credential context. |
| `mcp_connections` | `McpConnection` | `id` | — | Observed hosted MCP client connections and activity. |

### Profile and usage

| Table | ORM model | Primary key | Foreign keys | Purpose |
| --- | --- | --- | --- | --- |
| `owner_profiles` | `OwnerProfile` | `id` | `user_id` → `users.id`, `workspace_id` → `workspaces.id` | Structured owner context snapshot per workspace/user. |
| `usage_events` | `UsageEvent` | `id` | `knowledge_id` → `knowledge.id`, `workspace_id` → `workspaces.id` | Attribution of approved knowledge use and citations. |

## SQLite and PostgreSQL

- **SQLite** is the local default. Keyword search uses the content-storing FTS5 virtual table `knowledge_fts` and BM25 ranking where available. FTS5 objects are created by retrieval code and are not ORM tables.
- **PostgreSQL** is the hosted database. Full-text search uses a GIN expression index with English `to_tsvector` and ranks matches with `ts_rank_cd`. The runtime can fall back to portable text matching when indexed retrieval is unavailable. Keyword and vector candidates can be fused, but workspace, source sensitivity and lifecycle filtering remain authoritative. See [retrieval implementation](../api/brain/retrieval.py).
- On both databases, retrieval code creates `search_index_state` (`version INTEGER NOT NULL`) to track the installed search-index version. It is not an ORM table.
- When the PostgreSQL `vector` extension is available, startup also adds a `knowledge.embedding_vec` shadow column and a trigger that keeps it in sync with `knowledge.embedding`. Startup creates HNSW indexes for up to four distinct embedding dimensions per run. These are created by [vectors.py](../api/brain/vectors.py), not the ORM, so the table inventory above does not show them.
- CI runs backend tests and a dedicated PostgreSQL parity job; do not assume SQL syntax, indexes, or migration mechanics are identical across the dialects. See [CI](../.github/workflows/ci.yml) for the test configuration.
- The application lifespan initializes missing tables using `Base.metadata.create_all` and invokes explicit compatibility upgrades in [migrate.py](../api/brain/migrate.py). `create_all` alone does not alter existing tables. The upgrades inspect the existing schema and include dialect-specific operations; back up before upgrading and check readiness afterward.

## PostgreSQL row-level security

`BRAIN_DB_RLS=true` opts PostgreSQL into the `brain_ws` policy on a selected set of workspace tables: `knowledge_edges`, `dream_runs`, `connections`, `vault_entries`, `tool_calls`, `tool_grants`, `staged_actions`, `sync_jobs`, `watch_channels`, `webhook_triggers`, `mcp_servers`, `mcp_server_tools`, `tool_policies`, `plugin_oauth_apps`, `model_providers`, and `model_provider_keys`.

The policy compares `workspace_id` to the connection's `brain.workspace_id` setting when it is populated; unset or empty context is deliberately allowed for internal/unscoped work. The session restores workspace context when a transaction begins and clears it on pool check-in. RLS does not cover all tables, is not enabled on SQLite, and is defense in depth—not a substitute for application workspace checks. Follow the [RLS runbook](security-hardening-ops.md) for role restrictions and verification.
