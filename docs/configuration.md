# Configuration and environment

The backend's [Settings](../api/brain/config.py) reads process environment variables and a `.env` file relative to the process working directory; environment variables take precedence. Restart the backend and worker after changing their configuration. The examples in [the root env template](../.env.example) and [the VM env template](../deploy/oracle-vm/brain.env.example) do not enumerate every setting.

The **74 settings** below are taken from `Settings.model_fields`. Defaults are declared defaults, not production recommendations; `""` is an empty string. Supply boolean settings as `true` or `false`. Keep tokens, provider credentials, database credentials and vault keys out of git, logs and frontend builds.

## Database and storage

| Environment variable | Type | Default | Behavior |
| --- | --- | --- | --- |
| `BRAIN_DATABASE_URL` | str | `sqlite:///./data/brain.db` | SQLAlchemy connection URL; use PostgreSQL for production. |
| `BRAIN_SEED_DEMO` | bool | `true` | Load sample data at startup when permitted; public startup never seeds demo data. |
| `BRAIN_DB_RLS` | bool | `false` | Enable PostgreSQL row-level security on the migrated workspace-table subset; does not enable RLS on SQLite. |

## Authentication and identity

| Environment variable | Type | Default | Behavior |
| --- | --- | --- | --- |
| `BRAIN_OWNER_TOKEN` | str | `local-dev-token` | Bootstrap owner credential. The published default is only for local development/testing. |
| `BRAIN_IDENTITY_PROVIDER` | str | `""` | Optional verifier: `local`, `firebase` or `google`; empty disables human-provider sign-in. |
| `BRAIN_IDENTITY_DEV_CLAIMS` | str | `""` | For local development: JSON map of development credentials to claims. |
| `BRAIN_IDENTITY_FIREBASE_PROJECT_ID` | str | `""` | Project ID used to verify Firebase identity tokens. |
| `BRAIN_IDENTITY_GOOGLE_CLIENT_ID` | str | `""` | Expected Google ID token audience; pair it with the matching web client ID. |
| `BRAIN_BOOTSTRAP_ALLOWED_EMAILS` | str | `""` | Comma-separated first-owner email allowlist; an empty list on a public deployment denies bootstrap. |
| `BRAIN_RETIRE_LEGACY_OWNER_GRANTS` | bool | `false` | Retire legacy owner grants for previous bootstrap tokens at startup, rather than just logging them. |

## Serving and CORS

| Environment variable | Type | Default | Behavior |
| --- | --- | --- | --- |
| `BRAIN_ENV` | str | `development` | Deployment environment. `production` activates startup validation and production response headers; `test` skips HTTP rate-limit middleware. |
| `BRAIN_PUBLIC_BASE_URL` | str | `http://127.0.0.1:8000` | Advertised origin for OAuth issuers, redirects, and deployed MCP URLs. |
| `BRAIN_BIND_HOST` | str | `127.0.0.1` | Declared bind address used by deployment guards and host validation; does not replace the ASGI server's bind option. |
| `BRAIN_ALLOWED_HOSTS` | str | `""` | Comma-separated extra accepted Host values; wildcard patterns supported. |
| `BRAIN_CORS_ORIGINS` | str | `http://localhost:5173,http://localhost:5186,http://127.0.0.1:5173,http://127.0.0.1:5186` | Comma-separated list of browser origins allowed for cross-origin requests. |
| `BRAIN_CORS_ORIGIN_REGEX` | str | `^https?://(localhost&#124;127\.0\.0\.1)(:\d+)?$` | Additional browser origin regex; empty disables regex matching. |

## LLMs, embeddings and memory engines

