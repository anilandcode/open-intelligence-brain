# Configuration and environment

The backend's [Settings](../api/brain/config.py) reads process environment variables and a `.env` file relative to the process working directory; environment variables take precedence. Restart the backend and worker after changing their configuration. The examples in [the root env template](../.env.example) and [the VM env template](../deploy/oracle-vm/brain.env.example) do not enumerate every setting.

The **74 settings** below are taken from `Settings.model_fields`. Defaults are declared defaults, not production recommendations; `""` is an empty string. Supply boolean settings as `true` or `false`. Keep tokens, provider credentials, database credentials and vault keys out of git, logs and frontend builds.

## Database and storage

| Environment variable | Type | Default | Behavior |
| --- | --- | --- | --- |
| `BRAIN_DATABASE_URL` | str | `sqlite:///./data/brain.db` | SQLAlchemy connection URL; use PostgreSQL for production. |
| `BRAIN_SEED_DEMO` | bool | `true` | Load sample data at startup when permitted; deployments classified as public never seed demo data. |
| `BRAIN_DB_RLS` | bool | `false` | Enable PostgreSQL row-level security on the migrated workspace-table subset; does not enable RLS on SQLite. |

## Authentication and identity

| Environment variable | Type | Default | Behavior |
| --- | --- | --- | --- |
| `BRAIN_OWNER_TOKEN` | str | `local-dev-token` | Bootstrap owner credential. The published default is only for local development/testing. It is also the deployment operator credential for server-wide actions (vault rotation, shared broker app credentials). |
| `BRAIN_OPERATOR_USER_IDS` | str | `""` | Comma-separated `usr_…` ids of people who may run server-wide actions from a signed-in session. A workspace owner or admin is not a deployment operator. |
| `BRAIN_IDENTITY_PROVIDER` | str | `""` | Optional verifier: `local`, `firebase` or `google`; empty disables human-provider sign-in. |
| `BRAIN_IDENTITY_DEV_CLAIMS` | str | `""` | For local development: JSON map of development credentials to claims. |
| `BRAIN_IDENTITY_FIREBASE_PROJECT_ID` | str | `""` | Project ID used to verify Firebase identity tokens. |
| `BRAIN_IDENTITY_GOOGLE_CLIENT_ID` | str | `""` | Expected Google ID token audience; pair it with the matching web client ID. |
| `BRAIN_BOOTSTRAP_ALLOWED_EMAILS` | str | `""` | Comma-separated first-owner email allowlist; an empty list denies bootstrap on deployments classified as public. |
| `BRAIN_RETIRE_LEGACY_OWNER_GRANTS` | bool | `false` | At startup, delete legacy owner grants for principals other than the current bootstrap token, excluding principals beginning with `brn_`. Also delete OAuth rows tied to those grants. When disabled, log the stale grants instead. |

## Serving and CORS

| Environment variable | Type | Default | Behavior |
| --- | --- | --- | --- |
| `BRAIN_ENV` | str | `development` | Deployment environment. Standard security headers apply in all environments; HSTS is sent in `production` or on HTTPS requests. `production` activates additional startup validation; `test` skips HTTP rate-limit middleware. |
| `BRAIN_PUBLIC_BASE_URL` | str | `http://127.0.0.1:8000` | Advertised origin for OAuth issuers, redirects, and deployed MCP URLs. Classified as public only when it uses HTTPS and has a hostname other than `localhost`, `127.0.0.1`, or `::1`. |
| `BRAIN_BIND_HOST` | str | `127.0.0.1` | Declared bind address used by deployment guards and host validation; does not replace the ASGI server's bind option. |
| `BRAIN_ALLOWED_HOSTS` | str | `""` | Comma-separated extra accepted Host values; wildcard patterns supported. |
| `BRAIN_CORS_ORIGINS` | str | `http://localhost:5173,http://localhost:5186,http://127.0.0.1:5173,http://127.0.0.1:5186` | Comma-separated list of browser origins allowed for cross-origin requests. |
| `BRAIN_CORS_ORIGIN_REGEX` | str | `^https?://(localhost&#124;127\.0\.0\.1)(:\d+)?$` | Additional browser origin regex; empty disables regex matching. |

