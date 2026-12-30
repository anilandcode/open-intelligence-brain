# Client capability matrix

What each AI client can really do against Open Brain, how it was checked, and the
exact setup that worked. Checked on 2026-12-26 against `main` (server version 2.16.0).

Read [Agent integrations](agent-integrations.md) first for the safety contract; every
path below is bound by it. Nothing here lets a client approve knowledge.

## How to read the evidence

Three levels of proof are used, and each row says which one it has.

| Level | Meaning |
| --- | --- |
| **Driven** | The real client was installed, configured with its own command, and its own health check completed the MCP handshake and listed Open Brain's tools. Transcripts are in [`eval/client-matrix/`](eval/client-matrix/). |
| **Replayed** | The real client could not be run (it needs a vendor account, or is a hosted product that only reaches public HTTPS). The connection shape from the vendor's documentation was replayed against the real server by `brain.client_matrix`, through to a job handoff. This proves the server accepts that shape. It does not prove the vendor's product was used. |
| **Documented** | Taken from the vendor's documentation only. |

Limits that apply to every **Driven** row: the test machine had no model credentials,
so no model chose to call a tool. The handshake, authentication and tool discovery are
real; a model-initiated `tools/call` from inside each product is not shown.

## Matrix

| Client | Hosted MCP (`/mcp`) | Local stdio MCP | REST / SDK | Auth that works | Proof |
| --- | --- | --- | --- | --- | --- |
| Claude Code 2.1.358 | Yes | Yes | Through its shell (`openbrain` CLI or `curl`) | Bearer header; OAuth | Driven (bearer, stdio); OAuth replayed |
| Codex CLI 0.180.0 | Yes | Yes | Through its shell | Bearer from an env var; OAuth | Driven (bearer, OAuth, stdio) |
| Gemini CLI 0.74.1 | Yes | Not tested | Through its shell | Bearer header; OAuth | Driven (bearer); OAuth replayed |
| Grok Build 1.0.116 | Yes | Yes | Through its shell | Bearer header; OAuth | Driven (bearer, stdio); OAuth replayed |
| Hermes Agent 0.19.0 | Yes, needs the `mcp` extra | Not tested | Through its shell | Bearer header with `${ENV}`; OAuth | Driven (bearer); OAuth replayed |
| Antigravity | Yes | Yes per docs | Through its shell | Bearer header; OAuth | Hosted Bearer tested live; OAuth replayed |
| ChatGPT | Yes per docs, public HTTPS only | No | No | OAuth only | Replayed + documented. Not driven: needs a ChatGPT account |
| Google Gemini app | Yes per docs, public HTTPS only | No | No | OAuth only | Replayed + documented. Not driven: needs a US personal Google account |
| grok.com | Yes per docs, public HTTPS only | No | No | OAuth | Replayed + documented. Not driven: needs an xAI account |
| Grok Bot | Yes per docs, public HTTPS only | Not tested | Not tested | OAuth; static header | Replayed + documented. Not driven: needs an xAI account |

"Through its shell" means the client has no native REST or SDK integration, but it can
run commands, so it can call the REST API or the `openbrain` CLI like any script. The
REST job handoff itself is verified by the probe (`POST /api/v1/jobs`, then
`GET /api/v1/jobs/{id}/resume`). No client loads the Python or TypeScript SDK natively.

### Paths that do not work

| Path | Status |
| --- | --- |
| ChatGPT, Gemini app, grok.com to a `localhost` or private address | Unsupported by the vendors. Their servers make the call, so the URL must be public HTTPS. grok.com rejects private addresses outright. |
| ChatGPT or Gemini app with a pasted Brain token header | Unsupported. Their custom-server forms offer OAuth or no authentication, not a static header. Use OAuth. |
| Stdio from any hosted web product | Unsupported. They cannot start a local process. |
| Legacy HTTP+SSE MCP transport | Not offered at `/mcp`. Antigravity and Gemini Enterprise do not support it either. `/api/v1/mcp/sse` was not tested with any client. |
| Provider tools, `brain_shell` over stdio | Not available. Stdio exposes 33 tools; hosted exposes 39. The six hosted-only tools are `brain_shell`, `find_tools`, `get_tool_schema`, `run_tool`, `action_status`, `connect_link`. The five `job_*` tools, the ten `agent_*` tools (five of them `agent_work_*`) and `timeline_query` are on both. |

### Clients that register with a client secret

A client may register as a public PKCE client (`none`) or with a client secret
(`client_secret_post` or `client_secret_basic`). Both work. The probe registers one
client with `client_secret_post` and takes it through token exchange, refresh and a job
handoff. `client_secret_basic` is covered by `api/tests/test_mcp_hosted.py`, not by the
probe. All five driven CLIs registered as public clients, so none of them exercised the
secret path. Open Brain stores only a hash of the secret and compares against it.

### Production differs from `main`

