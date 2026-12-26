# REST API and transports

The default local API origin is `http://127.0.0.1:8000`. Use your deployment's HTTPS origin in production; `BRAIN_PUBLIC_BASE_URL` advertises that origin for links and OAuth but does not bind the server socket. Native REST uses `/api/v1`; health, hosted MCP, and Mem0 use other paths on the same origin.

On a running instance, `/docs` (Swagger UI), `/redoc`, and `/openapi.json` provide the request bodies, parameters, response models and validation details for the registered REST API. Use the schema served by the version you are calling.

## Authentication and workspace selection

| Caller | Credential |
| --- | --- |
| Machine or local owner | Send `X-Brain-Token` on REST, including the legacy MCP HTTP adapter and Mem0. Use a workspace-scoped key rather than the server's bootstrap owner token for integrations. |
| Human | Exchange a provider credential at `POST /api/v1/auth/login`. Send the returned `session_token` in `X-Brain-Session`. It proves identity; workspace membership grants access. Do not send both Brain credential headers; an ambiguous request is rejected with 401. |
| Hosted MCP client | Send `Authorization: Bearer <token>` to `/mcp`: the verifier accepts a Brain machine credential or an access token issued by the hosted MCP OAuth server. Bearer is not the general REST credential. |
| Local personal install | `open-brain serve` can issue a one-time local claim code. Exchange it with `POST /api/v1/local/claim` using JSON `{"code":"<claim-code>"}`; the route returns `{"token":"…"}` or 404 for a wrong, used or expired code. This is separate from human first-owner bootstrap. |

The web console holds its credential (the human session, or the machine token when signed in with one) in browser `sessionStorage` (or in memory if storage is unavailable), **not** in a REST session cookie. The native provider OAuth flow uses a short-lived HTTP-only browser-binding cookie for its callback. That cookie is not an API credential.