## LLMs, embeddings and memory engines

| Environment variable | Type | Default | Behavior |
| --- | --- | --- | --- |
| `BRAIN_LLM_EXTRACTION_ENABLED` | bool | `false` | Select the native LLM extraction engine unless strict-local mode is on. The direct chat client can run with an API key even when this flag is off; without a key, it requires this flag and a loopback model URL. |
| `BRAIN_LLM_BASE_URL` | str | `https://api.openai.com/v1` | OpenAI-compatible chat endpoint base URL. |
| `BRAIN_LLM_API_KEY` | str | `""` | Optional provider credential for chat completions. |
| `BRAIN_LLM_MODEL` | str | `gpt-4o-mini` | Model name sent to chat completions. |
| `BRAIN_LLM_TEMPERATURE` | float | `0.0` | Sampling temperature for the native LLM engine, which receives the full document. The direct chat client always sends temperature `0`. |
| `BRAIN_LLM_TIMEOUT` | float | `30.0` | Chat completion request timeout in seconds. |
| `BRAIN_LLM_WINDOW_CHARS` | int | `4000` | Maximum characters per window in direct source-version claim extraction. |
| `BRAIN_LLM_MAX_WINDOWS` | int | `8` | Limits direct model calls per source version after splitting the full source into windows. |
| `BRAIN_LLM_MAX_CLAIMS_PER_VERSION` | int | `25` | Cap on proposals from direct LLM claim extraction per source version. Nonpositive values disable the cap. |
| `BRAIN_LLM_WRITE_ANSWERS` | bool | `true` | Allow model-written, cited answers when the model is configured; otherwise keep extractive answers. |
| `BRAIN_EMBEDDING_PROVIDER` | str | `auto` | `auto` uses an eligible OpenAI-compatible endpoint when configured and otherwise uses keyword-only retrieval. `local` opts into CPU inference, `openai` requires an endpoint URL, and `none` disables vectors. Strict-local mode forbids remote embeddings and local model downloads. |
| `BRAIN_EMBEDDING_BACKFILL_ON_STARTUP` | bool | `false` | Start a background embedding backfill at API boot when a provider is enabled. |
| `BRAIN_EMBEDDING_BASE_URL` | str | `""` | OpenAI-compatible embedding endpoint base URL. |
| `BRAIN_EMBEDDING_API_KEY` | str | `""` | Optional embedding provider credential. |
| `BRAIN_EMBEDDING_MODEL` | str | `text-embedding-3-small` | Model name used for provider embeddings. |
| `BRAIN_LOCAL_EMBEDDING_MODEL` | str | `sentence-transformers/all-MiniLM-L6-v2` | FastEmbed ONNX model. Local inference needs no credentials and only the first uncached load downloads model files. |
| `BRAIN_LOCAL_EMBEDDING_CACHE_DIR` | str | `""` | Model cache directory. Defaults to `FASTEMBED_CACHE_PATH` or `~/.cache/fastembed`. |
| `BRAIN_LOCAL_EMBEDDING_MIN_SIMILARITY` | float | `0.30` | Minimum local cosine score for vector retrieval. Recalibrate when changing the local model. |
| `BRAIN_LOCAL_ANSWER_MIN_SIMILARITY` | float | `0.45` | Stricter cosine floor for an unambiguous local paraphrase without shared topic words. Similarity alone does not ground compound clauses or override a lexical near miss. |
| `BRAIN_SUPERMEMORY_BASE_URL` | str | `https://api.supermemory.ai` | Optional Supermemory service origin. |
| `BRAIN_SUPERMEMORY_API_KEY` | str | `""` | Supermemory engine credential; an unset key leaves local extraction available. |
| `BRAIN_SUPERMEMORY_TIMEOUT` | float | `10.0` | Supermemory request timeout in seconds. |
| `BRAIN_STRICT_LOCAL` | bool | `false` | Select the deterministic engine and disable configured chat model calls; does not mean that every integration is off. |
| `BRAIN_JEV_URL` | str | `""` | Jev shadow provider URL for evaluation. When empty, evaluation still compares deterministic results with Jev at `http://localhost:5186`; a failed Jev request produces a neutral result. |