| Environment variable | Type | Default | Behavior |
| --- | --- | --- | --- |
| `BRAIN_LLM_EXTRACTION_ENABLED` | bool | `false` | Request LLM extraction; a loopback model endpoint can be used without an API key when explicitly enabled. |
| `BRAIN_LLM_BASE_URL` | str | `https://api.openai.com/v1` | OpenAI-compatible chat endpoint base URL. |
| `BRAIN_LLM_API_KEY` | str | `""` | Optional provider credential for chat completions. |
| `BRAIN_LLM_MODEL` | str | `gpt-4o-mini` | Model name sent to chat completions. |
| `BRAIN_LLM_TEMPERATURE` | float | `0.0` | Chat completion sampling temperature. |
| `BRAIN_LLM_TIMEOUT` | float | `30.0` | Chat completion request timeout in seconds. |
| `BRAIN_LLM_WINDOW_CHARS` | int | `4000` | Maximum characters in an extraction window. |
| `BRAIN_LLM_MAX_WINDOWS` | int | `8` | Maximum extraction windows read per source version. |
| `BRAIN_LLM_MAX_CLAIMS_PER_VERSION` | int | `25` | Maximum LLM-extracted claims proposed per source version. |
| `BRAIN_LLM_WRITE_ANSWERS` | bool | `true` | Allow model-written, cited answers when the model is configured; otherwise keep extractive answers. |
| `BRAIN_EMBEDDING_BASE_URL` | str | `""` | Optional embedding provider base URL; empty uses the built-in lexical embedder. |
| `BRAIN_EMBEDDING_API_KEY` | str | `""` | Optional embedding provider credential. |
| `BRAIN_EMBEDDING_MODEL` | str | `text-embedding-3-small` | Model name used for provider embeddings. |
| `BRAIN_SUPERMEMORY_BASE_URL` | str | `https://api.supermemory.ai` | Optional Supermemory service origin. |
| `BRAIN_SUPERMEMORY_API_KEY` | str | `""` | Supermemory engine credential; an unset key leaves local extraction available. |
| `BRAIN_SUPERMEMORY_TIMEOUT` | float | `10.0` | Supermemory request timeout in seconds. |
| `BRAIN_STRICT_LOCAL` | bool | `false` | Select the deterministic engine and disable configured chat model calls; does not mean that every integration is off. |
| `BRAIN_JEV_URL` | str | `""` | Optional Jev evaluation URL; empty leaves the deterministic evaluation provider. |

## MCP and OAuth

| Environment variable | Type | Default | Behavior |
| --- | --- | --- | --- |
| `BRAIN_MCP_HOSTED` | bool | `true` | Register Streamable HTTP and its discovery/OAuth routes at startup. Legacy HTTP and stdio are separate. |
| `BRAIN_MCP_OAUTH_TRUSTED_REDIRECT_HOSTS` | str | `claude.ai,claude.com,chatgpt.com,cursor:,vscode:` | Comma-separated HTTPS hosts or app schemes treated as trusted for client redirect consent. Loopback redirects are also trusted. |
| `BRAIN_MCP_OAUTH_TRUSTED_REDIRECTS_ONLY` | bool | `false` | Reject untrusted redirect destinations instead of requiring extra confirmation. |

## Plugins and connectors

| Environment variable | Type | Default | Behavior |
| --- | --- | --- | --- |
| `BRAIN_MAB_BRIDGE_URL` | str | `""` | Optional broker control-plane origin; empty leaves broker-backed connection features unavailable. |
| `BRAIN_MAB_SERVICE_TOKEN` | str | `""` | Service credential for the broker control plane. |
| `BRAIN_PLUGIN_OAUTH_CLIENTS` | str | `""` | Operator JSON mapping plugin IDs to client ID and secret pairs for server-side OAuth refresh. |
| `BRAIN_GOOGLE_PUBSUB_TOPIC` | str | `""` | Pub/Sub topic used for Gmail push watches. |
| `BRAIN_GOOGLE_PUBSUB_AUDIENCE` | str | `""` | Expected audience for Google authenticated push. |
| `BRAIN_GOOGLE_PUBSUB_SERVICE_ACCOUNT` | str | `""` | Expected service-account identity for Google authenticated push. |
| `BRAIN_WATCH_MAX_DOCUMENTS` | int | `50` | Maximum changed documents fetched per legacy folder-watch run. |

## Vault and security

| Environment variable | Type | Default | Behavior |
| --- | --- | --- | --- |
| `BRAIN_VAULT_KEY` | str | `""` | Single URL-safe base64 local key decoding to 32 bytes. |
| `BRAIN_VAULT_KEYS` | str | `""` | Comma-separated local keyring in `kid:base64url32` format. First key wraps new entries unless OCI KMS is configured. |
| `BRAIN_VAULT_KEY_FILE` | str | `~/.brain-vault-key` | Local key file fallback. Empty disables this fallback. |
| `BRAIN_VAULT_OCI_KEY_OCID` | str | `""` | OCI Vault key OCID; requires the crypto endpoint and OCI dependency. |
| `BRAIN_VAULT_OCI_CRYPTO_ENDPOINT` | str | `""` | OCI KMS crypto endpoint; requires the key OCID and OCI dependency. |

## Rate limits and tool policies