Read-only checks of `https://brain.trulyagentic.io` on 2026-12-26
([transcript](eval/client-matrix/production-discovery.txt)) show discovery working, but
its metadata lists `token_endpoint_auth_methods_supported` as `client_secret_post` and
`client_secret_basic` only. `main` also lists `none`. Clients that check for `none`
before registering as a public client may refuse production until it is redeployed
from `main`. Secret-based clients were refused at the token step before the fix that
this matrix was checked with, so they are also expected to fail on production until
then; that was not tested. No client was registered on production for this check.

## Re-running the checks

```bash
# Against a server you control. Creates one unreviewed job per shape.
cd api
BRAIN_TOKEN=<token> ../.venv/bin/python -m brain.client_matrix --base-url http://127.0.0.1:8000
```

The probe exits non-zero if any shape fails. The same shapes run in CI in `api/tests/test_client_matrix.py`.
Last local output: [`eval/client-matrix/probe.md`](eval/client-matrix/probe.md).

## Setup per client

Replace `https://brain.example` with your public origin (`BRAIN_PUBLIC_BASE_URL`).
Create a per-agent key in the console under Agents & MCP and export it as
`BRAIN_TOKEN`; do not reuse the owner token. For OAuth, leave the header out: the
client opens `/mcp/consent`, where a person pastes a Brain token once.

### Claude Code

```bash
# Hosted, static key
claude mcp add --transport http open-brain https://brain.example/mcp \
  --header "Authorization: Bearer $BRAIN_TOKEN"
# Hosted, OAuth: omit --header, then sign in with /mcp inside Claude Code (per Anthropic docs; not driven here)
# Local stdio
claude mcp add open-brain-stdio -e BRAIN_DATABASE_URL=sqlite:///brain.db \
  -- /absolute/path/to/open-intelligence-brain/.venv/bin/open-brain-mcp
claude mcp list   # expect "✔ Connected"
```

Evidence: [`claude-code.txt`](eval/client-matrix/claude-code.txt),
[`stdio.txt`](eval/client-matrix/stdio.txt). The key is stored in `~/.claude.json`
for the current project.

### Codex

```bash
# Hosted, static key read from the environment at run time (not written to disk)
codex mcp add open-brain --url https://brain.example/mcp --bearer-token-env-var BRAIN_TOKEN
# Hosted, OAuth
codex mcp add open-brain --url https://brain.example/mcp   # starts the browser flow
codex mcp login open-brain --no-browser                     # headless machines
# Local stdio
codex mcp add open-brain-stdio --env BRAIN_DATABASE_URL=sqlite:///brain.db \
  -- /absolute/path/to/open-intelligence-brain/.venv/bin/open-brain-mcp
codex mcp list
```

Config lands in `~/.codex/config.toml` under `[mcp_servers.open-brain]`. The OAuth
flow was completed end to end: Codex registered as a public client, the consent page
accepted a Brain token, and Codex reported "Successfully logged in".
Evidence: [`codex.txt`](eval/client-matrix/codex.txt),
[`codex-oauth.txt`](eval/client-matrix/codex-oauth.txt).

### Gemini CLI

```bash
gemini mcp add -s user --transport http open-brain https://brain.example/mcp \
  --header "Authorization: Bearer $BRAIN_TOKEN"
gemini mcp list   # expect "✓ ... Connected"
```

Two things bit during testing. Without `-s user`, the CLI refuses to write project
settings in an untrusted folder. And MCP servers, including user-level ones, stay
disabled until the folder is trusted (trust it in the CLI, or set
`GEMINI_CLI_TRUST_WORKSPACE=true`). The entry is written to `~/.gemini/settings.json`
with the token in plain text. Evidence: [`gemini-cli.txt`](eval/client-matrix/gemini-cli.txt).

### Grok Build

```bash
grok mcp add --transport http open-brain https://brain.example/mcp \
  --header "Authorization: Bearer $BRAIN_TOKEN"
# OAuth: omit --header, then
grok mcp login open-brain
grok mcp doctor                 # expect "handshake OK" and "39 tools discovered"
grok mcp list-tools open-brain
```

Config lands in `~/.grok/config.toml`; the header is stored in plain text under
`[mcp_servers.open-brain.headers]`. Stdio works with
`grok mcp add open-brain-stdio -e BRAIN_DATABASE_URL=... -- /path/to/open-brain-mcp`.
Evidence: [`grok-build.txt`](eval/client-matrix/grok-build.txt),
[`stdio.txt`](eval/client-matrix/stdio.txt).

### Hermes Agent

```yaml
# ~/.hermes/config.yaml
mcp_servers:
  open-brain:
    url: "https://brain.example/mcp"
    headers:
      Authorization: "Bearer ${BRAIN_TOKEN}"
```

```bash
pip install "hermes-agent[mcp]"   # a plain install cannot speak HTTP MCP
hermes mcp test open-brain         # expect "Connected" and "Tools discovered: 39"
```

A plain `pip install hermes-agent` failed with "requires HTTP transport but
mcp.client.streamable_http is not available"; installing the `mcp` extra fixed it.
`${BRAIN_TOKEN}` is expanded from the environment, so the key stays out of the file.
For OAuth use `hermes mcp add open-brain --url https://brain.example/mcp --auth oauth`.
The older custom HTTP adapter in [`hermes-skill/SKILL.md`](../hermes-skill/SKILL.md)
still works but is no longer needed. Evidence: [`hermes.txt`](eval/client-matrix/hermes.txt).