### Model providers and fallback

An owner or admin can register any number of model endpoints per workspace (`openbrain models`, or `/api/v1/model-providers`). API keys are sealed in the [vault](security-hardening-ops.md), so a vault key must be configured; a loopback endpoint may have no key.

| `kind` | Request sent | Base URL examples |
| --- | --- | --- |
| `openai_chat` (default) | `POST {base}/chat/completions`, bearer key | `https://api.openai.com/v1`; Gemini's compatible endpoint `https://generativelanguage.googleapis.com/v1beta/openai`; a local Ollama `http://127.0.0.1:11434/v1` |
| `openai_responses` | `POST {base}/responses`, bearer key, `store: false` | `https://api.openai.com/v1` |
| `anthropic_messages` | `POST {base}/messages`, `x-api-key`, `anthropic-version: 2026-10-21`, `max_tokens` 8192, no temperature | `https://api.anthropic.com/v1` |

These take API keys. A Claude, ChatGPT or Gemini chat subscription is not an API key and cannot be entered here.

- With at least one enabled provider, the workspace's chat model calls (claim extraction, cited answers, dreaming, owner profile, native extraction engine) use only those providers, in order. If none can answer, the Brain falls back to deterministic extraction and quoted answers. It does not fall back to `BRAIN_LLM_BASE_URL`.
- With no enabled provider, the `BRAIN_LLM_*` endpoint above applies as before.
- HTTP 401, 402, 403 and 429 rest the key that was used (401/403 for 5 minutes, 402 for an hour, 429 for a minute or `Retry-After`) and try the provider's next key. Timeouts, connection errors, 408 and 5xx move on and try that provider last for a minute. Other errors move on. These cooldowns are kept in memory per process.
- A base URL must be `https`, or `http` on loopback. When `BRAIN_PUBLIC_BASE_URL` is public or `BRAIN_ENV=production`, it must be `https` on a public host.
- `BRAIN_STRICT_LOCAL` disables hosted model providers and allows embeddings only from an already-cached local model. Providers and keys are not part of workspace export or transfer.

#### Local coding agents

A self-hosted Brain can also use a coding agent installed on the same machine, signed in with your own plan. The Brain runs the vendor's official program; it never reads or copies its login.

| `kind` | Program | Sign in once | Command the Brain runs |
| --- | --- | --- | --- |
| `antigravity_cli` | Google Antigravity CLI (`agy`, from `curl -fsSL https://antigravity.google/cli \| bash`) | `agy login` | `agy --no-server --disable-slash-commands --settings='{"permissions":{"deny":["read_file(*)","write_file(*)","read_url(*)","execute_url(*)","command(*)","unsandboxed(*)","mcp(*)"]}}' --output-format json --print=<prompt>` |
| `codex_cli` | OpenAI Codex CLI (`codex`) | `codex login` | `codex exec --ephemeral --ignore-user-config --ignore-rules --no-read-memories --no-subagents --sandbox read-only --web-search disabled --disable shell_tool ... --json -` |
| `claude_code` | Claude Code (`claude`) | `claude`, then `/login` | `claude --print --output-format json --tools "" --strict-mcp-config --setting-sources "" --disable-slash-commands --no-session-persistence` |

- Add one with `openbrain models add codex --kind codex_cli --model default`; no base URL or key is needed. `--model` takes a model name the program accepts, or `default` for its own choice. `openbrain models agents` (`GET /api/v1/model-providers/local-agents`) lists the installed programs, versions and sign-in state without sending a prompt.
- Antigravity takes the prompt as an argument (up to about 120 KB), is checked with `agy login --status` before each call because a signed-out `agy -p` waits for a browser sign-in, and reports plan quota through `agy usage --json` in the status list.
- Each call starts the program in a new empty temporary folder with tools, web search, MCP servers, plugins, memories and user settings off, and passes only `PATH`, `HOME`, locale, proxy and certificate variables plus `CODEX_HOME` or `CLAUDE_CONFIG_DIR`. The prompt goes on stdin, except for Antigravity.
- Agents are zero-cost links and are placed before API providers when added. A missing, signed-out, failing or timed-out (180 seconds by default) agent moves on to the next provider.
- An optional key is passed as `CODEX_API_KEY` or `ANTHROPIC_API_KEY` for that run only. Antigravity uses only its own sign-in.
- `BRAIN_AGENT_ANTIGRAVITY_PATH`, `BRAIN_AGENT_CODEX_PATH` and `BRAIN_AGENT_CLAUDE_PATH` point at a program that is not on `PATH`.
- A hosted Brain (`BRAIN_ENV=production` or a public `BRAIN_PUBLIC_BASE_URL`) refuses these kinds; a laptop bridge for hosted Brains is separate work.
- Check each vendor's terms for automated use of a subscription plan.

