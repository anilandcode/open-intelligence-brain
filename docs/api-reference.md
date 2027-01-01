# REST API and transports

The default local API origin is `http://127.0.0.1:8000`. Use your deployment's HTTPS origin in production; `BRAIN_PUBLIC_BASE_URL` advertises that origin for links and OAuth but does not bind the server socket. Native REST uses `/api/v1`; health, hosted MCP, and Mem0 use other paths on the same origin.

On a running instance, `/docs` (Swagger UI), `/redoc`, and `/openapi.json` describe the declared REST request and response schemas. Use the schema served by the version you are calling, but note that some runtime details are not represented. In the legacy MCP adapter, `/call` reads JSON directly and has no OpenAPI request body, and `/sse` returns `text/event-stream` despite being listed as `application/json`.

## Authentication and workspace selection

| Caller | Credential |
| --- | --- |
| Machine or local owner | Send `X-Brain-Token` on REST, including the legacy MCP HTTP adapter and Mem0. Use a workspace-scoped key rather than the server's bootstrap owner token for integrations. |
| Human | Exchange a provider credential at `POST /api/v1/auth/login`. Send the returned `session_token` in `X-Brain-Session`. It proves identity; workspace membership grants access. Do not send both Brain credential headers; see [authentication errors](#request-ids-limits-and-errors). |
| Hosted MCP client | Send `Authorization: Bearer <token>` to `/mcp`: the verifier accepts a Brain machine credential or an access token issued by the hosted MCP OAuth server. Bearer is not the general REST credential. |
| Local personal install | `open-brain serve` can issue a one-time local claim code. Exchange it with `POST /api/v1/local/claim` using JSON `{"code":"<claim-code>"}`. The route returns `{"token":"…"}` on success, 404 for a well-formed unknown, used or expired code, and 422 for an empty code or one longer than 128 characters. This is separate from human first-owner bootstrap. |

The web console holds its credential (the human session, or the machine token when signed in with one) in browser `sessionStorage` (or in memory if storage is unavailable), **not** in a REST session cookie. Native plugin OAuth started in the browser uses a short-lived HTTP-only browser-binding cookie for its callback. The CLI flow does not set this cookie, and the cookie is not an API credential.

Where supported, send `X-Brain-Workspace: <slug>` to select a workspace. Credential scopes, roles, membership and source sensitivity still apply. Selecting an inaccessible workspace, or omitting the header when a machine token or human session reaches multiple workspaces, returns 401 under shared authentication (some routes [return 404 instead](#request-ids-limits-and-errors)). A missing scope or insufficient role returns 403. On `/api/v1/workspaces/{workspace_slug}/...` routes, a slug other than the selected workspace returns 404 once the role check passes. A foreign or unreadable record may be returned as 404 without disclosing its existence.

### Operations that require a human session

These reject machine credentials with 403, even ones with the `admin` scope; send `X-Brain-Session`. Role requirements still apply.

| Operation | Routes |
| --- | --- |
| Change API key trust or restrict legacy read access | `PATCH /api/v1/workspaces/{workspace_slug}/tokens/{token_id}/trust`, `PATCH .../tokens/{token_id}/read-access` |
| Change capture approval mode or auto-approval | `PUT /api/v1/workspaces/{workspace_slug}/policy` when `capture_approval_mode` or `auto_approve_enabled` is non-null; explicit `null` does not trigger this check |
| Run dreaming | `POST /api/v1/dreaming/run` |
| Manage tool policies (including listing them) | all of `/api/v1/tool-policies` |
| Grant or revoke tool access | `POST /api/v1/tool-grants`, `DELETE /api/v1/tool-grants/{grant_id}` |
| Manage plugin OAuth apps (including reading them) | `GET`, `PUT` and `DELETE /api/v1/plugins/{plugin_id}/oauth-app` |
| Manage remote MCP servers (including listing them) | all of `/api/v1/mcp-servers` |
| Connect a catalog MCP app | `POST /api/v1/mcp-catalog/{slug}/connect` |

## Request IDs, limits and errors

- Send `X-Request-ID` to correlate logs and responses. The request-ID middleware echoes values up to 128 characters or generates a `req_…` value. Outer middleware (for example, Host validation) can reject a request before it reaches this layer.
- Defaults are **30 auth**, **150 write** and **600 read** requests per caller per 60-second sliding window, per process. The auth bucket applies only to paths starting with `/api/v1/auth`. Elsewhere, POST, PUT, PATCH and DELETE use the write bucket and other methods use the read bucket. For example, local claim and hosted OAuth `POST /token` count as writes; `GET /authorize` counts as a read. Health/static requests and OPTIONS bypass the limiter. For requests presenting credentials, the shared address ceiling is four times the caller limit. Qualified tool reads and staged tool actions also have separate limits.
- HTTP exceptions usually return JSON `{"detail": ...}`. Treat the detail as structured data: validation errors (422) typically return a list, and some domain conflicts (409) return objects. Typical statuses include 400 for invalid requests, 401 for missing/invalid credentials (except as noted below), 403 for denied operations, 404 for a missing or hidden resource, 409 for state conflicts, 422 for schema validation, and 503 for unavailable integrations. A database error in `/health/ready` returns **500**, not 503. 429 from the HTTP limiter includes `Retry-After` in seconds. Some middleware and callback endpoints return plain text or HTML; do not assume every error has a JSON body.
- Shared authentication rejects two nonempty Brain credential headers with **401**. The jobs and timeline routers (`/api/v1/jobs` and its sub-routes, `/api/v1/timeline` and `/api/v1/sources/{source_id}/redact`) map these and other authentication failures to **404** (`Job not found`). The agent router (`/api/v1/agents`, `/api/v1/agents/{key}`, `/api/v1/agent-runs` and `/api/v1/agent-work` and their sub-routes) maps them to **404** (`Agent run not found`). The session-only `/api/v1/auth/bootstrap`, `/api/v1/auth/me` and `/api/v1/auth/logout` routes do not use the shared resolver. Logout ignores `X-Brain-Token` and returns 204 even for an unknown or already-revoked session.

## Operation inventory

The tables list all **173 paths and 204 operations** published by `brain.main:app` in OpenAPI. The success column is the primary status declared in OpenAPI. Aliases and trailing-slash routes are shown explicitly when the schema exposes them.

### Health, local setup and workspace administration

| Method | Path | Success | Description |
| --- | --- | --- | --- |
| `POST` | `/api/v1/local/claim` | 200 | Claim local owner token |
| `GET` | `/health/live` | 200 | Check whether the API process is alive |
| `GET` | `/health/ready` | 200 | Check database readiness |
| `GET` | `/api/v1/workspaces` | 200 | List workspaces |
| `POST` | `/api/v1/workspaces` | 201 | Create workspace |
| `POST` | `/api/v1/workspaces/{workspace_slug}/tokens` | 201 | Create workspace token |
| `GET` | `/api/v1/workspaces/{workspace_slug}/tokens` | 200 | List workspace tokens |
| `PATCH` | `/api/v1/workspaces/{workspace_slug}/tokens/{token_id}/trust` | 200 | Update workspace token trust |
| `DELETE` | `/api/v1/workspaces/{workspace_slug}/tokens/{token_id}` | 204 | Revoke workspace token |
| `PATCH` | `/api/v1/workspaces/{workspace_slug}/tokens/{token_id}/read-access` | 204 | Restrict legacy read access |
| `GET` | `/api/v1/workspaces/{workspace_slug}/policy` | 200 | Get workspace policy |
| `PUT` | `/api/v1/workspaces/{workspace_slug}/policy` | 200 | Update workspace policy |

### Human sign-in

| Method | Path | Success | Description |
| --- | --- | --- | --- |
| `GET` | `/api/v1/auth/status` | 200 | Report human sign-in availability and the provider |
| `POST` | `/api/v1/auth/nonce` | 200 | Issue a single-use nonce for a Google sign-in redirect (404 for providers without one) |
| `POST` | `/api/v1/auth/login` | 200 | Exchange a verified provider credential for a human session; Google requires the issued `nonce`, which must match the ID token's `nonce` claim |
| `POST` | `/api/v1/auth/logout` | 204 | Revoke the supplied human session |
| `POST` | `/api/v1/auth/bootstrap` | 200 | Bootstrap first owner after checking the session, email allowlist where applicable, and that the default workspace has no members |
| `GET` | `/api/v1/auth/me` | 200 | Read the signed-in person and workspace memberships |

### Sources, capture, imports and scratchpad

| Method | Path | Success | Description |
| --- | --- | --- | --- |
| `GET` | `/api/v1/sources` | 200 | List sources |
| `POST` | `/api/v1/sources` | 201 | Create source |
| `POST` | `/api/v1/connectors/{provider}/ingest` | 201 | Ingest connector content into source/proposal intake |
| `POST` | `/api/v1/capture` | 201 | Capture and return a source, not a scratch note |
| `GET` | `/api/v1/scratchpad` | 200 | List scratchpad |
| `DELETE` | `/api/v1/scratchpad/{note_id}` | 204 | Delete scratch note |
| `POST` | `/api/v1/scratchpad/{note_id}/promote` | 201 | Promote scratch note |
| `GET` | `/api/v1/search/sources` | 200 | Search source text |
| `POST` | `/api/v1/import/chats/preview` | 200 | Preview chat import |
| `POST` | `/api/v1/import/chats` | 200 | Import chats |
| `POST` | `/api/v1/sources/{source_id}/sync-derived` | 200 | Pull engine-derived facts for this source into the review queue |
| `GET` | `/api/v1/sources/{source_id}/versions` | 200 | List source versions |
| `POST` | `/api/v1/sources/{source_id}/versions` | 201 | Create source version |
| `GET` | `/api/v1/sources/{source_id}/deletion-preview` | 200 | Preview source deletion |
| `DELETE` | `/api/v1/sources/{source_id}` | 200 | Delete source |
| `POST` | `/api/v1/sources/{source_id}/proposals/dismiss` | 200 | Dismiss source proposals |

### Proposal review and dreaming

| Method | Path | Success | Description |
| --- | --- | --- | --- |
| `POST` | `/api/v1/proposals/derived` | 201 | Create a derived proposal from approved knowledge |
| `GET` | `/api/v1/proposals` | 200 | List proposals |
| `GET` | `/api/v1/dreaming` | 200 | List dreaming runs |
| `POST` | `/api/v1/dreaming/run` | 202 | Request dreaming run |
| `POST` | `/api/v1/proposals/{proposal_id}/approve` | 200 | Review and approve one proposal |
| `POST` | `/api/v1/proposals/{proposal_id}/reject` | 200 | Reject one proposal |
| `POST` | `/api/v1/proposals/batch-approve` | 200 | Batch approve |
| `POST` | `/api/v1/proposals/batch-reject` | 200 | Batch reject |
| `POST` | `/api/v1/proposals/review` | 200 | Apply per-proposal approve or reject decisions |

### Canonical knowledge, search, graph and grounded answers

| Method | Path | Success | Description |
| --- | --- | --- | --- |
| `GET` | `/api/v1/graph` | 200 | Get graph |
| `GET` | `/api/v1/knowledge/search` | 200 | List or search canonical knowledge visible to the caller |
| `GET` | `/api/v1/search` | 200 | List or search canonical knowledge visible to the caller |
| `GET` | `/api/v1/knowledge` | 200 | List or search canonical knowledge visible to the caller |
| `GET` | `/api/v1/knowledge/checkup` | 200 | Knowledge checkup |
| `GET` | `/api/v1/knowledge/cleanup-report` | 200 | Read-only audit of active canonical knowledge; requires `brain:read`. `include_reviewed` defaults to true and `limit` defaults to 100 (1–500). Counts cover all matching items before the limit. |
| `GET` | `/api/v1/knowledge/retired` | 200 | Retired knowledge |
| `GET` | `/api/v1/knowledge/{knowledge_id}` | 200 | Get knowledge record |
| `GET` | `/api/v1/knowledge/{knowledge_id}/revisions` | 200 | List knowledge revisions |
| `GET` | `/api/v1/knowledge/{knowledge_id}/edges` | 200 | List knowledge edges |
| `POST` | `/api/v1/knowledge/{knowledge_id}/supersede` | 200 | Replace canonical wording and keep revision history |
| `PATCH` | `/api/v1/knowledge/{knowledge_id}/timeframe` | 200 | Set reviewer-managed time-frame fields |
| `POST` | `/api/v1/knowledge/{knowledge_id}/reviewed` | 200 | Mark a fact reviewed; set the next review date or clear it with `next_review_days: null` |
| `POST` | `/api/v1/knowledge/{knowledge_id}/retire` | 200 | Retire a canonical record |
| `POST` | `/api/v1/knowledge/{knowledge_id}/restore` | 200 | Restore a retired knowledge record |
| `GET` | `/api/v1/entities` | 200 | Get entities |
| `POST` | `/api/v1/entities` | 201 | Create an entity |
| `GET` | `/api/v1/entities/{entity_id}` | 200 | Get entity |
| `PATCH` | `/api/v1/entities/{entity_id}` | 200 | Update an entity |
| `POST` | `/api/v1/entities/{entity_id}/merge` | 200 | Merge entity |
| `GET` | `/api/v1/profile` | 200 | Read owner profile |
| `POST` | `/api/v1/profile/rebuild` | 200 | Rebuild profile |
| `POST` | `/api/v1/knowledge/reindex` | 200 | Reindex knowledge |
| `POST` | `/api/v1/chat` | 200 | Answer from approved knowledge with citations, or return `grounded=false` and no citations when there is no supported answer |

### Integrity, backups and transfer

| Method | Path | Success | Description |
| --- | --- | --- | --- |
| `GET` | `/api/v1/integrity` | 200 | Get integrity |
| `GET` | `/api/v1/export` | 200 | Export workspace |
| `POST` | `/api/v1/export` | 200 | Export with options supplied in the request body |
| `POST` | `/api/v1/restore/preview` | 200 | Preview restore |
| `POST` | `/api/v1/restore` | 200 | Restore a backup into an empty workspace |
| `POST` | `/api/v1/transfer/preview` | 200 | Preview transfer |
| `POST` | `/api/v1/transfer` | 200 | Import another workspace's backup into the selected empty workspace after confirmation |

### Studio interviews and drafts

| Method | Path | Success | Description |
| --- | --- | --- | --- |
| `GET` | `/api/v1/studio/interviews` | 200 | List interviews |
| `POST` | `/api/v1/studio/interviews` | 201 | Create interview |
| `GET` | `/api/v1/studio/interviews/{session_id}` | 200 | Get interview |
| `POST` | `/api/v1/studio/interviews/{session_id}/questions` | 201 | Add question |
| `POST` | `/api/v1/studio/interviews/{session_id}/questions/{question_id}/respond` | 200 | Submit response |
| `POST` | `/api/v1/studio/interviews/{session_id}/complete` | 200 | Complete interview |
| `GET` | `/api/v1/studio/drafts` | 200 | List drafts |
| `POST` | `/api/v1/studio/drafts` | 201 | Create draft |
| `GET` | `/api/v1/studio/drafts/{draft_id}` | 200 | Get draft |
| `POST` | `/api/v1/studio/drafts/{draft_id}/sections` | 201 | Add section |
| `PUT` | `/api/v1/studio/drafts/{draft_id}/sections/{section_id}` | 200 | Update section |
| `DELETE` | `/api/v1/studio/drafts/{draft_id}/sections/{section_id}` | 204 | Delete section |
| `POST` | `/api/v1/studio/drafts/assemble` | 201 | Assemble draft |

### Jobs

| Method | Path | Success | Description |
| --- | --- | --- | --- |
| `POST` | `/api/v1/jobs` | 201 | Create a job |
| `GET` | `/api/v1/jobs` | 200 | List jobs visible to the caller |
| `GET` | `/api/v1/jobs/{job_id}` | 200 | Inspect a job |
| `GET` | `/api/v1/jobs/{job_id}/resume` | 200 | Return the resume bundle and record a `handoff` timeline event; takes `limit`, `max_chars`, and `client` as query options |
| `POST` | `/api/v1/jobs/{job_id}/resume` | 200 | Return the same bundle and record a `handoff` event; takes the same options in an optional JSON body |
| `POST` | `/api/v1/jobs/{job_id}/checkpoint` | 200 | Append a job checkpoint and its artifacts |

Neither resume method claims the job. Both write to the timeline, including GET.

### Agent registry and runs

| Method | Path | Success | Description |
| --- | --- | --- | --- |
| `GET` | `/api/v1/agents` | 200 | List workspace agent definitions |
| `PATCH` | `/api/v1/agents/{key}` | 200 | Update an agent definition |
| `POST` | `/api/v1/agent-runs` | 201 | Queue a governed agent run |
| `GET` | `/api/v1/agent-runs` | 200 | List workspace agent runs |
| `GET` | `/api/v1/agent-runs/{run_id}` | 200 | Inspect an agent run |
| `POST` | `/api/v1/agent-runs/{run_id}/cancel` | 200 | Request cancellation of a run |
| `POST` | `/api/v1/agent-runs/{run_id}/deliveries` | 201 | Stage a verified draft from a completed run with a `pass` or `partial` verdict for approval |

### External agent work

These operations require both `work:execute` and `memory:read`. See [external workers](external-workers.md) for the lease and result protocol.

| Method | Path | Success | Description |
| --- | --- | --- | --- |
| `GET` | `/api/v1/agent-work` | 200 | List offered or claimed work |
| `POST` | `/api/v1/agent-work/claim` | 200 | Claim one offered step or return `work: null` if none is available |
| `POST` | `/api/v1/agent-work/{work_id}/heartbeat` | 200 | Renew the step lease and optionally report progress |
| `POST` | `/api/v1/agent-work/{work_id}/result` | 200 | Submit the step result as an unreviewed draft |
| `POST` | `/api/v1/agent-work/{work_id}/release` | 200 | Release the step without submitting a result |

### Timeline and job evidence

| Method | Path | Success | Description |
| --- | --- | --- | --- |
| `GET` | `/api/v1/timeline` | 200 | List workspace timeline events |
| `GET` | `/api/v1/jobs/{job_id}/timeline` | 200 | List timeline events for one job |
| `POST` | `/api/v1/jobs/{job_id}/sources` | 201 | Attach a raw source to a job |
| `POST` | `/api/v1/jobs/{job_id}/transcripts` | 201 | Import a structured transcript into a job |
| `POST` | `/api/v1/sources/{source_id}/redact` | 204 | Redact a source and remove affected evidence from recall |

### Events, operations, turns and messaging

| Method | Path | Success | Description |
| --- | --- | --- | --- |
| `POST` | `/api/v1/events` | 201 | Record an incoming event and apply triage |
| `GET` | `/api/v1/operations` | 200 | Operations overview |
| `GET` | `/api/v1/operations/{turn_id}` | 200 | Operation detail |
| `POST` | `/api/v1/work-items` | 201 | Create a work item and its turn |
| `POST` | `/api/v1/work-items/{turn_id}/verify` | 204 | Mark a work item verified |
| `GET` | `/api/v1/turns` | 200 | List turns |
| `GET` | `/api/v1/turns/{turn_id}` | 200 | Get turn |
| `POST` | `/api/v1/turns/{turn_id}/step` | 200 | Advance a turn by one step |
| `POST` | `/api/v1/turns/{turn_id}/steer` | 200 | Steer turn |
| `POST` | `/api/v1/turns/{turn_id}/suspend` | 200 | Suspend turn |
| `POST` | `/api/v1/turns/{turn_id}/resume` | 200 | Resume turn |
| `POST` | `/api/v1/turns/{turn_id}/stop` | 200 | Stop turn |
| `GET` | `/api/v1/proactivity` | 200 | List proactivity |
| `PUT` | `/api/v1/proactivity` | 200 | Set or update the policy for one incoming channel |
| `GET` | `/api/v1/messaging/status` | 200 | Report the configured messaging integration state |

### Workspace insights, routines and evaluation

| Method | Path | Success | Description |
| --- | --- | --- | --- |
| `GET` | `/api/v1/overview` | 200 | Get overview |
| `GET` | `/api/v1/routines/digest` | 200 | Get routine digest |
| `GET` | `/api/v1/gardening` | 200 | Get gardening |
| `POST` | `/api/v1/routines/gardening/send` | 200 | Send gardening digest |
| `GET` | `/api/v1/usage` | 200 | Get usage summary |
| `GET` | `/api/v1/usage/top` | 200 | Get usage top |
| `GET` | `/api/v1/usage/unused` | 200 | Get usage unused |
| `GET` | `/api/v1/agents/activity` | 200 | Agent activity |
| `GET` | `/api/v1/evaluation` | 200 | Compare deterministic triage with Jev shadow scoring; uses `http://localhost:5186` when `BRAIN_JEV_URL` is empty and records a neutral Jev result on failure |
| `GET` | `/api/v1/unanswered` | 200 | List unanswered questions |
| `POST` | `/api/v1/unanswered/{question_id}/dismiss` | 200 | Dismiss unanswered question |
| `GET` | `/api/v1/today` | 200 | Summarize what needs attention and which console view handles each item |
| `GET` | `/api/v1/eval/questions` | 200 | List eval questions |
| `POST` | `/api/v1/eval/questions` | 201 | Add eval question |
| `DELETE` | `/api/v1/eval/questions/{question_id}` | 204 | Delete eval question |
| `POST` | `/api/v1/eval/run` | 200 | Run the workspace's ground-truth answer evaluation |
| `GET` | `/api/v1/eval/runs` | 200 | List eval runs |

### Broker connections and staged actions

| Method | Path | Success | Description |
| --- | --- | --- | --- |
| `GET` | `/api/v1/connections` | 200 | List connections |
| `POST` | `/api/v1/connections/link` | 200 | Start a broker-managed provider link |
| `GET` | `/api/v1/connections/app-config` | 200 | Read broker app configuration status |
| `PUT` | `/api/v1/connections/app-credentials` | 200 | Configure broker OAuth app credentials |
| `PATCH` | `/api/v1/connections/{account_id}` | 200 | Rename connection |
| `POST` | `/api/v1/oauth/verify` | 200 | Redeem the broker link result |
| `GET` | `/api/v1/staged-actions` | 200 | List staged external actions |
| `POST` | `/api/v1/staged-actions` | 201 | Stage an action for approval |
| `POST` | `/api/v1/staged-actions/{action_id}/approve` | 200 | Approve and attempt execution; the returned action can have status `FAILED` |
| `POST` | `/api/v1/staged-actions/{action_id}/reject` | 200 | Reject a staged action without executing it |

### Provider plugins, tools and sync jobs

| Method | Path | Success | Description |
| --- | --- | --- | --- |
| `GET` | `/api/v1/tools` | 200 | Search the tool catalog; callers without a credential ID can also see unconnected tools |
| `GET` | `/api/v1/tools/{tool_name}` | 200 | Get tool |
| `GET` | `/api/v1/tool-grants` | 200 | List tool grants |
| `POST` | `/api/v1/tool-grants` | 201 | Grant tools |
| `DELETE` | `/api/v1/tool-grants/{grant_id}` | 204 | Revoke tool grant |
| `POST` | `/api/v1/tools/{tool_name}/run` | 200 | Run a read tool; write tools return 409 `stage_required`. Use `POST /api/v1/staged-actions` to stage a write |
| `GET` | `/api/v1/tool-calls` | 200 | List tool calls |
| `GET` | `/api/v1/plugins` | 200 | List plugins |
| `PATCH` | `/api/v1/plugins/{plugin_id}` | 200 | Update plugin |
| `GET` | `/api/v1/plugins/{plugin_id}/connections` | 200 | List plugin connections |
| `POST` | `/api/v1/plugins/{plugin_id}/connections` | 201 | Save plugin connection |
| `DELETE` | `/api/v1/plugins/{plugin_id}/connections/{connection_id}` | 204 | Revoke plugin connection |
| `POST` | `/api/v1/plugins/{plugin_id}/oauth/start` | 200 | Start plugin OAuth |
| `POST` | `/api/v1/plugins/{plugin_id}/oauth/confirm` | 200 | Confirm plugin OAuth |
| `GET` | `/api/v1/sync-jobs` | 200 | List sync jobs |
| `POST` | `/api/v1/sync-jobs` | 201 | Create sync job |
| `POST` | `/api/v1/sync-jobs/{job_id}/run` | 200 | Mark the job due now for a worker and return its record; an already-running job is left unchanged |
| `POST` | `/api/v1/sync-jobs/{job_id}/push` | 200 | Enable push notifications for a sync job |
| `DELETE` | `/api/v1/sync-jobs/{job_id}/push` | 204 | Disable push notifications for a sync job |
| `DELETE` | `/api/v1/sync-jobs/{job_id}` | 204 | Delete sync job |
| `GET` | `/api/v1/plugins/{plugin_id}/oauth-app` | 200 | Get plugin OAuth app |
| `PUT` | `/api/v1/plugins/{plugin_id}/oauth-app` | 200 | Set workspace provider OAuth app credentials |
| `DELETE` | `/api/v1/plugins/{plugin_id}/oauth-app` | 204 | Delete plugin OAuth app |

### Remote MCP servers

| Method | Path | Success | Description |
| --- | --- | --- | --- |
| `GET` | `/api/v1/mcp-servers` | 200 | List MCP servers |
| `POST` | `/api/v1/mcp-servers` | 201 | Create MCP server |
| `PATCH` | `/api/v1/mcp-servers/{server_id}` | 200 | Update MCP server |
| `DELETE` | `/api/v1/mcp-servers/{server_id}` | 204 | Delete MCP server |
| `POST` | `/api/v1/mcp-servers/{server_id}/refresh` | 200 | Refresh MCP server |
| `PATCH` | `/api/v1/mcp-servers/{server_id}/tools/{tool_id}` | 200 | Update MCP server tool |
| `POST` | `/api/v1/mcp-servers/{server_id}/tools/enable` | 200 | Enable reviewed MCP tools |

### MCP app catalog

| Method | Path | Success | Description |
| --- | --- | --- | --- |
| `GET` | `/api/v1/mcp-catalog` | 200 | List MCP catalog |
| `POST` | `/api/v1/mcp-catalog/{slug}/connect` | 200 | Connect catalog MCP app |

### Triggers and webhooks

| Method | Path | Success | Description |
| --- | --- | --- | --- |
| `GET` | `/api/v1/triggers` | 200 | List watch channels |
| `POST` | `/api/v1/webhooks` | 201 | Create webhook |
| `GET` | `/api/v1/webhooks` | 200 | List webhooks |
| `DELETE` | `/api/v1/webhooks/{trigger_id}` | 204 | Disable webhook |

Inbound deliveries go to `POST /api/v1/triggers/webhooks/{trigger_id}`:

- **Brain format**: send `X-Brain-Timestamp` (Unix seconds, within 300 seconds), `X-Brain-Delivery` (1–100 printable ASCII characters, no `.`) and `X-Brain-Signature: sha256=<hex>`, the HMAC-SHA256 of `{timestamp}.{delivery_id}.{raw body}` with the webhook secret.
- **GitHub format**: GitHub's `X-Hub-Signature-256` covers only the body, so a delivery is deduplicated both by `X-GitHub-Delivery` and by the SHA-256 of the body for seven days.

### Tool policies

| Method | Path | Success | Description |
| --- | --- | --- | --- |
| `GET` | `/api/v1/tool-policies` | 200 | List tool policies |
| `POST` | `/api/v1/tool-policies` | 201 | Create tool policy |
| `PATCH` | `/api/v1/tool-policies/{policy_id}` | 200 | Update tool policy |
| `DELETE` | `/api/v1/tool-policies/{policy_id}` | 204 | Delete tool policy |

### Vault administration

| Method | Path | Success | Description |
| --- | --- | --- | --- |
| `GET` | `/api/v1/admin/vault/status` | 200 | Vault status |
| `POST` | `/api/v1/admin/vault/rotate` | 200 | Rewrap stored secrets with the active vault key; requires owner access |

### Model providers

Owner or admin only. API keys are accepted and never returned.

| Method | Path | Success | Description |
| --- | --- | --- | --- |
| `GET` | `/api/v1/model-providers` | 200 | List providers in fallback order |
| `GET` | `/api/v1/model-providers/local-agents` | 200 | Coding agents installed next to a local Brain, with version and sign-in state; sends no prompt |
| `POST` | `/api/v1/model-providers` | 201 | Add a provider and its keys |
| `PUT` | `/api/v1/model-providers/order` | 200 | Set the fallback order |
| `PATCH` | `/api/v1/model-providers/{provider_id}` | 200 | Update, enable or disable a provider |
| `DELETE` | `/api/v1/model-providers/{provider_id}` | 204 | Delete a provider and its keys |
| `POST` | `/api/v1/model-providers/{provider_id}/keys` | 201 | Add a key to the pool |
| `DELETE` | `/api/v1/model-providers/{provider_id}/keys/{key_id}` | 204 | Delete a key |
| `POST` | `/api/v1/model-providers/{provider_id}/test` | 200 | Try each key with a fixed prompt |

### Legacy MCP HTTP adapter

| Method | Path | Success | Description |
| --- | --- | --- | --- |
| `GET` | `/api/v1/mcp/tools` | 200 | List tools |
| `POST` | `/api/v1/mcp/call` | 200 | Call tool |
| `GET` | `/api/v1/mcp/sse` | 200 | Open the legacy server-sent events stream |

### Hosted MCP connection telemetry

This REST endpoint remains registered even when hosted MCP is disabled. It is not part of the legacy adapter.

| Method | Path | Success | Description |
| --- | --- | --- | --- |
| `GET` | `/api/v1/mcp/connections` | 200 | List workspace telemetry for hosted MCP OAuth and direct Bearer clients; requires an owner or admin with the `admin` scope |

### Mem0 compatibility

| Method | Path | Success | Description |
| --- | --- | --- | --- |
| `POST` | `/v1/memories/` | 201 | Capture messages or text as governed memory |
| `GET` | `/v1/memories/` | 200 | List memories |
| `POST` | `/v1/memories` | 201 | Capture messages or text as governed memory |
| `GET` | `/v1/memories` | 200 | List memories |
| `POST` | `/v1/memories/search/` | 200 | Search memories |
| `POST` | `/v1/memories/search` | 200 | Search memories |
| `GET` | `/v1/memories/{memory_id}` | 200 | Get memory |
| `DELETE` | `/v1/memories/{memory_id}` | 200 | Retire an approved memory and preserve its history |

The Mem0 shim uses Brain workspace credentials and preserves provenance. On capture it disables native policy auto-approval and instead uses its own `auto_approve` request flag (default `true`), the caller's `reviews:write` scope, and proposal visibility to attempt approval through the normal review service. The native capture approval mode, including `always_review`, does not govern this Mem0-specific approval path.

## Callback and transport routes not in OpenAPI

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/api/v1/plugins/{plugin_id}/oauth/callback` | Receives provider OAuth return. The browser flow uses state and browser binding; when started with `cli_redirect_port`, the CLI flow uses state and redirects to loopback with a confirmation value for the OAuth confirm endpoint, without a browser-binding cookie. |
| POST | `/api/v1/triggers/google/notify` | Receives Google Drive push notifications for registered watch channels. |
| POST | `/api/v1/triggers/google/pubsub` | Receives authenticated Google Pub/Sub push for Gmail watches. |
| POST | `/api/v1/triggers/webhooks/{trigger_id}` | Receives an inbound, signed webhook for a configured trigger. |

These callbacks use their own provider authentication and validation; do not send the workspace owner token to a provider. See [Google push setup](google-push-setup.md) and [the threat model](threat-model.md).

### Streamable HTTP MCP and OAuth

When `BRAIN_MCP_HOSTED=true`, `/mcp` serves the MCP SDK's stateless Streamable HTTP transport with JSON responses. MCP clients send JSON-RPC requests to `POST /mcp`; this is separate from the legacy SSE adapter above. OAuth clients can discover authorization-server and protected-resource metadata, register or use an existing client, obtain browser consent, then exchange or refresh tokens.

| Method | Path | Purpose |
| --- | --- | --- |
| GET, HEAD, OPTIONS | `/.well-known/oauth-authorization-server` | Authorization-server metadata. |
| GET, HEAD, OPTIONS | `/.well-known/oauth-protected-resource/mcp` | Protected-resource metadata for hosted MCP. |
| GET, HEAD, POST | `/authorize` | Start authorization. |
| GET, HEAD, POST | `/mcp/consent` | Display or submit browser consent. |
| POST, OPTIONS | `/register` | Register an OAuth client. |
| POST, OPTIONS | `/token` | Exchange an authorization code or refresh a token. |
| POST, OPTIONS | `/revoke` | Revoke an OAuth token. |

See [agent integrations](agent-integrations.md) for tool contracts, direct Bearer, OAuth, and stdio setup. Disabling hosted MCP does not remove the legacy HTTP adapter, the connection telemetry endpoint, or the `open-brain-mcp` stdio server. The legacy MCP adapter and `/v1/memories` compatibility routes **are** in OpenAPI and are inventoried above.

### Framework and console routes

These are not API operations and do not appear in OpenAPI.

| Method | Path | Purpose |
| --- | --- | --- |
| GET, HEAD | `/docs/oauth2-redirect` | FastAPI's Swagger UI OAuth redirect page. |
| GET | `/{path:path}` | Conditional static-file and console fallback when a built frontend is present; unknown API and hosted MCP routes do not fall back to the console. |
