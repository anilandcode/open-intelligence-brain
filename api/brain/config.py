from functools import lru_cache
from typing import Literal

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    database_url: str = "sqlite:///./data/brain.db"
    db_pool_size: int = 10
    db_max_overflow: int = 20
    owner_token: str = "local-dev-token"
    # Comma-separated `usr_…` ids of people who operate the whole deployment.
    # Server-wide actions (vault key rotation, the broker's shared app
    # credentials) need these or the bootstrap owner token, never a role in
    # one workspace.
    operator_user_ids: str = ""
    seed_demo: bool = True
    cors_origins: str = (
        "http://localhost:5173,http://localhost:5186,http://127.0.0.1:5173,http://127.0.0.1:5186"
    )
    cors_origin_regex: str = r"^https?://(localhost|127\.0\.0\.1)(:\d+)?$"

    # Optional chat model / native LLM extraction engine (Bit 2). Provider-agnostic
    # OpenAI-compatible endpoint (/v1/chat/completions) supporting OpenAI,
    # Anthropic (via proxy), Gemini, Groq, Ollama, vLLM, and llama.cpp.
    # Hosted calls stay off until `BRAIN_LLM_API_KEY` is set, or
    # `BRAIN_LLM_EXTRACTION_ENABLED=true` against a loopback endpoint such as
    # the VM's LLM proxy (`http://127.0.0.1:6799/v1`).
    llm_extraction_enabled: bool = False
    llm_base_url: str = "https://api.openai.com/v1"
    llm_api_key: str = ""
    llm_model: str = "gpt-4o-mini"
    llm_temperature: float = 0.0
    llm_timeout: float = 30.0
    # Model extraction reads the source in windows of this many characters,
    # at most `llm_max_windows` per version, and proposes at most
    # `llm_max_claims_per_version` claims.
    llm_window_chars: int = 4000
    llm_max_windows: int = 8
    llm_max_claims_per_version: int = 25
    # With a model configured, `/api/v1/chat` and `ask_brain` answer in the
    # model's words, every sentence cited and checked against its items.
    # False keeps answers as quotes of the approved statements.
    llm_write_answers: bool = True

    # Memory engine. Hosted by default because the engine is what turns capture
    # into a proposal worth reviewing; unset falls back to local extraction
    # rather than failing, so a fresh clone still runs.
    supermemory_base_url: str = "https://api.supermemory.ai"
    supermemory_api_key: str = ""
    supermemory_timeout: float = 10.0

    # Strict local mode refuses a hosted engine before any network call, and is
    # checked in `get_engine` rather than inside the client so a caller that
    # forgets cannot dial out anyway.
    strict_local: bool = False

    # Paths to local coding agents used as model providers; empty looks the
    # program up on PATH. Set by the operator only, never by an API caller.
    agent_antigravity_path: str = ""
    agent_codex_path: str = ""
    agent_claude_path: str = ""

    # Jev shadow decision provider. Configuration lives here — never in a
    # request parameter — so no API caller can point the server at an
    # arbitrary URL (SSRF). Empty means the deterministic provider only.
    jev_url: str = ""

    # Human identity. Optional by construction: with the provider name empty no
    # identity provider is configured, the machine-token path is unchanged, and
    # no route requires a person to sign in (invariant 10).
    #
    # `identity_provider` names the verifier at the boundary (`identity.py`).
    # "local" reads `identity_dev_claims`, a JSON object mapping a dev credential
    # to its claims — for local development only, never for a deployment.
    # "firebase" verifies a Firebase ID token against `identity_firebase_project_id`.
    # Nothing anywhere may trust a request body, a query parameter, or model
    # output to say who a caller is.
    identity_provider: str = ""
    identity_dev_claims: str = ""
    identity_firebase_project_id: str = ""
    # Google Identity Services OAuth client id — the audience a Google ID token
    # from the browser sign-in button is verified against (identity.py "google").
    identity_google_client_id: str = ""

    # mcp-auth-bridge control plane (the OAuth/tool broker). Empty keeps the
    # connections surfaces offline (they answer 503 instead of reaching out).
    mab_bridge_url: str = ""
    mab_service_token: str = ""

    # Public origin of this deployment (no trailing slash). Used as the OAuth
    # issuer and to advertise the hosted MCP URL `{public_base_url}/mcp`.
    # Local default matches uvicorn; set BRAIN_PUBLIC_BASE_URL on Cloud Run to
    # the service URL so Cursor/Claude can complete OAuth redirects.
    public_base_url: str = "http://127.0.0.1:8000"

    # Address the API port is reachable on: uvicorn's --host, or the host IP a
    # container publishes it on. Anything but loopback means other machines can
    # reach the API, so the boot guard refuses the published default owner token.
    bind_host: str = "127.0.0.1"

    # Extra Host header values the API answers to, comma-separated (`*.example.com`
    # wildcards allowed). Loopback names and the host of `public_base_url` are
    # always allowed; any other Host gets a 400, which stops DNS rebinding.
    allowed_hosts: str = ""

    # Gmail push is disabled unless the operator configures a Pub/Sub topic and
    # the authenticated push subscription's audience and service account.
    google_pubsub_topic: str = ""
    google_pubsub_audience: str = ""
    google_pubsub_service_account: str = ""

    # When false, Streamable HTTP MCP + OAuth routes are not mounted. Stdio MCP
    # and the legacy /api/v1/mcp adapter stay available either way.
    mcp_hosted: bool = True
    # Redirect targets the hosted MCP consent page treats as known MCP clients:
    # exact hostnames for https, or `scheme:` for an app link such as `cursor:`.
    # Loopback redirects are always known. Anyone may register a client, so any
    # other host is shown with a warning and needs an explicit confirmation;
    # `mcp_oauth_trusted_redirects_only` refuses those clients instead.
    mcp_oauth_trusted_redirect_hosts: str = "claude.ai,claude.com,chatgpt.com,cursor:,vscode:"
    mcp_oauth_trusted_redirects_only: bool = False

    # Hybrid retrieval uses a configured endpoint or an explicitly enabled local model.
    embedding_provider: Literal["auto", "openai", "local", "none"] = "auto"
    embedding_backfill_on_startup: bool = False
    embedding_base_url: str = ""  # e.g. https://api.openai.com — any /v1/embeddings
    embedding_api_key: str = ""
    embedding_model: str = "text-embedding-3-small"
    local_embedding_model: str = "sentence-transformers/all-MiniLM-L6-v2"
    local_embedding_cache_dir: str = ""
    local_embedding_min_similarity: float = Field(default=0.30, ge=0, le=1)
    local_answer_min_similarity: float = Field(default=0.45, ge=0, le=1)

    # Token vault for plugin connections: 32 random bytes, URL-safe base64.
    # If unset, vault_key_file supplies a local key unless explicitly disabled.
    vault_key: str = Field(default="", repr=False)
    vault_keys: str = Field(default="", repr=False)
    vault_key_file: str = "~/.brain-vault-key"
    vault_oci_key_ocid: str = ""
    vault_oci_crypto_endpoint: str = ""
    # JSON map of plugin id -> {"client_id", "client_secret"} used only for
    # server-side OAuth refresh. Supplied by the operator, never by a request.
    plugin_oauth_clients: str = ""

    # Deployment environment: "development", "test", or "production"
    env: str = "development"
    # Requests per minute for one caller. One address may use four times this,
    # shared by every caller behind it.
    rate_limit_enabled: bool = True
    rate_limit_auth_per_minute: int = Field(default=30, ge=1)
    rate_limit_write_per_minute: int = Field(default=150, ge=1)
    rate_limit_read_per_minute: int = Field(default=600, ge=1)
    tool_reads_per_minute: int = Field(default=60, ge=1)
    tool_stages_per_hour: int = Field(default=30, ge=1)
    db_rls: bool = False
    dreaming_enabled: bool = True
    dreaming_debounce_seconds: int = Field(default=60, ge=0)

    # First-owner bootstrap allowlist: comma-separated emails allowed to claim
    # the default workspace while it has no members. On a public deployment an
    # empty list refuses every claim.
    bootstrap_allowed_emails: str = ""

    # Delete legacy `workspace_grants` owner rows whose principal is not the
    # configured owner token, once, at boot.
    retire_legacy_owner_grants: bool = False

    # Intake: at most this many locally extracted proposals per source version,
    # best-scoring spans first. Every span is still stored as evidence; the cap
    # only keeps the review queue reviewable. 0 disables the cap.
    max_proposals_per_version: int = 12

    # With embeddings configured, an approved item this close to the question
    # (cosine, 0..1) counts as answering it even when the wording differs.
    answer_min_similarity: float = 0.55

    # Keeping knowledge current. A time-sensitive claim (price, owner, plan)
    # gets a review-by date this many days after approval. The gardening
    # report calls an item unused when nothing cited it for `unused_after_days`.
    default_review_days: int = 90
    unused_after_days: int = 120
    # The weekly gardening digest is not re-sent within this many days.
    gardening_min_days: int = 6
    # A folder sync fetches at most this many changed documents per run, so
    # one large folder cannot hold the request (the next run picks up the rest).
    watch_max_documents: int = 50
    # Agent scratchpad: notes expire after this many days unless the agent
    # asks for longer (never past the maximum), and each author keeps at most
    # this many live notes.
    scratchpad_default_days: int = 7
    scratchpad_max_days: int = 30
    scratchpad_max_notes: int = 200

    fs_enabled: bool = False
    fs_max_command_chars: int = Field(default=2_000, gt=0)
    fs_max_pipeline_stages: int = Field(default=8, gt=0)
    fs_max_output_chars: int = Field(default=30_000, gt=0)
    fs_max_stage_bytes: int = Field(default=2_000_000, gt=0)
    fs_max_scan_bytes: int = Field(default=50_000_000, gt=0)
    fs_timeout_seconds: float = Field(default=5.0, gt=0, allow_inf_nan=False)
    fs_max_ls_entries: int = Field(default=500, gt=0)
    fs_max_concurrent_per_credential: int = Field(default=2, gt=0)

    code_mode_enabled: bool = False
    code_mode_max_code_bytes: int = Field(default=16_384, gt=0)
    code_mode_timeout_seconds: float = Field(default=15.0, gt=0, allow_inf_nan=False)
    code_mode_memory_mb: int = Field(default=64, gt=0)
    code_mode_max_reads: int = Field(default=20, gt=0)
    code_mode_max_staged_writes: int = Field(default=5, gt=0)
    code_mode_max_output_bytes: int = Field(default=24_576, gt=0)
    code_mode_max_concurrent_per_credential: int = Field(default=2, gt=0)

    model_config = SettingsConfigDict(env_file=".env", env_prefix="BRAIN_", extra="ignore")

    @model_validator(mode="after")
    def validate_vault_configuration(self):
        import base64
        import binascii
        import importlib.util
        import re

        def validate_key(raw: str, *, urlsafe: bool = False) -> None:
            if urlsafe and not re.fullmatch(r"[A-Za-z0-9_-]+={0,2}", raw):
                raise ValueError("vault key must be URL-safe base64")
            try:
                decoded = base64.urlsafe_b64decode(raw.strip() + "=" * (-len(raw.strip()) % 4))
            except (binascii.Error, ValueError) as exc:
                raise ValueError("vault key is not valid base64") from exc
            if len(decoded) != 32:
                raise ValueError("vault key must decode to 32 bytes")

        if self.vault_key:
            validate_key(self.vault_key)
        if self.vault_keys:
            seen: set[str] = set()
            entries = self.vault_keys.split(",")
            for raw_entry in entries:
                entry = raw_entry.strip()
                if entry.count(":") != 1:
                    raise ValueError("BRAIN_VAULT_KEYS entries must be kid:base64url32")
                kid, encoded = (part.strip() for part in entry.split(":", 1))
                if not re.fullmatch(r"[a-z0-9-]{1,16}", kid):
                    raise ValueError("BRAIN_VAULT_KEYS kid must match [a-z0-9-]{1,16}")
                if kid in seen:
                    raise ValueError(f"duplicate BRAIN_VAULT_KEYS kid: {kid}")
                seen.add(kid)
                validate_key(encoded, urlsafe=True)
        if bool(self.vault_oci_key_ocid) != bool(self.vault_oci_crypto_endpoint):
            raise ValueError(
                "BRAIN_VAULT_OCI_KEY_OCID and BRAIN_VAULT_OCI_CRYPTO_ENDPOINT "
                "must be configured together"
            )
        if self.vault_oci_key_ocid and importlib.util.find_spec("oci") is None:
            raise ValueError("OCI vault configured but the optional oci package is not installed")
        return self

    @property
    def is_public_deployment(self) -> bool:
        """True when the advertised origin is HTTPS on a non-loopback host."""
        from urllib.parse import urlparse

        parsed = urlparse(self.public_base_url)
        host = (parsed.hostname or "").lower()
        return parsed.scheme == "https" and host not in {"", "localhost", "127.0.0.1", "::1"}

    @property
    def binds_non_loopback(self) -> bool:
        """True when the API port is reachable from other machines."""
        import ipaddress

        host = self.bind_host.strip().strip("[]").lower()
        if host in {"", "localhost"}:
            return False
        try:
            return not ipaddress.ip_address(host).is_loopback
        except ValueError:
            return True

    @property
    def bootstrap_emails(self) -> set[str]:
        return {
            email.strip().lower()
            for email in self.bootstrap_allowed_emails.split(",")
            if email.strip()
        }

    @property
    def mcp_trusted_redirect_hosts(self) -> frozenset[str]:
        return frozenset(
            entry.strip().lower()
            for entry in self.mcp_oauth_trusted_redirect_hosts.split(",")
            if entry.strip()
        )

    @property
    def allowed_origins(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    def validate_for_production(self) -> list[str]:
        """Returns blocking security violations if running in production."""
        issues: list[str] = []
        if self.env.lower() != "production":
            return issues
        if self.owner_token == "local-dev-token" or len(self.owner_token) < 20:
            issues.append(
                "BRAIN_OWNER_TOKEN must not be default 'local-dev-token' and must be at least 20 characters in production"
            )
        if self.seed_demo:
            issues.append("BRAIN_SEED_DEMO must be false in production")
        if self.database_url.startswith("sqlite"):
            issues.append(
                "BRAIN_DATABASE_URL must be a PostgreSQL connection in production (not SQLite)"
            )
        if not self.public_base_url.startswith("https://"):
            issues.append("BRAIN_PUBLIC_BASE_URL must use https:// in production")
        if self.vault_key:
            from .plugins.vault import VaultUnavailable, parse_key

            try:
                parse_key(self.vault_key)
            except VaultUnavailable as exc:
                issues.append(str(exc))
        return issues


@lru_cache
def get_settings() -> Settings:
    return Settings()