## MCP and OAuth

| Environment variable | Type | Default | Behavior |
| --- | --- | --- | --- |
| `BRAIN_MCP_HOSTED` | bool | `true` | Register Streamable HTTP and its discovery/OAuth routes at startup. Legacy HTTP and stdio are separate. |
| `BRAIN_MCP_OAUTH_TRUSTED_REDIRECT_HOSTS` | str | `claude.ai,claude.com,chatgpt.com,cursor:,vscode:` | Comma-separated HTTPS hosts or app schemes treated as trusted for client redirect consent. HTTP and HTTPS redirects to `localhost`, `127.0.0.1`, and `::1` are trusted automatically. |
| `BRAIN_MCP_OAUTH_TRUSTED_REDIRECTS_ONLY` | bool | `false` | Reject untrusted redirect destinations instead of requiring extra confirmation. |

## Plugins and connectors

| Environment variable | Type | Default | Behavior |
| --- | --- | --- | --- |
| `BRAIN_MAB_BRIDGE_URL` | str | `""` | Optional broker control-plane origin; empty leaves broker-backed connection features unavailable. |
| `BRAIN_MAB_SERVICE_TOKEN` | str | `""` | Service credential for the broker control plane. |
| `BRAIN_PLUGIN_OAUTH_CLIENTS` | str | `""` | Operator JSON mapping native plugin IDs to `client_id` and optional `client_secret` (defaults to `""`) for authorization, code exchange, and refresh. Workspace OAuth apps take precedence. |
| `BRAIN_GOOGLE_PUBSUB_TOPIC` | str | `""` | Pub/Sub topic used for Gmail push watches. |
| `BRAIN_GOOGLE_PUBSUB_AUDIENCE` | str | `""` | Expected audience for Google authenticated push. |
| `BRAIN_GOOGLE_PUBSUB_SERVICE_ACCOUNT` | str | `""` | Expected service-account identity for Google authenticated push. |
| `BRAIN_WATCH_MAX_DOCUMENTS` | int | `50` | Declared but unused; does not limit documents fetched by a watch. |

## Vault and security

| Environment variable | Type | Default | Behavior |
| --- | --- | --- | --- |
| `BRAIN_VAULT_KEY` | str | `""` | Single local key in standard or URL-safe Base64, decoding to 32 bytes. |
| `BRAIN_VAULT_KEYS` | str | `""` | Comma-separated local keyring in `kid:base64url32` format. Each key uses URL-safe Base64 and decodes to 32 bytes; key IDs must be unique and match `[a-z0-9-]{1,16}`. The first key wraps new entries unless OCI KMS is configured. |
| `BRAIN_VAULT_KEY_FILE` | str | `~/.brain-vault-key` | Local key file fallback. Empty disables this fallback. |
| `BRAIN_VAULT_OCI_KEY_OCID` | str | `""` | OCI Vault key OCID; requires the crypto endpoint and OCI dependency. |
| `BRAIN_VAULT_OCI_CRYPTO_ENDPOINT` | str | `""` | OCI KMS crypto endpoint; requires the key OCID and OCI dependency. |

## Rate limits and tool policies

