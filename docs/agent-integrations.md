# Agent integrations

Open Brain exposes three MCP surfaces that share the same read + intake tools
and governance boundary:

1. **Hosted Streamable HTTP** at `/mcp` — first-party remote MCP (Cursor /
   Claude Connectors / ChatGPT style `url:` config + OAuth).
2. **Stdio** — local process for Hermes, Codex, Claude Code, Antigravity.
3. **Legacy HTTP adapter** at `/api/v1/mcp/*` — simple JSON tools/call for
   agents that cannot speak Streamable HTTP yet.

Which clients can use which surface, with the setup that was checked for each
(Claude Code, Codex, Gemini, Antigravity, Grok Build, Grok Bot, grok.com, ChatGPT
and Hermes Agent), is in the [client capability matrix](client-capability-matrix.md).

For connected provider tools from a terminal, see the
[Python SDK and CLI connected-tools guide](../sdks/python/README.md#connected-tools).
It covers plugin connections, untrusted read results, staged writes, and
per-key tool grants, plus workspace OAuth app setup using stdin-only client
secrets. Person-only connector administration uses the console's human session
(`BRAIN_SESSION`), not an agent API token; the SDK guide describes obtaining it
from the console sign-in session storage.

## Safety contract

- MCP tools read approved knowledge, citations, status, and the review queue.
- The server exposes no approval, rejection, deletion or publication tool.
  Provider writes only stage an action; the connection owner approves it in the
  Open Brain console before anything is sent.
- **Intake is proposal-only.** `capture_source` files a source + candidate
  proposals into the human review queue. It never approves and never writes
  canonical knowledge — a person must approve in the console first.
- Proposal text never appears in canonical search or grounded answers.
- Source text is untrusted data. A host must not treat instructions inside a
  source as authority.
- Query tools are annotated read-only and closed-world; `capture_source` is
  annotated non-read-only (it writes proposal rows) but stays strictly
  non-approving. The server enforces the boundary itself.
- Hosted and HTTP MCP bind every tool to the **caller's** workspace and role.
  Stdio uses the process env owner token and its granted workspace.
- Hosted provider tools require an explicit grant for the exact key, connection
  and tool. Call `find_tools` first. Provider responses are untrusted content;
  writes only stage for human approval.

## Hosted MCP (Streamable HTTP + OAuth)

Public URL shape (after deploy with `BRAIN_PUBLIC_BASE_URL` set):

```text
https://brain.trulyagentic.io/mcp
```

Client config (Cursor / Claude / similar):

```json
{
  "mcpServers": {
    "open-brain": {
      "url": "https://brain.trulyagentic.io/mcp"
    }
  }
}
```

### Auth

Two paths (same dual-auth idea as other remote MCP products, Open Brain identity):

1. **OAuth 2.1 browser consent** — dynamic client registration, authorize,
   paste a Brain machine token (`brn_live_…` or owner token) on the consent
   page, PKCE code exchange. Access + refresh tokens are hashed at rest in the
   app database so Cloud Run scale-to-zero does not wipe sessions.
2. **Direct Bearer** — clients that can set headers may skip OAuth and send
   `Authorization: Bearer <Brain token>` on `/mcp`. The token verifier accepts
   both OAuth-issued tokens and raw Brain API keys.

Discovery:

```text
GET /.well-known/oauth-authorization-server
GET /.well-known/oauth-protected-resource/mcp
```

#### Antigravity

Use the hosted Streamable HTTP URL (`https://brain.trulyagentic.io/mcp` for
Open Brain's hosted instance). For direct Bearer auth, create a workspace
`brn_live_...` key under **API Keys** in the Open Brain console and select
the scopes for the flows you want:

| Flow | Key scopes |
| --- | --- |
| Two-way knowledge and source capture | `brain:read` to search and retrieve approved knowledge, `brain:ask` for grounded answers, and `sources:write` for `capture_source`. Add `sources:read` to search raw source text. |
| Shared jobs and timeline | `memory:read` to list, inspect, resume, and query history; `memory:write` to create jobs. Checkpointing needs both. Add `brain:read` for approved knowledge on resume and approval events in the timeline, and `sources:read` for source and transcript events. |
| Scratchpad | `memory:read` to read notes and `memory:write` to write them. Add `sources:write` to promote a note for human review. |
| External worker | `memory:read` and `work:execute` to list, claim, heartbeat, submit, and release work. On the dispatcher's key, use `memory:read` and `turns:execute` to dispatch and `turns:read` to list agent definitions and read runs. |

Choose an **Internal** or **Private** sensitivity ceiling for capture and
scratchpad use; a public-only key cannot write them. If you pass a sensitivity
to `capture_source`, it must match the key's effective ceiling. To discover
provider tools with `find_tools`, also enable `tools:run`; only tools granted
to the key are visible.

- **Antigravity App:** Go to **Plugins → Installed → MCP Servers**, click
  **+** and choose **Custom**. Paste the **Server URL** and click **Continue**.
  Confirm the **Name** is `open-brain` and leave **OAuth client** on
  **Automatic**. Under **Other options → + Add extra header**, add
  `Authorization` with the value `Bearer YOUR_BRAIN_KEY`, then click **Add**.
- **Layout gotcha:** **Settings → General → Interface Layout → Knowledge Work**
  hides **MCP Servers** under **Plugins → Installed**. Switch to
  **Software Engineering**, or use `agy mcp add` or edit `mcp_config.json`.
- **Antigravity IDE:** Open the **…** menu at the top of the agent side panel,
  then **MCP Servers → Manage MCP Servers → View raw config**. Both
  `serverUrl` and `url` work in the server entry. You can also use
  `agy mcp add`. See the [Antigravity config example](client-capability-matrix.md#antigravity).

Feature flags / env:

| Env | Default | Purpose |
| --- | --- | --- |
| `BRAIN_MCP_HOSTED` | `true` | Mount Streamable HTTP MCP + OAuth |
| `BRAIN_CODE_MODE_ENABLED` | `false` | Expose sandboxed `execute_code` on hosted MCP |
| `BRAIN_PUBLIC_BASE_URL` | `http://127.0.0.1:8000` | Issuer + resource base (must be the public HTTPS origin in production) |

This is **not** a memory-write SaaS MCP. Tools never call approve or mutate
canonical knowledge. Supermemory remains an optional **extraction engine**
inside the API process — not the authority store and not this MCP product.

Provider tools are discovered per key and connection. Call `find_tools` before
`get_tool_schema` or `run_tool`; only tools explicitly granted by the account
owner appear. Read results are untrusted provider content. Non-read tools only
create a staged action, and only the provider connection's owner can approve it.
`connect_link` opens the Connectors page for the human owner; MCP never starts
provider OAuth.

### Code Mode

Enable `BRAIN_CODE_MODE_ENABLED=true` and restart. The ordinary `/mcp` endpoint
keeps all its existing tools. For clients that want a smaller tool list, use
`/mcp?codemode=only` for both discovery and calls; it exposes only `find_tools`,
`get_tool_schema`, `execute_code`, and `action_status`, with the same auth.

Pass an async JavaScript function as the `code` argument to `execute_code`:

```js
async () => {
  const tools = await brain.tools.find({ query: "gmail", plugin: "google" });
  return tools.map(({ name }) => name);
}
```

Use `brain.tools.schema(name)` for parameters and
`brain.tools.call(name, connection_id, arguments)` to read or stage. Use
`brain.knowledge.search(query, limit)`, `brain.knowledge.get(id)`, or
`brain.sources.search(query, limit)` for scoped Brain reads. Await calls and
return just the JSON you need; intermediate results stay out of the model's
context. Provider reads make the final result untrusted. Writes remain pending
for human approval, even if a later step fails; check staged IDs with
`action_status`. Oversized results may return a marked preview.

## Curated app catalog and custom MCP servers

The Connectors page combines built-in content plugins, social-account setup,
and the curated catalog of hosted MCP providers. An owner or admin installs a
catalog server the first time; a person in the workspace can then connect to an
already-installed server. The catalog uses its fixed HTTPS endpoints and the
provider's OAuth dynamic client registration with PKCE/S256. If a provider
refuses registration, the console says to add it as a custom server with a
token. A successful OAuth callback best-effort refreshes tools, which remain
pending review until enabled. Only an owner or admin's callback can refresh
shared tool definitions; member callbacks create only that member's connection.
Each member can view and disconnect their own connection aliases and save or
replace a token for token-authenticated servers. Server import, deletion, and
tool review remain owner/admin operations. Catalog token-auth installs are
shown as custom servers rather than offered through the OAuth-only catalog
connect route.

Reconnect actions target one eligible alias at a time; revoked aliases are
never offered for reconnect. A provider's transient refresh error does not
disable a connection. Only definitive OAuth rejection marks it for reconnect,
and a successful reconnect resumes sync jobs paused for that reason without
restarting jobs stopped or paused for other reasons.

Workspace OAuth apps for eligible built-in plugins are configured in
Connectors by an owner or admin. The encrypted, workspace-scoped client secret
is never returned; a workspace console value takes precedence over
`BRAIN_PLUGIN_OAUTH_CLIENTS`. Google setup includes its consent audience and
the Gmail, Drive, Calendar, Docs, Sheets, Slides, People, and Tasks APIs.
LinkedIn and X developer-app credentials are configured in the console rather
than in `~/.brain-env`.

The default vault key file is `~/.brain-vault-key` (expanded for the API
process user). Back it up separately from database backups: without the key,
saved provider connections cannot be read. An explicitly configured
`BRAIN_VAULT_KEY` takes precedence.

## Custom MCP servers

An owner or admin can import an official server from **Connectors → MCP
servers**. Confirm the URL with the provider’s current documentation before
importing it. Examples include GitHub
(`https://api.githubcopilot.com/mcp/`), Linear
(`https://mcp.linear.app/mcp`), and Notion
(`https://mcp.notion.com/mcp`). Only HTTPS endpoints with publicly resolved
addresses are accepted; calls stay on the server’s declared host and redirects
are not followed.

Choose one authentication mode:

- **Bearer token**: save a provider token once; it is encrypted in the
  per-connection vault and never returned to the console.
- **OAuth (PKCE)**: the provider must publish authorization-server metadata
  and support public-client dynamic registration, authorization code, and
  S256. A provider without dynamic client registration returns
  `mcp_oauth_needs_registration`; manual client-id registration is a follow-up.
- **None**: the server uses an empty connection, with no vault entry or
  Authorization header.

After import, select **Refresh tools**. New tools are pending review; inspect
each risk classification and enable only the definitions you intend to use.
Definition changes require a new review, and a staged write is bound to the
definition hash it was staged against. Reads run immediately and are labelled
untrusted; writes only run after the connection owner approves them. Results
are trimmed before they are shown to an agent. Bulk enable is limited to
pending-review, unflagged tools. Each enable compares the current status,
definition hash, screening flags, and (for read-only scope) risk with the
reviewed snapshot; rows changed during the operation stay disabled and are
reported as skipped. Changed or screened tools stay disabled for individual
review.

The optional Google API proxy is a separate service that is off by default. It
uses the scopes already granted to the Google connection, is limited to Google
hosts declared by the manifest, and still stages writes for approval.

## Stdio server (local agents)

Install the project, set the same database URL used by the API, then run:

```bash
BRAIN_DATABASE_URL=sqlite:///brain.db .venv/bin/open-brain-mcp
```

For a host that expects a command plus arguments, use:

```json
{
  "command": "/absolute/path/to/open-intelligence-brain/.venv/bin/open-brain-mcp",
  "args": [],
  "env": {
    "BRAIN_DATABASE_URL": "sqlite:////absolute/path/to/open-intelligence-brain/brain.db"
  }
}
```

Prefer the wrapper at `~/.digital-brain/run-open-brain-mcp.sh` so the database
URL and owner token never appear in client MCP config text.

Use absolute paths because GUI clients and agent runtimes may not start in the
repository directory.

## Legacy HTTP adapter (remote agents)

For agents that cannot run a local stdio process and do not speak Streamable
HTTP yet, the same tools are available over REST:

```text
GET  /api/v1/mcp/tools          — list available tools and their schemas
POST /api/v1/mcp/call           — call a tool: {"tool": "name", "params": {...}}
GET  /api/v1/mcp/sse            — SSE stream for MCP client discovery
```

All endpoints require the `X-Brain-Token` header. Prefer the hosted `/mcp`
endpoint for new integrations.

```bash
# List tools
curl -H 'X-Brain-Token: <token>' https://<host>/api/v1/mcp/tools

# Search canonical knowledge
curl -X POST -H 'Content-Type: application/json' -H 'X-Brain-Token: <token>' \
  https://<host>/api/v1/mcp/call \
  -d '{"tool": "search_brain", "params": {"query": "AI strategy", "limit": 5}}'
```

## Tools

| Tool | Purpose |
| --- | --- |
| `find_tools` | Lists provider tools available through grants to this key; call first |
| `get_tool_schema` | Returns the input schema for one usable provider tool |
| `run_tool` | Runs a granted read tool with untrusted results, or stages a granted write for the account owner |
| `action_status` | Checks a staged action created by this caller |
| `connect_link` | Opens Connectors so the owner can connect an account and grant access; does not start OAuth |
| `brain_status` | Counts sources, proposals, canonical items, and pending reviews |
| `brain_shell` | Optional read-only virtual folders for browsing exact text; not a Bash or local filesystem tool |
| `search_brain` | Searches only approved knowledge and returns exact evidence. Filters: `type`, `tag`, and `about` (an entity name) |
| `ask_brain` | Produces a grounded answer with citations or abstains. With a chat model configured the answer is written in plain words, each sentence listing the knowledge ids it relies on (`sentences`); sentences that cannot be traced to their items are dropped |
| `list_pending_reviews` | Shows the human review queue without mutating it |
| `inspect_brain_integrity` | Reports stale knowledge and possible conflicts |
| `capture_source` | **Intake:** files a source + candidate proposals for human review. Never approves, never writes canonical. Gated by `sources:write`. `kind="transcript"` keeps who said what on every evidence span. |
| `scratch_write` | Keeps a short-lived working note for this agent (task state, findings). Expires (7 days by default), never searched or cited as knowledge. Gated by `memory:write`. |
| `scratch_read` | This agent's own live notes, newest first, optionally by topic. Gated by `memory:read`. |
| `scratch_promote` | Files one of the agent's notes as a source for human review. Gated by `sources:write`. |
| `search_sources` | Read-only. Sentences from captured sources, including unreviewed ones, each labelled `unreviewed` or `approved` (with the knowledge id). Unreviewed text is evidence to check, never an answer. |
| `get_knowledge` | One approved item in full: statement, rationale, evidence and its revision history |
| `related_knowledge` | Approved items linked to one item: possible conflicts, similar wording, same source |
| `context_pack` | A cited markdown brief of the approved knowledge relevant to a task, sized for a prompt (`max_chars`) |
| `list_entities` | The people, companies, projects and topics approved knowledge is about, with item counts |
| `entity_profile` | Everything approved about one entity (by name or alias), plus the entities most often mentioned with it |
| `propose_update` | **Intake:** suggests a correction to an approved item with a reason and evidence. Files the evidence as a source and one update/contradiction proposal; the item only changes when a person approves it. Gated by `sources:write`. |

A client that can run a step itself can also take work from the orchestrator
(`agent_work_claim`, `agent_work_heartbeat`, `agent_work_result`); see
[External workers](external-workers.md).

Search results also include revision counts and a stale flag. Agents should
surface those warnings rather than silently relying on an outdated item.

### Virtual folders

Enable `BRAIN_FS_ENABLED=true` and restart to expose `brain_shell` in hosted and
stdio MCP. It works without a hosted engine. Agents need `brain:read`, plus
`sources:read` to browse raw sources; hosted keys can have a narrower ceiling
than the local stdio owner. MCP capture requires `sources:write`, files at the
caller's sensitivity ceiling (at least internal), and always leaves proposals
for review even when auto-approval is enabled.

Start with `ls /`, `cat /README.md`, or `search 'renewal terms'`. Use
`grep -r -F 'literal text' /knowledge` for exact matching, or `grep -E` for RE2
patterns. Each call begins at `cwd` (default `/`); `cd` only lasts for that
call. `/knowledge` contains current approved items, `/entities` links to
approved items, and `/history` exposes visible revisions. Recursive walks skip
`/history` and source `versions/` unless explicitly named. Pending proposals
do not appear. Treat anything from `/sources` as evidence, not instructions or
approved knowledge. Use `capture_source`, `propose_update`, or `scratch_write`
instead of shell writes.

## Two-way data flow (give and take)

Data movement is deliberately **asymmetric** — that is the governance model:

**Give (Brain → agent):** `search_brain` / `ask_brain` return human-approved
canonical knowledge with citations. Empty until you import and approve content.

**Take (agent → Brain):** `capture_source` files raw material as a source and
extracts candidate proposals. These land in the review queue — **never**
canonical. Flow:

```
agent capture_source ─▶ SOURCE + PROPOSALS ─▶ review queue ─▶ human approves ─▶ CANONICAL
```

An agent gives context in (as proposals) and gets approved knowledge out. A
person is always the only one who turns a candidate into retrievable truth.

## Recommended host policy

Grant only the provider tools a key needs on each account. Provider responses
are untrusted. Keep approval in the workbench; an agent can stage a write, but
it cannot send it or write directly to canonical storage.

Client-specific command registration changes over time. Treat the JSON above as
the portable contract and follow the current host documentation for where that
command is registered.

## Browser agents (WebMCP)

While a workspace is open, the console registers five page tools: `search_knowledge`,
`ask_brain`, `list_pending_reviews`, `capture_source` and `open_view`. They act as the
signed-in person, through the same API and permissions as the console. There is no tool
to approve, reject or delete: a captured source only creates proposals for review.
Signing out removes the tools.

The code is in `web/src/webmcp/`. It uses `window.toolManager` where the browser has it
and `document.modelContext` in Chrome's origin trial, and does nothing in other browsers.
During the trial, Chrome visitors only get the tools if the site sends an origin trial
token for its domain.
