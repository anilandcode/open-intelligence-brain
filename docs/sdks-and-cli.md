# SDKs and command-line interfaces

Open Brain ships two Python packages and one TypeScript package. The Python package that runs the server is **not** the developer SDK, and `open-brain` (with a hyphen) and `openbrain` are different commands.

## Server package and personal CLI

Install the API package (`open-intelligence-brain`, Python 3.12 or later) from a personal-install wheel for a bundled console, or from a checkout with `python -m pip install -e ./api`. A source install needs a built frontend to serve the console; see [personal install](operations.md) and the [repository quickstart](../README.md). Entrypoints are declared in [api/pyproject.toml](../api/pyproject.toml).

| Command | Purpose and options |
| --- | --- |
| `open-brain serve` | Starts a personal API and opens its console by default. `--host` defaults to `127.0.0.1`, `--port` to `8000`; use `--no-open` to skip the browser. Binding non-loopback is rejected unless `--allow-network` is explicit; treat that plain-HTTP mode as trusted-network only. |
| `open-brain token` | Prints the personal owner token. Use only in a private terminal; do not capture or share the output. |
| `open-brain mcp` | Starts the stdio MCP server with the personal data directory and credential. |
| `open-brain mcp-config` | Prints a client configuration for that personal stdio server. |
| `open-brain profile` | Prints the maintained profile. `--limit` defaults to 25 entries per section; `--rebuild` refreshes it and `--json` emits JSON. |
| `open-brain cleanup-report` | Audits an existing local database without changing it. Use `--data-dir` to select the database directory, `--workspace` for a workspace slug or ID, `--unreviewed-only` to skip reviewed items, and `--json` for JSON output. `--limit` defaults to 100 (1–500). |
| `open-brain vault rotate` | Rewraps vault entries under the active key using the configured backend database. Use `--dry-run` to count candidates without changing them. See [vault operations](security-hardening-ops.md). |
| `open-brain-mcp` | Runs the stdio MCP server directly using the API package's environment/configuration. No local personal-server wrapper. |

The personal commands other than `vault rotate` accept `--data-dir`; otherwise they use `OPEN_BRAIN_HOME` or `~/.open-brain`. The personal server uses local SQLite and a generated owner credential. For deployment configuration, see [Configuration](configuration.md).

## Python SDK

`openbrain` is not published to PyPI (the PyPI package of that name is unrelated). Install it from a repository checkout with `python -m pip install -e ./sdks/python`. The package exposes `Brain`, its compatibility alias `BrainClient`, and `BrainError`. The synchronous client uses the standard library and can be used as a context manager.

Use Python 3.11 or later for the SDK and developer CLI. Although the package metadata declares Python 3.9 or later, importing the SDK on 3.9 or 3.10 fails because the client imports `typing.Self`.

```python
import os
from openbrain import Brain

with Brain(
    base_url="http://localhost:8000",
    api_key=os.environ["OPENBRAIN_TOKEN"],
    workspace_id="default",
) as brain:
    facts = brain.search("database standard", limit=5)
```

`Brain(base_url="http://localhost:8000", api_key=None, workspace_id=None, timeout=30.0, session=None)` takes either `api_key` or `session`, never both. `workspace_id` is sent as `X-Brain-Workspace`; use the server's workspace selector. The SDK does not read the developer CLI environment for you. `BrainError` exposes `status_code`, `detail`, `headers`, and `retry_after`; the latter is the raw header value when present. Use exception handling for request failures and explicit retry/backoff where appropriate.

See the [Python client implementation](../sdks/python/openbrain/client.py) for parameters and types, and the matrix below for every public service method.

## Developer CLI: `openbrain` / `brain`

Both names run the same parser installed by the Python SDK. On supported commands, common flags are `--url`, `--token`, `--workspace`, `--json`, and `--no-color`. URL/token/workspace flags override their `OPENBRAIN_*` environment inputs, except `BRAIN_SESSION` takes precedence over the machine token for authentication. Defaults are `http://localhost:8000`, the local development owner token, and server-selected workspace. Prefer a scoped credential for programs. Run `openbrain <command> --help` for positional arguments and flags. In `mcp-servers add`, `--url` is the remote MCP server's URL; to override the API URL, put its `--url` before `add` (`openbrain --url <api-url> mcp-servers add ...`).