| Environment variable | Type | Default | Behavior |
| --- | --- | --- | --- |
| `BRAIN_RATE_LIMIT_ENABLED` | bool | `true` | Enable the in-process HTTP rate limiter outside the test environment. |
| `BRAIN_RATE_LIMIT_AUTH_PER_MINUTE` | int | `30` | Per-caller limit on authentication requests. |
| `BRAIN_RATE_LIMIT_WRITE_PER_MINUTE` | int | `150` | Per-caller limit on write requests outside the auth bucket. |
| `BRAIN_RATE_LIMIT_READ_PER_MINUTE` | int | `600` | Per-caller limit on read requests outside the auth bucket. |
| `BRAIN_TOOL_READS_PER_MINUTE` | int | `60` | Default per-credential connected-tool read limit. |
| `BRAIN_TOOL_STAGES_PER_HOUR` | int | `30` | Default per-credential connected-tool stage limit. |

## Dreaming, scratchpad, virtual files and retrieval

| Environment variable | Type | Default | Behavior |
| --- | --- | --- | --- |
| `BRAIN_DREAMING_ENABLED` | bool | `true` | Allow the background dreaming subsystem. |
| `BRAIN_DREAMING_DEBOUNCE_SECONDS` | int | `60` | Minimum delay used to coalesce dreaming requests. |
| `BRAIN_MAX_PROPOSALS_PER_VERSION` | int | `12` | Cap locally extracted proposals per source version. Zero disables the cap; evidence spans can still be stored. |
| `BRAIN_ANSWER_MIN_SIMILARITY` | float | `0.55` | Cosine similarity threshold for embedding-backed answer matching. |
| `BRAIN_DEFAULT_REVIEW_DAYS` | int | `90` | Default review interval on approval for time-sensitive items. |
| `BRAIN_UNUSED_AFTER_DAYS` | int | `120` | Cutoff for classifying knowledge as unused in gardening reports. |
| `BRAIN_GARDENING_MIN_DAYS` | int | `6` | Minimum time between gardening digest sends. |
| `BRAIN_SCRATCHPAD_DEFAULT_DAYS` | int | `7` | Default lifetime for agent scratch notes. |
| `BRAIN_SCRATCHPAD_MAX_DAYS` | int | `30` | Maximum lifetime for agent scratch notes. |
| `BRAIN_SCRATCHPAD_MAX_NOTES` | int | `200` | Maximum live scratch notes per author. |
| `BRAIN_FS_ENABLED` | bool | `false` | Enable the virtual Brain file tools; not access to host files. |
| `BRAIN_FS_MAX_COMMAND_CHARS` | int | `2000` | Maximum virtual-shell command length in characters. |
| `BRAIN_FS_MAX_PIPELINE_STAGES` | int | `8` | Maximum number of virtual-shell pipeline stages. |
| `BRAIN_FS_MAX_OUTPUT_CHARS` | int | `30000` | Maximum characters returned by a virtual-shell command. |
| `BRAIN_FS_MAX_STAGE_BYTES` | int | `2000000` | Maximum bytes held for a virtual-shell stage. |
| `BRAIN_FS_MAX_SCAN_BYTES` | int | `50000000` | Maximum bytes scanned by a virtual-shell command. |
| `BRAIN_FS_TIMEOUT_SECONDS` | float | `5.0` | Time budget in seconds for virtual-shell command execution. |
| `BRAIN_FS_MAX_LS_ENTRIES` | int | `500` | Maximum entries returned by virtual-shell directory listing. |
| `BRAIN_FS_MAX_CONCURRENT_PER_CREDENTIAL` | int | `2` | Maximum simultaneous virtual-shell requests per credential. |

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
| `K_SERVICE` | Cloud Run platform signal: when set, the deployment guard adds `*.run.app` to trusted Host values. |

## Web build variables

Vite values are public, build-time inputs. Rebuild the web app to change them.

| Variable | Behavior |
| --- | --- |
| `VITE_API_URL` | Browser API origin; empty uses the browser's current origin. Vite's dev proxy defaults to `http://localhost:8000` when the variable is absent. |
| `VITE_GOOGLE_CLIENT_ID` | Enables the browser's Google sign-in flow when supported by the server. Use the same ID as `BRAIN_IDENTITY_GOOGLE_CLIENT_ID`. |
| `VITE_SHOW_LANDING` | Only the literal string `true` enables the marketing landing route; otherwise it leads to login. |
| `VITE_CONSOLE_URL` | Optional absolute console origin for landing-page links. |
| `VITE_SITE_URL` | Optional absolute marketing-site origin for console/login links. |
| `VITE_API_TOKEN` | Not used as a runtime credential by the console; the wheel recipe clears it. Never put a token in a Vite variable. |