| Environment variable | Type | Default | Behavior |
| --- | --- | --- | --- |
| `BRAIN_RATE_LIMIT_ENABLED` | bool | `true` | Enable the in-process HTTP rate limiter outside the test environment. |
| `BRAIN_RATE_LIMIT_AUTH_PER_MINUTE` | int | `30` | Per-caller limit for paths beginning with `/api/v1/auth`, regardless of method except `OPTIONS`. |
| `BRAIN_RATE_LIMIT_WRITE_PER_MINUTE` | int | `150` | Per-caller limit on `POST`, `PUT`, `PATCH`, and `DELETE` outside the auth bucket. |
| `BRAIN_RATE_LIMIT_READ_PER_MINUTE` | int | `600` | Per-caller limit on other methods outside the auth bucket, excluding bypasses. |
| `BRAIN_TOOL_READS_PER_MINUTE` | int | `60` | Connected-tool read limit per workspace and connection owner. |
| `BRAIN_TOOL_STAGES_PER_HOUR` | int | `30` | Connected-tool staging limit per workspace and connection owner. |

The HTTP limiter skips `OPTIONS` and paths beginning with `/health`, `/favicon`, or `/assets`. It buckets callers by credential or by client IP when no credential is supplied. Requests carrying credentials also share a per-IP ceiling of four times the caller limit in each bucket when a client address is available.

## Dreaming, scratchpad, virtual files and retrieval

| Environment variable | Type | Default | Behavior |
| --- | --- | --- | --- |
| `BRAIN_DREAMING_ENABLED` | bool | `true` | Allow the background dreaming subsystem. |
| `BRAIN_DREAMING_DEBOUNCE_SECONDS` | int | `60` | Delay used to coalesce dreaming requests. Manual runs skip the delay. |
| `BRAIN_MAX_PROPOSALS_PER_VERSION` | int | `12` | Cap on deterministically extracted proposals per source version. Nonpositive values disable the cap; evidence spans are stored before the cap is applied. |
| `BRAIN_ANSWER_MIN_SIMILARITY` | float | `0.55` | Minimum raw dot product for embedding-backed answer matching. Remote vectors are not normalized before comparison. |
| `BRAIN_DEFAULT_REVIEW_DAYS` | int | `90` | Default review interval on approval for time-sensitive items. |
| `BRAIN_UNUSED_AFTER_DAYS` | int | `120` | Cutoff for classifying knowledge as unused in gardening reports. |
| `BRAIN_GARDENING_MIN_DAYS` | int | `6` | Minimum days between gardening digest sends per workspace unless the send is forced. |
| `BRAIN_SCRATCHPAD_DEFAULT_DAYS` | int | `7` | Default lifetime for agent scratch notes. |
| `BRAIN_SCRATCHPAD_MAX_DAYS` | int | `30` | Maximum lifetime for agent scratch notes. |
| `BRAIN_SCRATCHPAD_MAX_NOTES` | int | `200` | Maximum live scratch notes per workspace and author. |
| `BRAIN_FS_ENABLED` | bool | `false` | Enable the virtual Brain file tools; not access to host files. |
| `BRAIN_FS_MAX_COMMAND_CHARS` | int | `2000` | Maximum character length of the virtual-shell command and of `cwd`, each checked separately. |
| `BRAIN_FS_MAX_PIPELINE_STAGES` | int | `8` | Maximum number of virtual-shell pipeline stages. |
| `BRAIN_FS_MAX_OUTPUT_CHARS` | int | `30000` | Maximum characters returned by a virtual-shell command. |
| `BRAIN_FS_MAX_STAGE_BYTES` | int | `2000000` | Maximum UTF-8 bytes of text buffered for a virtual-shell stage. |
| `BRAIN_FS_MAX_SCAN_BYTES` | int | `50000000` | Maximum UTF-8 bytes of text scanned from virtual-file content during a command. |
| `BRAIN_FS_TIMEOUT_SECONDS` | float | `5.0` | Time budget in seconds for virtual-shell command execution. |
| `BRAIN_FS_MAX_LS_ENTRIES` | int | `500` | Maximum entries returned per virtual-shell `ls` invocation. |
| `BRAIN_FS_MAX_CONCURRENT_PER_CREDENTIAL` | int | `2` | Process-local limit on simultaneous virtual-shell requests per workspace and credential, or per workspace and actor when there is no credential ID. |