| Area | Commands and subcommands |
| --- | --- |
| Connectivity and search | `status` (alias `health`), `search`, `ask`, `timeline` |
| Intake and review | `ingest` (alias `add`), `import-chats`, `review`, `delete-source`, `redact-source` |
| Policy and maintenance | `policy {get,set}`, `reindex`, `export`, `profile`, `graph` |
| Machine access | `agents list`, `agents create`, `agents revoke`, `agents activity` |
| Jobs and runs | `jobs {list,create,inspect,resume,checkpoint,capture-source,capture-transcript}`; `runs {agents,agent-set,dispatch,list,inspect,cancel,deliver}`; `runs work {list,claim,heartbeat,result,release}` |
| Plugins and accounts | `plugins {list,enable,disable}`; `plugins oauth-app {get,set,delete}`; `connect`, `connections`, `disconnect` |
| Connected-tool governance | `tools {find,schema,run}`; `actions {list,approve,reject}`; `grants {list,add,revoke}`; `rules {list,add,remove}` |
| Sync, push and webhooks | `sync {list,run}`; `sync push {on,off}`; `triggers list`; `webhooks {list,create,delete}` |
| Remote MCP and vault | `mcp-servers {list,add,refresh,tool,remove}`; `vault status` |

For native provider connections, `openbrain connect <plugin-id> --alias <name> --oauth` starts a loopback callback listener and prints a browser authorization URL. Keep the CLI running and open the URL on the same machine; the CLI waits up to 600 seconds and confirms with the same Brain credential that started the exchange. Person-only configuration operations require a human session, not a machine key. For token-based provider connections, pass `--token-stdin` instead of `--oauth` (exactly one of the two is required) and supply the provider token through stdin. This flow is separate from OAuth for client access to hosted `/mcp`. See the [CLI parser and implementation](../sdks/python/openbrain/cli.py) and [loopback callback server](../sdks/python/openbrain/oauth.py).

## TypeScript SDK

`@openbrain/sdk` is not published to npm. From the root of a repository checkout, build it and install it into your project by path:

```bash
npm --prefix sdks/typescript ci
npm --prefix sdks/typescript run build
npm --prefix /path/to/your-project install "$PWD/sdks/typescript"
```

```typescript
import { BrainClient } from "@openbrain/sdk";

const brain = new BrainClient({
  baseUrl: "http://localhost:8000",
  apiKey: process.env.OPENBRAIN_TOKEN,
  workspaceId: "default",
});

const facts = await brain.search({ query: "database standard", limit: 5 });
```

`BrainClientOptions` accepts `baseUrl` (default `http://localhost:8000`), either `apiKey` or `session`, optional `workspaceId`, and optional `fetch` (otherwise uses `globalThis.fetch`). Non-success HTTP responses reject with an `Error` including status and response text. SDK methods are asynchronous. Keep machine keys out of browser bundles.

Key exported types include `Source`, `Proposal`, `Knowledge`, `Citation`, `ChatResult`, `BatchApprovalResult`, `BatchRejectResult`, `DeletionPreview`, `DeletionResult`, `Job`, `JobDetail`, `JobResume`, `TimelineEvent`, `AgentDefinition`, `AgentRun`, `Plugin`, `PluginConnection`, `SyncJob`, `ToolCatalogItem`, `ToolRunResult`, `StagedAction`, `ToolGrant`, `McpServer`, `McpCatalog`, `ToolPolicy`, and `VaultStatus`. See [the published entrypoint source](../sdks/typescript/src/index.ts) for exact payload and return types.

## Capability and method matrix

A dash means there is no dedicated method, command or tool for that interface. Server CLI refers to `open-brain`, not the developer CLI. MCP capabilities depend on transport and credential scopes; see [agent integrations](agent-integrations.md) and [the REST/transport reference](api-reference.md) for protocol details and operations not wrapped by the SDKs. The MCP column covers the stdio server and hosted `/mcp`; the legacy `/api/v1/mcp` HTTP adapter exposes only `brain_status`, `search_brain`, `ask_brain`, `list_pending_reviews`, `get_profile` and `inspect_brain_integrity`.