Where supported, send `X-Brain-Workspace: <slug>` to select a workspace. Credential scopes, roles, membership and source sensitivity still apply. Selecting a workspace the caller is not granted returns 401, as does omitting the header when a machine token reaches several workspaces (the job, timeline and agent-run routes [return 404 instead](#request-ids-limits-and-errors)). A missing scope or insufficient role returns 403. On `/api/v1/workspaces/{workspace_slug}/...` routes, a slug other than the selected workspace returns 404 once the role check passes. A foreign or unreadable record may be returned as 404 without disclosing its existence.

### Operations that require a human session

These reject machine credentials with 403, even ones with the `admin` scope; send `X-Brain-Session`. Role requirements still apply.

| Operation | Routes |
| --- | --- |
| Change API key trust or restrict legacy read access | `PATCH /api/v1/workspaces/{workspace_slug}/tokens/{token_id}/trust`, `PATCH .../tokens/{token_id}/read-access` |
| Change capture approval mode or auto-approval | `PUT /api/v1/workspaces/{workspace_slug}/policy` when the body sets `capture_approval_mode` or `auto_approve_enabled` |
| Run dreaming | `POST /api/v1/dreaming/run` |
| Manage tool policies (including listing them) | all of `/api/v1/tool-policies` |
| Grant or revoke tool access | `POST /api/v1/tool-grants`, `DELETE /api/v1/tool-grants/{grant_id}` |
| Manage plugin OAuth apps (including reading them) | `GET`, `PUT` and `DELETE /api/v1/plugins/{plugin_id}/oauth-app` |
| Manage remote MCP servers (including listing them) | all of `/api/v1/mcp-servers` |
| Connect a catalog MCP app | `POST /api/v1/mcp-catalog/{slug}/connect` |

## Request IDs, limits and errors

- Send `X-Request-ID` to correlate logs and responses. The request-ID middleware echoes values up to 128 characters or generates a `req_…` value. Outer middleware (for example, Host validation) can reject a request before it reaches this layer.
- Defaults are **30 auth**, **150 write** and **600 read** requests per caller per 60-second sliding window, per process. Auth routes have their own bucket; POST, PUT, PATCH and DELETE use the write bucket elsewhere. Health/static requests and OPTIONS bypass the limiter. For requests presenting credentials, the shared address ceiling is four times the caller limit. Qualified tool reads and staged tool actions also have separate limits.
- HTTP exceptions usually return JSON `{"detail": ...}`. Treat the detail as structured data: validation errors (422) typically return a list, and some domain conflicts (409) return objects. Typical statuses include 400 for invalid requests, 401 for missing/invalid credentials (except as noted below), 403 for denied operations, 404 for a missing or hidden resource, 409 for state conflicts, 422 for schema validation, and 503 for unavailable integrations or readiness failures. 429 from the HTTP limiter includes `Retry-After` in seconds. Some middleware and callback endpoints return plain text or HTML; do not assume every error has a JSON body.
- Authentication failures that would be 401 elsewhere return **404** on `/api/v1/jobs` (including its sub-routes), `/api/v1/timeline` and `/api/v1/sources/{source_id}/redact` (`Job not found`), and on `/api/v1/agents`, `/api/v1/agents/{key}` and `/api/v1/agent-runs` including sub-routes (`Agent run not found`).

## Operation inventory

The tables list all **168 paths and 199 operations** published by `brain.main:app`. The success column is the primary status declared in OpenAPI. Aliases and trailing-slash routes are shown explicitly when the schema exposes them.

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
| `GET` | `/api/v1/auth/status` | 200 | Report available human sign-in and bootstrap options |
| `POST` | `/api/v1/auth/login` | 200 | Exchange a verified provider credential for a human session |
| `POST` | `/api/v1/auth/logout` | 204 | Revoke the supplied human session |
| `POST` | `/api/v1/auth/bootstrap` | 200 | Bootstrap first owner |
| `GET` | `/api/v1/auth/me` | 200 | Read the signed-in person and workspace memberships |

### Sources, capture, imports and scratchpad

| Method | Path | Success | Description |
| --- | --- | --- | --- |
| `GET` | `/api/v1/sources` | 200 | List sources |
| `POST` | `/api/v1/sources` | 201 | Create source |
| `POST` | `/api/v1/connectors/{provider}/ingest` | 201 | Ingest connector content into source/proposal intake |
| `POST` | `/api/v1/capture` | 201 | Capture a source or an agent scratch note |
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
| `GET` | `/api/v1/knowledge/retired` | 200 | Retired knowledge |
| `GET` | `/api/v1/knowledge/{knowledge_id}` | 200 | Get knowledge record |
| `GET` | `/api/v1/knowledge/{knowledge_id}/revisions` | 200 | List knowledge revisions |
| `GET` | `/api/v1/knowledge/{knowledge_id}/edges` | 200 | List knowledge edges |
| `POST` | `/api/v1/knowledge/{knowledge_id}/supersede` | 200 | Replace canonical wording and keep revision history |
| `PATCH` | `/api/v1/knowledge/{knowledge_id}/timeframe` | 200 | Set reviewer-managed time-frame fields |
| `POST` | `/api/v1/knowledge/{knowledge_id}/reviewed` | 200 | Mark a fact reviewed and refresh its review schedule |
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
| `POST` | `/api/v1/chat` | 200 | Answer a question from approved knowledge with citations |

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
| `GET` | `/api/v1/jobs/{job_id}/resume` | 200 | Read the job resume bundle |
| `POST` | `/api/v1/jobs/{job_id}/resume` | 200 | Read and optionally claim the job resume bundle |
| `POST` | `/api/v1/jobs/{job_id}/checkpoint` | 200 | Append a job checkpoint and its artifacts |

### Agent registry and runs

| Method | Path | Success | Description |
| --- | --- | --- | --- |
| `GET` | `/api/v1/agents` | 200 | List workspace agent definitions |
| `PATCH` | `/api/v1/agents/{key}` | 200 | Update an agent definition |
| `POST` | `/api/v1/agent-runs` | 201 | Queue a governed agent run |
| `GET` | `/api/v1/agent-runs` | 200 | List workspace agent runs |
| `GET` | `/api/v1/agent-runs/{run_id}` | 200 | Inspect an agent run |
| `POST` | `/api/v1/agent-runs/{run_id}/cancel` | 200 | Request cancellation of a run |
| `POST` | `/api/v1/agent-runs/{run_id}/deliveries` | 201 | Stage delivery of a run artifact for approval |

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
| `GET` | `/api/v1/evaluation` | 200 | Run the held-out evaluation with the configured Jev URL, if set |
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
| `POST` | `/api/v1/staged-actions/{action_id}/approve` | 200 | Approve and execute a staged action |
| `POST` | `/api/v1/staged-actions/{action_id}/reject` | 200 | Reject a staged action without executing it |

### Provider plugins, tools and sync jobs

| Method | Path | Success | Description |
| --- | --- | --- | --- |
| `GET` | `/api/v1/tools` | 200 | Search for available connected tools |
| `GET` | `/api/v1/tools/{tool_name}` | 200 | Get tool |
| `GET` | `/api/v1/tool-grants` | 200 | List tool grants |
| `POST` | `/api/v1/tool-grants` | 201 | Grant tools |
| `DELETE` | `/api/v1/tool-grants/{grant_id}` | 204 | Revoke tool grant |
| `POST` | `/api/v1/tools/{tool_name}/run` | 200 | Run a read tool or stage a tool action for review |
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
| `POST` | `/api/v1/sync-jobs/{job_id}/run` | 200 | Run sync job |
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

### Legacy MCP HTTP adapter

| Method | Path | Success | Description |
| --- | --- | --- | --- |
| `GET` | `/api/v1/mcp/tools` | 200 | List tools |
| `POST` | `/api/v1/mcp/call` | 200 | Call tool |
| `GET` | `/api/v1/mcp/sse` | 200 | Open the legacy server-sent events stream |
| `GET` | `/api/v1/mcp/connections` | 200 | List MCP connections |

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
| `DELETE` | `/v1/memories/{memory_id}` | 200 | Soft-delete an approved memory via the knowledge supersession path |

## Callback and transport routes not in OpenAPI

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/api/v1/plugins/{plugin_id}/oauth/callback` | Receives provider OAuth return; uses state and browser binding to complete or advance the connection flow. |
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

See [agent integrations](agent-integrations.md) for tool contracts, direct Bearer, OAuth, and stdio setup. Disabling hosted MCP does not remove the legacy `/api/v1/mcp/*` API or the `open-brain-mcp` stdio server. The legacy MCP adapter and `/v1/memories` compatibility routes **are** in OpenAPI and are inventoried above. The Mem0 shim uses Brain workspace credentials and preserves provenance; compatibility does not authorize callers to bypass workspace or review policy.