## Engine image and LLM proxy

These are consumed by [engine/entrypoint.sh](../engine/entrypoint.sh), [engine/llm_proxy.py](../engine/llm_proxy.py), or passed to the engine by [its image](../engine/Dockerfile).

| Variable | Default / behavior |
| --- | --- |
| `PROXY_UPSTREAM` | Required by the entrypoint: OpenAI-compatible provider base URL, including its API path (usually `/v1`). |
| `PROXY_API_KEY` | Required by the entrypoint: upstream model provider credential. |
| `PROXY_LISTEN_HOST`, `PROXY_LISTEN_PORT` | Proxy binds to `127.0.0.1:6799` by default. The entrypoint expects it on loopback. |
| `PROXY_UA` | Upstream User-Agent; defaults to `curl/8.7.1`. |
| `PROXY_VERBOSE` | Defaults to `1`; `0`, empty or `false` disable verbose logging. |
| `PROXY_LOG_BODIES`, `PROXY_BODY_DIR` | Body capture is off by default (`0`); directory defaults to `/tmp`. Leave capture off when processing sensitive data. |
| `SUPERMEMORY_ENGINE_PORT` | Defaults to `6767`; passed to the engine child as both `PORT` and `SUPERMEMORY_PORT`. |
| `PORT` | Public API port in the parent container; defaults to `8080`. |
| `SUPERMEMORY_DATA_DIR` | Writable engine data directory, default `/tmp/.supermemory`. |
| `SUPERMEMORY_MODELS_CACHE` | Baked source of embedding weights, default `/opt/engine/models`. |
| `OPENAI_BASE_URL` | Engine-side model URL; defaults to the loopback proxy origin **without** `/v1`. |
| `OPENAI_API_KEY` | Engine-side placeholder by default; the proxy holds the real upstream key. |
| `ENGINE_BIN`, `PROXY_SCRIPT`, `APP_DIR`, `UVICORN` | Process/path overrides; defaults are `/usr/local/bin/supermemory-server`, `/opt/engine/llm_proxy.py`, `/srv/api`, and `uvicorn`. |
| `SUPERMEMORY_DISABLE_TELEMETRY`, `SUPERMEMORY_NO_UPDATE_CHECK`, `SUPERMEMORY_NO_STARTUP_ANIMATION`, `SUPERMEMORY_NO_OPEN`, `SUPERMEMORY_NO_COLOR` | Engine-image defaults: all `true`. |
| `SUPERMEMORY_EMBEDDING_RAM_LIMIT` | Engine-image default: `0.25gb`. |

The entrypoint discovers the engine's generated local credential and supplies `BRAIN_SUPERMEMORY_BASE_URL` and `BRAIN_SUPERMEMORY_API_KEY` to FastAPI. It unsets `BRAIN_STRICT_LOCAL` because that flag would select the deterministic provider instead of this co-located engine. See [Cloud Run deployment](deploy-cloud-run.md).

## Production fail-closed checks

The [deployment guard](../api/brain/deploy_guard.py) runs before database initialization. A weak token (empty, published default or fewer than 20 characters) is refused except in development/test with a loopback bind and a non-public advertised origin. A non-loopback HTTPS origin is considered public; a token shorter than 32 characters then logs a warning even if it meets the minimum. Host validation and local-only middleware are additional layers, not a substitute for configuring the actual bind address and ingress.

With `BRAIN_ENV=production`, startup also refuses enabled demo seeding, a SQLite URL and a public base URL without the `https://` prefix. Use PostgreSQL, disable demo data and configure an HTTPS origin and a strong random owner token. Settings validation checks supplied vault keys; OCI options must be supplied together and the optional `oci` package must be installed. See the [security baseline](security.md) and [OCI guide](../deploy/oracle-vm/README.md).

## Vault key resolution

For local keys, the [vault](../api/brain/plugins/vault.py) uses `BRAIN_VAULT_KEYS` first, then `BRAIN_VAULT_KEY`. Without OCI KMS it next tries `BRAIN_VAULT_KEY_FILE` unless disabled; it can create the file with mode `0600` and rejects files accessible to group or others. The first local key wraps new entries and retained keys can unwrap older entries.

With both OCI settings, OCI KMS is the active wrapper for new entries; explicit local keys can still unwrap older entries, but the local file fallback is not used. If no key is available, vault operations fail as unavailable. See the [rotation runbook](security-hardening-ops.md) before changing or removing a key.