| Capability | Python SDK `Brain` | TypeScript SDK `BrainClient` | Server CLI | MCP tools |
| --- | --- | --- | --- | --- |
| Capture and imports | `add`, `preview_chat_import`, `import_chats` | `add` | `serve` runs the console | `capture_source`, `propose_update`, `search_sources` |
| Recall, answers and citations | `search`, `ask`, `history`, `graph`, `reindex` | `search`, `ask`, `history` | — | `search_brain`, `ask_brain`, `get_knowledge`, `related_knowledge`, `context_pack` |
| Review governance | `proposals`, `approve`, `batch_approve`, `reject`, `batch_reject` | `proposals`, `approve`, `batchApprove`, `reject`, `batchReject` | — | `list_pending_reviews` (read-only); no approval tool |
| Source deletion and redaction | `deletion_preview`, `delete_source`, `redact_source` | `deletionPreview`, `deleteSource`, `redactSource` | — | — |
| Job state, capture and timelines | `list_jobs`, `timeline`, `create_job`, `inspect_job`, `resume_job`, `checkpoint_job`, `capture_job_source`, `capture_job_transcript` | `listJobs`, `timeline`, `createJob`, `inspectJob`, `resumeJob`, `checkpointJob`, `captureJobSource`, `captureJobTranscript` | — | `job_create`, `job_list`, `job_inspect`, `job_resume`, `job_checkpoint`, `timeline_query` |
| Agent runs | `list_agent_definitions`, `update_agent_definition`, `dispatch_agent_run`, `list_agent_runs`, `inspect_agent_run`, `cancel_agent_run`, `stage_agent_run_delivery` | `listAgentDefinitions`, `updateAgentDefinition`, `dispatchAgentRun`, `listAgentRuns`, `inspectAgentRun`, `cancelAgentRun`, `stageAgentRunDelivery` | — | `agent_list`, `agent_run_dispatch`, `agent_run_list`, `agent_run_inspect`, `agent_run_cancel`; no delivery tool (use REST, an SDK, or `openbrain runs deliver`) |
| External agent work | `list_agent_work`, `claim_agent_work`, `heartbeat_agent_work`, `submit_agent_work_result`, `release_agent_work` | `listAgentWork`, `claimAgentWork`, `heartbeatAgentWork`, `submitAgentWorkResult`, `releaseAgentWork` | — | `agent_work_list`, `agent_work_claim`, `agent_work_heartbeat`, `agent_work_result`, `agent_work_release` |
| Policy and machine keys | `get_policy`, `update_policy`, `create_token`, `list_tokens`, `revoke_token`, `agent_activity` | — | `token` prints the personal owner token | — |
| Backup and restore | `export_backup`, `preview_restore`, `restore_backup` | — | — | — |
| Health, owner profile and entities | `health`, `get_profile`, `rebuild_profile` | — | `profile` prints or rebuilds the personal profile | `brain_status`, `inspect_brain_integrity`, `get_profile`, `list_entities`, `entity_profile` |
| Provider plugins and connections | `plugins`, `set_plugin`, `connections`, `connect_token`, `start_oauth`, `confirm_oauth`, `revoke_connection`, `plugin_oauth_app`, `set_plugin_oauth_app`, `delete_plugin_oauth_app` | `plugins`, `setPlugin`, `connections`, `connectToken`, `startOAuth`, `revokeConnection`, `pluginOAuthApp`, `setPluginOAuthApp`, `deletePluginOAuthApp` | — | `connect_link` directs the owner to the console (hosted) |
| Provider sync and push | `sync_jobs`, `create_sync_job`, `run_sync_job`, `delete_sync_job`, `start_push`, `stop_push`, `triggers` | `syncJobs`, `createSyncJob`, `runSyncJob`, `deleteSyncJob`, `startPush`, `stopPush`, `triggers` | — | — |
| Connected tools and actions | `find_tools`, `tool_schema`, `run_tool`, `tool_calls`, `staged_actions`, `approve_action`, `reject_action`, `tool_grants`, `grant_tools`, `revoke_grant` | `findTools`, `toolSchema`, `runTool`, `toolCalls`, `stagedActions`, `approveAction`, `rejectAction`, `toolGrants`, `grantTools`, `revokeGrant` | — | Hosted: `find_tools`, `get_tool_schema`, `run_tool`, `action_status`; no action approval tool |
| Inbound webhooks | `webhooks`, `create_webhook`, `delete_webhook` | `webhooks`, `createWebhook`, `deleteWebhook` | — | — |
| Remote MCP providers | `mcp_servers`, `mcp_catalog`, `connect_mcp_catalog`, `add_mcp_server`, `refresh_mcp_server`, `set_mcp_tool`, `delete_mcp_server`, `enable_mcp_server_tools` | `mcpServers`, `mcpCatalog`, `connectMcpCatalog`, `addMcpServer`, `refreshMcpServer`, `setMcpTool`, `deleteMcpServer`, `enableMcpServerTools` | — | Granted provider tools through the hosted tool surface, not remote-server administration |
| Tool policy and vault | `tool_policies`, `create_tool_policy`, `delete_tool_policy`, `vault_status` | `toolPolicies`, `createToolPolicy`, `deleteToolPolicy`, `vaultStatus` | `vault rotate` (use `--dry-run` to preview) | — |
| Scratchpad and virtual files | — | — | — | `scratch_write`, `scratch_read`, `scratch_promote`; optional `brain_shell` |