The five rate-limit values must be at least 1; dreaming debounce may be 0. Virtual-file limits must be positive, and their timeout must be finite. See [API behavior](api-reference.md) and [database behavior](data-model.md) for how limits and RLS are applied.

## Runtime variables outside Settings

| Variable | Read by / behavior |
| --- | --- |
| `BRAIN_FRONTEND_DIR` | FastAPI checks this directory for `index.html` first, then the packaged `brain/_console` directory and checkout `web/dist`. |
| `BRAIN_HERMES_URL` | Optional Hermes messaging endpoint; no endpoint by default. |
| `BRAIN_HERMES_CHANNEL` | Hermes destination channel; defaults to `digital-brain`. |
| `OPEN_BRAIN_HOME` | Personal `open-brain` data directory, default `~/.open-brain`; `--data-dir` overrides it on supported commands. |
| `OPENBRAIN_URL` | Developer CLI API origin, default `http://localhost:8000`; `--url` overrides it. |
| `OPENBRAIN_TOKEN` | Developer CLI machine token, default `local-dev-token`; `--token` overrides it unless a human session is set. |
| `OPENBRAIN_WORKSPACE` | Developer CLI workspace selection; `--workspace` overrides it. If unset, normal server workspace resolution applies. |
| `BRAIN_SESSION` | Developer CLI human session; takes precedence over machine-token flags and environment variables. |
| `BRAIN_TOKEN` | Machine token for `python -m brain.client_matrix`; alternative to passing `--token`. |
| `K_SERVICE` | Cloud Run platform signal: when nonempty, the deployment guard adds `*.run.app` to trusted Host values. |

## Web build variables

Vite values are public, build-time inputs. Rebuild the web app to change them.

| Variable | Behavior |
| --- | --- |
| `VITE_API_URL` | Browser API origin; empty uses the browser's current origin. Vite's dev proxy defaults to `http://localhost:8000` when the variable is absent or empty. |
| `VITE_GOOGLE_CLIENT_ID` | Enables the browser's Google sign-in flow when supported by the server. Use the same ID as `BRAIN_IDENTITY_GOOGLE_CLIENT_ID`. |
| `VITE_SHOW_LANDING` | Only the literal string `true` enables the marketing landing route. With landing disabled, a bare URL opens the console if signed in and login otherwise. |
| `VITE_CONSOLE_URL` | Optional absolute console origin for landing-page links. |
| `VITE_SITE_URL` | Optional absolute marketing-site origin for the access gate's Back to home button when landing is disabled. |
| `VITE_API_TOKEN` | Not used as a runtime credential by the console; the wheel recipe clears it. Never put a token in a Vite variable. |

## Engine image and LLM proxy

The root [Dockerfile](../Dockerfile) packages the Brain API with Uvicorn, the console, Supermemory, the proxy, and embedding weights. The [standalone engine Dockerfile](../engine/Dockerfile) includes the engine and proxy but does not install the Brain API or Uvicorn or bake the weights. Both use [engine/entrypoint.sh](../engine/entrypoint.sh), which starts [the proxy](../engine/llm_proxy.py) and engine and then attempts to launch the API.