### Antigravity

For the verified App and IDE setup and the Open Brain key scopes, see
[Antigravity onboarding](agent-integrations.md#antigravity). To configure
direct Bearer auth manually, follow [Antigravity's MCP docs](https://antigravity.google/docs/mcp/)
and add this to
`~/.gemini/config/mcp_config.json` (or `<workspace>/.agents/mcp_config.json`):

```json
{
  "mcpServers": {
    "open-brain": {
      "serverUrl": "https://brain.example/mcp",
      "headers": { "Authorization": "Bearer YOUR_BRAIN_TOKEN" }
    }
  }
}
```

Either `serverUrl` or `url` works. Header values are static; `${VAR}` expansion
is not documented for this file. Antigravity requires Streamable HTTP (which
`/mcp` is). To use OAuth instead of a Bearer header, leave the OAuth client on
**Automatic** and choose **Authenticate**. Antigravity discovers the server through
`/.well-known/oauth-protected-resource` and registers with redirect URI
`https://antigravity.google/oauth-callback`. The probe replays that registration.

### ChatGPT

Not driven: needs a ChatGPT account whose plan and workspace allow custom servers.
From [OpenAI's help article](https://help.openai.com/en/articles/12584461-connecting-custom-mcp-servers-in-chatgpt):

1. Open Plugins, select the plus button, then Add custom MCP server.
2. Enter a name and the URL `https://brain.example/mcp`.
3. Choose OAuth as the authentication method and leave client credentials empty so ChatGPT registers itself.
4. Accept the risk warning and create it. ChatGPT opens `/mcp/consent`; paste a Brain token.

Open Brain meets the requirements in
[OpenAI's auth guide](https://developers.openai.com/plugins/build/auth.md): a 401 with
`resource_metadata`, protected-resource and authorization-server metadata, a
registration endpoint, PKCE S256, and the `resource` parameter. It does not advertise
issuer identification (RFC 9207), so ChatGPT will use its per-connection redirect
`https://chatgpt.com/connector/oauth/{callback_id}`, which the probe replays. ChatGPT
cannot send a static header, cannot reach a private address, and cannot use stdio.

### Google Gemini app

Not driven: Google limits custom apps to people who are 18 or over, in the US, signed
in with a personal Google Account, with History on, in English
([Gemini Apps Help](https://support.google.com/gemini/answer/17209137)).

1. At gemini.google.com open Settings, then Connected Apps.
2. Add a custom app with the MCP server URL `https://brain.example/mcp`.
3. Sign in on the Open Brain consent page with a Brain token.

It can only be added on the web; once added it also works in the mobile app. The probe
replays a registration with a redirect under
`https://oauth-redirect.googleusercontent.com/r/`. One open risk: Open Brain issues a
new refresh token on every refresh, and third-party guides report that Google prefers
refresh tokens that do not rotate. This was not confirmed against Google's own pages,
and may mean periodic re-linking.

### grok.com

Not driven: needs an xAI account. From [xAI's connector docs](https://docs.grok.com/grok/connectors):

1. Go to grok.com/connectors.
2. Select New Connector, then Custom.
3. Enter `https://brain.example/mcp` and complete the sign-in with a Brain token.

The server must be on the public internet; grok.com rejects `localhost` and private
ranges. For a local Brain, use a tunnel and set `BRAIN_PUBLIC_BASE_URL` to the tunnel
origin so OAuth metadata matches. On Business and Enterprise plans an admin must add
the connector first. xAI does not publish the redirect URI it registers, so the probe
uses a placeholder HTTPS callback: the flow is proven, the exact URI is not.

### Grok Bot

Not driven: needs an xAI account. [Grok Bot's MCP page](https://docs.grok.com/grok-bot/mcp)
lists Streamable HTTP, OAuth 2.1 with PKCE and dynamic registration, and static bearer
headers as supported, so add `https://brain.example/mcp` as a custom connector with
either OAuth or an `Authorization: Bearer` header. Custom servers must be on a public
HTTPS URL. Its stdio support runs on the Bot's cloud computer, where `open-brain-mcp`
is unlikely to have your database, so use the hosted URL.

## REST and SDK

For scripts, and for any client with a shell:

```bash
curl -X POST https://brain.example/api/v1/jobs -H "X-Brain-Token: $BRAIN_TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"title": "Handoff", "goal": "Continue the migration", "client": "script"}'
curl https://brain.example/api/v1/jobs/<job_id>/resume -H "X-Brain-Token: $BRAIN_TOKEN"
```

The Python SDK (`Brain.create_job`, `resume_job`, `checkpoint_job`) and the `openbrain
jobs` CLI wrap the same routes; see [`sdks/python/README.md`](../sdks/python/README.md).
REST uses the `X-Brain-Token` header, not `Authorization: Bearer`.