| Variable | Default / behavior |
| --- | --- |
| `PROXY_UPSTREAM` | Required by the entrypoint: OpenAI-compatible provider base URL, including its API path (usually `/v1`). |
| `PROXY_API_KEY` | Required by the entrypoint: upstream model provider credential used by the proxy. The engine child inherits it from the container environment. |
| `PROXY_LISTEN_HOST`, `PROXY_LISTEN_PORT` | Proxy binds to `127.0.0.1:6799` by default. The entrypoint expects it on loopback. |
| `PROXY_UA` | Upstream User-Agent; defaults to `curl/8.7.1`. |
| `PROXY_VERBOSE` | Defaults to `1`, which logs response body excerpts. `0`, empty, or `false` disable verbose logging. |
| `PROXY_LOG_BODIES`, `PROXY_BODY_DIR` | Writing error response bodies to disk is off by default (`0`); directory defaults to `/tmp`. This does not control verbose logs. Keep both body capture and verbose logging off when processing sensitive data. |
| `SUPERMEMORY_ENGINE_PORT` | Defaults to `6767`; passed to the engine child as both `PORT` and `SUPERMEMORY_PORT`. |
| `PORT` | Public API port in the parent container; defaults to `8080`. |
| `SUPERMEMORY_DATA_DIR` | Writable engine data directory, default `/tmp/.supermemory`. |
| `SUPERMEMORY_MODELS_CACHE` | Source directory for embedding weights, default `/opt/engine/models`. Only the root image bakes weights into this directory. |
| `OPENAI_BASE_URL` | Engine-side model URL; defaults to the loopback proxy origin **without** `/v1`. |
| `OPENAI_API_KEY` | Engine-side placeholder by default; the proxy sends `PROXY_API_KEY` upstream. |
| `ENGINE_BIN`, `PROXY_SCRIPT`, `APP_DIR`, `UVICORN` | Process/path overrides; defaults are `/usr/local/bin/supermemory-server`, `/opt/engine/llm_proxy.py`, `/srv/api`, and `uvicorn`. |
| `SUPERMEMORY_DISABLE_TELEMETRY`, `SUPERMEMORY_NO_UPDATE_CHECK`, `SUPERMEMORY_NO_STARTUP_ANIMATION`, `SUPERMEMORY_NO_OPEN`, `SUPERMEMORY_NO_COLOR` | Both images set these to `true`. |
| `SUPERMEMORY_EMBEDDING_RAM_LIMIT` | Both images default to `0.25gb`. |
| `SUPERMEMORY_MCP`, `SUPERMEMORY_RUN_CRONS_AT_BOOT` | The root image sets both to `false`. |
| `OPENAI_MODEL` | The root image defaults to `deepseek/deepseek-v4.1-flash`. |

The entrypoint discovers the engine's generated local credential and supplies `BRAIN_SUPERMEMORY_BASE_URL` and `BRAIN_SUPERMEMORY_API_KEY` to FastAPI. It unsets the process environment variable `BRAIN_STRICT_LOCAL`, but a true value in the app's `.env` still selects the deterministic engine. With strict-local mode off, `BRAIN_LLM_EXTRACTION_ENABLED=true` selects the native LLM engine ahead of co-located Supermemory. See [Cloud Run deployment](deploy-cloud-run.md).

## Production fail-closed checks

The [deployment guard](../api/brain/deploy_guard.py) runs before schema creation and migrations. The SQLAlchemy engine is built at import time, which can also create the SQLite database's parent directory. A weak token (empty, published default or fewer than 20 characters) is refused except in development/test when the advertised origin is not classified as public and the declared bind host is loopback or empty. Public classification follows the HTTPS and hostname rule for `BRAIN_PUBLIC_BASE_URL` above; it is separate from the bind check, which recognizes loopback IP addresses. On deployments classified as public, a token shorter than 32 characters logs a warning even if it meets the minimum. Host validation and local-only middleware are additional layers, not a substitute for configuring the actual bind address and ingress.

With `BRAIN_ENV=production`, startup also refuses enabled demo seeding, a SQLite URL and a `BRAIN_PUBLIC_BASE_URL` without the `https://` prefix. Use PostgreSQL, disable demo data and configure an HTTPS origin and a strong random owner token. Settings validation checks supplied vault keys; OCI options must be supplied together and the optional `oci` package must be installed. See the [security baseline](security.md) and [OCI guide](../deploy/oracle-vm/README.md).

## Vault key resolution

For local keys, the [vault](../api/brain/plugins/vault.py) uses `BRAIN_VAULT_KEYS` first, then `BRAIN_VAULT_KEY`. Without OCI KMS it next tries `BRAIN_VAULT_KEY_FILE` unless disabled; it can create the file with mode `0600` and rejects files accessible to group or others. The first local key wraps new entries and retained keys can unwrap older entries.

With both OCI settings, OCI KMS is the active wrapper for new entries; explicit local keys can still unwrap older entries, but the local file fallback is not used. If no key is available, vault operations fail as unavailable. See the [rotation runbook](security-hardening-ops.md) before changing or removing a key.
