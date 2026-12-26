"""OAuth 2.1 provider for the hosted MCP endpoint.

Clients (Cursor, Claude Connectors, ChatGPT) open the authorization URL, the
human pastes a Brain machine token (`brn_live_…` or owner token), and the
provider issues short-lived access tokens. Those tokens are what the Streamable
HTTP transport presents as `Authorization: Bearer …`.

Direct Brain API keys are also accepted as Bearer tokens (no OAuth round-trip)
so agents that can set headers do not need the browser flow.

Storage is Postgres/SQLite via SQLAlchemy so Cloud Run cold starts do not wipe
issued tokens the way an in-memory map would.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import secrets
import time
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from urllib.parse import unquote, urlencode, urlsplit

from mcp.server.auth.handlers.revoke import RevocationHandler
from mcp.server.auth.handlers.token import TokenHandler
from mcp.server.auth.middleware.client_auth import AuthenticationError, ClientAuthenticator
from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    OAuthAuthorizationServerProvider,
    RefreshToken,
    RegistrationError,
    TokenError,
    construct_redirect_uri,
)
from mcp.server.auth.routes import REVOCATION_PATH, TOKEN_PATH
from mcp.server.transport_security import DEFAULT_MAX_REQUEST_BODY_SIZE, RequestBodyLimitMiddleware
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from mcp.shared.inbound import MCP_PROTOCOL_VERSION_HEADER
from pydantic import AnyUrl
from sqlalchemy import DateTime, Integer, String, Text, select
from sqlalchemy.orm import Mapped, Session, mapped_column
from starlette.middleware import Middleware
from starlette.middleware.cors import CORSMiddleware
from starlette.requests import Request
from starlette.routing import Route

from .access import AccessDenied, resolve_workspace, token_preview
from .credentials import KNOWN_SCOPES, api_credential_is_active
from .database import Base, SessionLocal
from .models import WorkspaceGrant, new_id, now_utc

log = logging.getLogger(__name__)

ACCESS_TOKEN_TTL_SECONDS = 60 * 60 * 8  # 8 hours
REFRESH_TOKEN_TTL_SECONDS = 60 * 60 * 24 * 30  # 30 days
AUTH_CODE_TTL_SECONDS = 60 * 10
PENDING_TTL_SECONDS = 60 * 15
SCOPE_DEFAULT = "brain:read"

# Operation scopes an OAuth consent grants by default: reads only, whatever the
# pasted token holds. Writes are added only when the person ticks them.
READ_ONLY_OPS: frozenset[str] = frozenset(
    {
        "brain:read",
        "brain:ask",
        "sources:read",
        "reviews:read",
        "memory:read",
        "graph:read",
        "skills:read",
        "connectors:read",
        "turns:read",
    }
)
CAPTURE_OPS: frozenset[str] = frozenset({"sources:write", "memory:write"})
PROVIDER_TOOL_OPS: frozenset[str] = frozenset({"tools:run"})
DEFAULT_TRUSTED_REDIRECT_HOSTS: frozenset[str] = frozenset(
    {"claude.ai", "claude.com", "chatgpt.com", "cursor:", "vscode:"}
)
_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})

# Client user-agent for the in-flight /mcp request, captured by a thin ASGI
# wrapper so a connection can be labelled (Antigravity, Cursor, …) instead of
# only "some bearer". Empty when the transport did not report one.
mcp_request_ua_var: ContextVar[str] = ContextVar("mcp_request_ua", default="")


def _hash_secret(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _now_ts() -> int:
    return int(time.time())


class McpOAuthClient(Base):
    __tablename__ = "mcp_oauth_clients"

    client_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    client_secret_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    redirect_uris_json: Mapped[str] = mapped_column(Text, default="[]")
    client_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    token_endpoint_auth_method: Mapped[str] = mapped_column(String(40), default="none")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)


class McpOAuthPending(Base):
    """Authorize request waiting for the human to paste a Brain token."""

    __tablename__ = "mcp_oauth_pending"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    client_id: Mapped[str] = mapped_column(String(64), index=True)
    params_json: Mapped[str] = mapped_column(Text)
    credential_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    max_sensitivity: Mapped[str | None] = mapped_column(String(20), nullable=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)


class McpOAuthCode(Base):
    __tablename__ = "mcp_oauth_codes"

    code: Mapped[str] = mapped_column(String(128), primary_key=True)
    client_id: Mapped[str] = mapped_column(String(64), index=True)
    code_challenge: Mapped[str] = mapped_column(String(128))
    redirect_uri: Mapped[str] = mapped_column(String(500))
    redirect_uri_provided_explicitly: Mapped[int] = mapped_column(Integer, default=1)
    scopes_json: Mapped[str] = mapped_column(Text, default="[]")
    resource: Mapped[str | None] = mapped_column(String(500), nullable=True)
    workspace_id: Mapped[str] = mapped_column(String(32), index=True)
    role: Mapped[str] = mapped_column(String(20), default="member")
    principal_preview: Mapped[str] = mapped_column(String(80))
    scopes_ops_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    credential_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    grant_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    max_sensitivity: Mapped[str | None] = mapped_column(String(20), nullable=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)


class McpOAuthTokenRow(Base):
    __tablename__ = "mcp_oauth_tokens"

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    refresh_hash: Mapped[str | None] = mapped_column(String(64), unique=True, nullable=True)
    client_id: Mapped[str] = mapped_column(String(64), index=True)
    scopes_json: Mapped[str] = mapped_column(Text, default="[]")
    resource: Mapped[str | None] = mapped_column(String(500), nullable=True)
    workspace_id: Mapped[str] = mapped_column(String(32), index=True)
    role: Mapped[str] = mapped_column(String(20), default="member")
    principal_preview: Mapped[str] = mapped_column(String(80))
    scopes_ops_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    credential_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    grant_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    max_sensitivity: Mapped[str | None] = mapped_column(String(20), nullable=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    refresh_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)


class McpConnection(Base):
    """One MCP client that has reached this Brain, with last-seen telemetry.

    Covers BOTH auth shapes: OAuth-issued tokens (a registered client name) and
    direct Bearer API keys (an agent like Antigravity sending a header). Without
    this table a header-bearer client is invisible to a "connected apps" view,
    because it never registers an OAuth client. Identity is the triple
    (workspace, principal, client_id); client_id is "" for direct bearer, so a
    stable agent user-agent disambiguates.
    """

    __tablename__ = "mcp_connections"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(String(32), index=True)
    principal_preview: Mapped[str] = mapped_column(String(80))
    role: Mapped[str] = mapped_column(String(20), default="member")
    client_id: Mapped[str] = mapped_column(String(64), default="", index=True)
    client_name: Mapped[str] = mapped_column(String(200), default="")
    source_kind: Mapped[str] = mapped_column(String(20), default="api_key")  # oauth | api_key
    user_agent: Mapped[str] = mapped_column(String(200), default="")
    access_count: Mapped[int] = mapped_column(Integer, default=0)
    first_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)
    last_seen: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=now_utc, index=True
    )


def note_connection(
    principal: BrainPrincipal,
    *,
    client_id: str = "",
    client_name: str = "",
    source_kind: str = "api_key",
) -> None:
    """Record or refresh a client connection. Best-effort — never fails auth.

    Called on every successful MCP token verification so the console can show
    which agents are reaching the Brain, whichever credential shape they use.
    """
    try:
        ua = (mcp_request_ua_var.get() or "")[:200]
        with SessionLocal() as db:
            row = db.scalar(
                select(McpConnection).where(
                    McpConnection.workspace_id == principal.workspace_id,
                    McpConnection.principal_preview == principal.principal_preview,
                    McpConnection.client_id == client_id,
                )
            )
            now = now_utc()
            if row is None:
                db.add(
                    McpConnection(
                        id=new_id("mcpc"),
                        workspace_id=principal.workspace_id,
                        principal_preview=principal.principal_preview,
                        role=principal.role,
                        client_id=client_id,
                        client_name=client_name,
                        source_kind=source_kind,
                        user_agent=ua,
                        access_count=1,
                        first_seen=now,
                        last_seen=now,
                    )
                )
            else:
                row.role = principal.role
                row.client_name = client_name or row.client_name
                row.source_kind = source_kind
                row.user_agent = ua or row.user_agent
                row.access_count += 1
                row.last_seen = now
            db.commit()
    except Exception:  # noqa: BLE001 — telemetry must never break an MCP call
        log.debug("mcp connection note failed", exc_info=True)


@dataclass(frozen=True)
class BrainPrincipal:
    workspace_id: str
    role: str
    principal_preview: str
    scopes_ops: list[str] | None  # hashed credential ops; None = unrestricted legacy
    max_sensitivity: str | None = None
    credential_id: str | None = None
    grant_id: str | None = None


_ROLE_RANK = {"member": 0, "admin": 1, "owner": 2}


def principal_is_live(
    db: Session,
    *,
    workspace_id: str,
    role: str,
    credential_id: str | None,
    grant_id: str | None,
) -> bool:
    """Whether the credential an OAuth code or token was minted from still holds.

    Every consent principal is either a hashed API credential or a legacy
    `workspace_grants` row. A row linked to neither predates grant tracking and
    is refused, so its holder has to consent again with a live token.
    """
    if credential_id:
        return api_credential_is_active(db, credential_id)
    if not grant_id:
        return False
    grant = db.get(WorkspaceGrant, grant_id)
    if grant is None or grant.workspace_id != workspace_id:
        return False
    if grant.expires_at is not None:
        expiry = grant.expires_at
        if expiry.tzinfo is None:
            expiry = expiry.replace(tzinfo=UTC)
        if expiry < datetime.now(UTC):
            return False
    return _ROLE_RANK.get(grant.role, -1) >= _ROLE_RANK.get(role, len(_ROLE_RANK))


def _row_is_live(db: Session, row: McpOAuthCode | McpOAuthTokenRow) -> bool:
    return principal_is_live(
        db,
        workspace_id=row.workspace_id,
        role=row.role,
        credential_id=row.credential_id,
        grant_id=row.grant_id,
    )


def delete_oauth_rows_for_grant(db: Session, grant_id: str) -> int:
    """Drop every OAuth code and token minted from a legacy grant."""
    removed = 0
    for model in (McpOAuthCode, McpOAuthTokenRow):
        for row in db.scalars(select(model).where(model.grant_id == grant_id)).all():
            db.delete(row)
            removed += 1
    return removed


def consent_scopes_ops(
    held: list[str] | None, *, allow_capture: bool = False, allow_tools: bool = False
) -> list[str]:
    """Operation scopes for an OAuth token: read-only unless the person opted in.

    Never more than the pasted token holds; an unrestricted or admin token is
    narrowed to the same explicit list, so `admin` is never handed to a client.
    """
    available = KNOWN_SCOPES if held is None or "admin" in held else frozenset(held)
    wanted = set(READ_ONLY_OPS)
    if allow_capture:
        wanted |= CAPTURE_OPS
    if allow_tools:
        wanted |= PROVIDER_TOOL_OPS
    return sorted(wanted & available - {"admin"})


def redirect_target(redirect_uri: str, trusted_hosts: frozenset[str]) -> tuple[str, bool]:
    """Where an authorization code is sent, as a short label, and whether it is known.

    Loopback is always known (the code stays on the person's machine). Plain
    http to any other host is never known.
    """
    parts = urlsplit(redirect_uri)
    scheme = parts.scheme.lower()
    host = (parts.hostname or "").lower()
    if scheme in ("http", "https"):
        if host in _LOOPBACK_HOSTS:
            return host, True
        return host or redirect_uri, scheme == "https" and host in trusted_hosts
    label = f"{scheme}://{host}" if host else f"{scheme}:"
    return label, f"{scheme}:" in trusted_hosts


def resolve_brain_principal(db: Session, brain_token: str) -> BrainPrincipal:
    access = resolve_workspace(db, brain_token, None)
    # token_preview masks ALL lengths (short values become "abcd…"), so a raw
    # credential never reaches a principal preview, an audit row, or a
    # connection record — the preview must never be the usable secret.
    preview = token_preview(access.principal)
    return BrainPrincipal(
        workspace_id=access.workspace.id,
        role=access.role,
        principal_preview=preview,
        scopes_ops=list(access.scopes) if access.scopes is not None else None,
        max_sensitivity=access.max_sensitivity,
        credential_id=access.credential_id,
        grant_id=access.grant_id,
    )


def access_token_from_principal(
    *,
    token: str,
    client_id: str,
    principal: BrainPrincipal,
    scopes: list[str],
    expires_at: int | None,
    resource: str | None,
) -> AccessToken:
    return AccessToken(
        token=token,
        client_id=client_id,
        scopes=scopes or [SCOPE_DEFAULT],
        expires_at=expires_at,
        resource=resource,
        subject=principal.principal_preview,
        claims={
            "workspace_id": principal.workspace_id,
            "role": principal.role,
            "principal_preview": principal.principal_preview,
            "scopes_ops": principal.scopes_ops,
            "max_sensitivity": principal.max_sensitivity,
            "credential_id": principal.credential_id,
            "grant_id": principal.grant_id,
            "iss": "open-brain",
        },
    )


class BrainTokenVerifier:
    """Accept OAuth-issued tokens OR raw Brain API keys as Bearer credentials."""

    def __init__(self, resource_url: str | None = None) -> None:
        self.resource_url = resource_url

    async def verify_token(self, token: str) -> AccessToken | None:
        if not token or not token.strip():
            return None
        token = token.strip()

        # 1) Opaque OAuth access token
        th = _hash_secret(token)
        with SessionLocal() as db:
            row = db.get(McpOAuthTokenRow, th)
            if row is not None:
                if not _row_is_live(db, row):
                    return None
                if (
                    row.expires_at.replace(tzinfo=UTC)
                    if row.expires_at.tzinfo is None
                    else row.expires_at
                ):
                    exp = row.expires_at
                    if exp.tzinfo is None:
                        exp = exp.replace(tzinfo=UTC)
                    if exp < datetime.now(UTC):
                        return None
                scopes = json.loads(row.scopes_json or "[]")
                scopes_ops = json.loads(row.scopes_ops_json) if row.scopes_ops_json else None
                principal = BrainPrincipal(
                    workspace_id=row.workspace_id,
                    role=row.role,
                    principal_preview=row.principal_preview,
                    scopes_ops=scopes_ops,
                    max_sensitivity=row.max_sensitivity,
                    credential_id=row.credential_id,
                    grant_id=row.grant_id,
                )
                exp_ts = int(
                    (
                        row.expires_at.replace(tzinfo=UTC)
                        if row.expires_at.tzinfo is None
                        else row.expires_at
                    ).timestamp()
                )
                client_name = ""
                client_row = db.get(McpOAuthClient, row.client_id)
                if client_row is not None:
                    client_name = client_row.client_name or ""
                note_connection(
                    principal,
                    client_id=row.client_id,
                    client_name=client_name,
                    source_kind="oauth",
                )
                return access_token_from_principal(
                    token=token,
                    client_id=row.client_id,
                    principal=principal,
                    scopes=scopes,
                    expires_at=exp_ts,
                    resource=row.resource or self.resource_url,
                )

        # 2) Raw Brain machine credential (owner token or brn_live_…)
        try:
            with SessionLocal() as db:
                principal = resolve_brain_principal(db, token)
        except AccessDenied:
            return None
        except Exception:
            log.exception("Brain token verification failed")
            return None

        note_connection(principal, client_id="", client_name="", source_kind="api_key")
        return access_token_from_principal(
            token=token,
            client_id="brain-api-key",
            principal=principal,
            scopes=[SCOPE_DEFAULT],
            expires_at=None,
            resource=self.resource_url,
        )


class BrainOAuthProvider(
    OAuthAuthorizationServerProvider[AuthorizationCode, RefreshToken, AccessToken]
):
    def __init__(
        self,
        *,
        public_base_url: str,
        resource_url: str,
        trusted_redirect_hosts: frozenset[str] = DEFAULT_TRUSTED_REDIRECT_HOSTS,
        trusted_redirects_only: bool = False,
    ) -> None:
        self.public_base_url = public_base_url.rstrip("/")
        self.resource_url = resource_url.rstrip("/")
        self.consent_path = "/mcp/consent"
        self.trusted_redirect_hosts = frozenset(h.lower() for h in trusted_redirect_hosts)
        self.trusted_redirects_only = trusted_redirects_only

    def redirect_target(self, redirect_uri: str) -> tuple[str, bool]:
        return redirect_target(redirect_uri, self.trusted_redirect_hosts)

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        client, _ = self._get_client(client_id)
        return client

    def _get_client(self, client_id: str) -> tuple[OAuthClientInformationFull | None, str | None]:
        with SessionLocal() as db:
            row = db.get(McpOAuthClient, client_id)
            if row is None:
                return None, None
            redirect_uris = [AnyUrl(u) for u in json.loads(row.redirect_uris_json or "[]")]
            client = OAuthClientInformationFull(
                client_id=row.client_id,
                client_secret=None,  # never re-emit secret
                redirect_uris=redirect_uris,
                token_endpoint_auth_method=row.token_endpoint_auth_method or "none",  # type: ignore[arg-type]
                client_name=row.client_name,
                # Hosted MCP is read-only: every dynamic client is allowed brain:read.
                scope=SCOPE_DEFAULT,
                grant_types=["authorization_code", "refresh_token"],
                response_types=["code"],
            )
            return client, row.client_secret_hash

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        if not client_info.client_id:
            raise RegistrationError(
                error="invalid_client_metadata", error_description="client_id required"
            )
        redirect_uris = [str(u) for u in (client_info.redirect_uris or [])]
        if not redirect_uris:
            raise RegistrationError(
                error="invalid_redirect_uri", error_description="redirect_uris required"
            )
        if self.trusted_redirects_only:
            unknown = [u for u in redirect_uris if not self.redirect_target(u)[1]]
            if unknown:
                raise RegistrationError(
                    error="invalid_redirect_uri",
                    error_description="redirect_uris must point at a known MCP client host",
                )
        secret_hash = _hash_secret(client_info.client_secret) if client_info.client_secret else None
        with SessionLocal() as db:
            existing = db.get(McpOAuthClient, client_info.client_id)
            if existing is not None:
                existing.redirect_uris_json = json.dumps(redirect_uris)
                existing.client_name = client_info.client_name
                if secret_hash:
                    existing.client_secret_hash = secret_hash
                if client_info.token_endpoint_auth_method:
                    existing.token_endpoint_auth_method = client_info.token_endpoint_auth_method
            else:
                db.add(
                    McpOAuthClient(
                        client_id=client_info.client_id,
                        client_secret_hash=secret_hash,
                        redirect_uris_json=json.dumps(redirect_uris),
                        client_name=client_info.client_name,
                        token_endpoint_auth_method=client_info.token_endpoint_auth_method or "none",
                    )
                )
            db.commit()

    async def authorize(
        self, client: OAuthClientInformationFull, params: AuthorizationParams
    ) -> str:
        pending_id = secrets.token_urlsafe(24)
        payload = {
            "client_id": client.client_id,
            "state": params.state,
            "scopes": params.scopes or [SCOPE_DEFAULT],
            "code_challenge": params.code_challenge,
            "redirect_uri": str(params.redirect_uri),
            "redirect_uri_provided_explicitly": params.redirect_uri_provided_explicitly,
            "resource": params.resource or self.resource_url,
        }
        expires = datetime.now(UTC) + timedelta(seconds=PENDING_TTL_SECONDS)
        with SessionLocal() as db:
            db.add(
                McpOAuthPending(
                    id=pending_id,
                    client_id=client.client_id,
                    params_json=json.dumps(payload),
                    expires_at=expires,
                )
            )
            db.commit()
        return f"{self.public_base_url}{self.consent_path}?{urlencode({'rid': pending_id})}"

    async def load_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: str
    ) -> AuthorizationCode | None:
        with SessionLocal() as db:
            row = db.get(McpOAuthCode, authorization_code)
            if row is None or row.client_id != client.client_id:
                return None
            exp = row.expires_at if row.expires_at.tzinfo else row.expires_at.replace(tzinfo=UTC)
            if exp < datetime.now(UTC):
                db.delete(row)
                db.commit()
                return None
            return AuthorizationCode(
                code=row.code,
                scopes=json.loads(row.scopes_json or "[]"),
                expires_at=exp.timestamp(),
                client_id=row.client_id,
                code_challenge=row.code_challenge,
                redirect_uri=AnyUrl(row.redirect_uri),
                redirect_uri_provided_explicitly=bool(row.redirect_uri_provided_explicitly),
                resource=row.resource,
                subject=row.principal_preview,
            )

    async def exchange_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: AuthorizationCode
    ) -> OAuthToken:
        with SessionLocal() as db:
            row = db.get(McpOAuthCode, authorization_code.code)
            if row is None or row.client_id != client.client_id:
                raise TokenError(
                    error="invalid_grant", error_description="Unknown authorization code"
                )
            if not _row_is_live(db, row):
                raise TokenError(
                    error="invalid_grant", error_description="Credential is no longer active"
                )
            principal = BrainPrincipal(
                workspace_id=row.workspace_id,
                role=row.role,
                principal_preview=row.principal_preview,
                scopes_ops=json.loads(row.scopes_ops_json) if row.scopes_ops_json else None,
                max_sensitivity=row.max_sensitivity,
                credential_id=row.credential_id,
                grant_id=row.grant_id,
            )
            scopes = json.loads(row.scopes_json or "[]")
            resource = row.resource
            db.delete(row)
            access, refresh, exp = self._mint_tokens(
                db, client.client_id, principal, scopes, resource
            )
            db.commit()
        return OAuthToken(
            access_token=access,
            token_type="Bearer",
            expires_in=ACCESS_TOKEN_TTL_SECONDS,
            scope=" ".join(scopes) if scopes else SCOPE_DEFAULT,
            refresh_token=refresh,
        )

    async def load_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: str
    ) -> RefreshToken | None:
        rh = _hash_secret(refresh_token)
        with SessionLocal() as db:
            row = db.scalar(select(McpOAuthTokenRow).where(McpOAuthTokenRow.refresh_hash == rh))
            if row is None or row.client_id != client.client_id:
                return None
            if not _row_is_live(db, row):
                return None
            if row.refresh_expires_at is not None:
                exp = (
                    row.refresh_expires_at
                    if row.refresh_expires_at.tzinfo
                    else row.refresh_expires_at.replace(tzinfo=UTC)
                )
                if exp < datetime.now(UTC):
                    return None
                exp_ts = int(exp.timestamp())
            else:
                exp_ts = None
            return RefreshToken(
                token=refresh_token,
                client_id=row.client_id,
                scopes=json.loads(row.scopes_json or "[]"),
                expires_at=exp_ts,
                resource=row.resource,
                subject=row.principal_preview,
            )

    async def exchange_refresh_token(
        self,
        client: OAuthClientInformationFull,
        refresh_token: RefreshToken,
        scopes: list[str],
    ) -> OAuthToken:
        rh = _hash_secret(refresh_token.token)
        with SessionLocal() as db:
            row = db.scalar(select(McpOAuthTokenRow).where(McpOAuthTokenRow.refresh_hash == rh))
            if row is None or row.client_id != client.client_id:
                raise TokenError(error="invalid_grant", error_description="Unknown refresh token")
            if not _row_is_live(db, row):
                raise TokenError(
                    error="invalid_grant", error_description="Credential is no longer active"
                )
            principal = BrainPrincipal(
                workspace_id=row.workspace_id,
                role=row.role,
                principal_preview=row.principal_preview,
                scopes_ops=json.loads(row.scopes_ops_json) if row.scopes_ops_json else None,
                max_sensitivity=row.max_sensitivity,
                credential_id=row.credential_id,
                grant_id=row.grant_id,
            )
            use_scopes = scopes or json.loads(row.scopes_json or "[]")
            resource = row.resource
            db.delete(row)
            access, refresh, _ = self._mint_tokens(
                db, client.client_id, principal, use_scopes, resource
            )
            db.commit()
        return OAuthToken(
            access_token=access,
            token_type="Bearer",
            expires_in=ACCESS_TOKEN_TTL_SECONDS,
            scope=" ".join(use_scopes) if use_scopes else SCOPE_DEFAULT,
            refresh_token=refresh,
        )

    async def load_access_token(self, token: str) -> AccessToken | None:
        verifier = BrainTokenVerifier(resource_url=self.resource_url)
        return await verifier.verify_token(token)

    async def revoke_token(
        self,
        token: AccessToken | RefreshToken,
    ) -> None:
        with SessionLocal() as db:
            if isinstance(token, RefreshToken):
                row = db.scalar(
                    select(McpOAuthTokenRow).where(
                        McpOAuthTokenRow.refresh_hash == _hash_secret(token.token)
                    )
                )
            else:
                row = db.get(McpOAuthTokenRow, _hash_secret(token.token))
            if row is not None:
                db.delete(row)
                db.commit()

    def _mint_tokens(
        self,
        db: Session,
        client_id: str,
        principal: BrainPrincipal,
        scopes: list[str],
        resource: str | None,
    ) -> tuple[str, str, datetime]:
        access = secrets.token_urlsafe(32)
        refresh = secrets.token_urlsafe(32)
        expires = datetime.now(UTC) + timedelta(seconds=ACCESS_TOKEN_TTL_SECONDS)
        refresh_exp = datetime.now(UTC) + timedelta(seconds=REFRESH_TOKEN_TTL_SECONDS)
        db.add(
            McpOAuthTokenRow(
                token_hash=_hash_secret(access),
                refresh_hash=_hash_secret(refresh),
                client_id=client_id,
                scopes_json=json.dumps(scopes or [SCOPE_DEFAULT]),
                resource=resource or self.resource_url,
                workspace_id=principal.workspace_id,
                role=principal.role,
                principal_preview=principal.principal_preview,
                scopes_ops_json=json.dumps(principal.scopes_ops)
                if principal.scopes_ops is not None
                else None,
                credential_id=principal.credential_id,
                grant_id=principal.grant_id,
                max_sensitivity=principal.max_sensitivity,
                expires_at=expires,
                refresh_expires_at=refresh_exp,
            )
        )
        return access, refresh, expires

    def complete_consent(
        self,
        rid: str,
        brain_token: str,
        *,
        confirm_redirect: bool = False,
        allow_capture: bool = False,
        allow_tools: bool = False,
    ) -> str:
        """Validate Brain token for a pending authorize and return client redirect URL.

        The code is bound to read-only operation scopes unless the person ticked
        capture or provider tools, and an unknown redirect host needs an
        explicit confirmation because anyone can register a client.
        """
        with SessionLocal() as db:
            pending = db.get(McpOAuthPending, rid)
            if pending is None:
                raise AccessDenied("Unknown or expired authorization request")
            exp = (
                pending.expires_at
                if pending.expires_at.tzinfo
                else pending.expires_at.replace(tzinfo=UTC)
            )
            if exp < datetime.now(UTC):
                db.delete(pending)
                db.commit()
                raise AccessDenied("Authorization request expired")
            params = json.loads(pending.params_json)
            redirect_label, redirect_known = self.redirect_target(params["redirect_uri"])
            if not redirect_known:
                if self.trusted_redirects_only:
                    raise AccessDenied(f"{redirect_label} is not a known MCP client host")
                if not confirm_redirect:
                    raise AccessDenied(
                        f"Confirm that you started this connection and recognise "
                        f"{redirect_label} before allowing access."
                    )
            principal = resolve_brain_principal(db, brain_token)
            scopes_ops = consent_scopes_ops(
                principal.scopes_ops, allow_capture=allow_capture, allow_tools=allow_tools
            )
            if not scopes_ops:
                raise AccessDenied("This token has no access an MCP client could be given")
            pending.credential_id = principal.credential_id
            pending.max_sensitivity = principal.max_sensitivity
            code = secrets.token_urlsafe(32)
            db.add(
                McpOAuthCode(
                    code=code,
                    client_id=params["client_id"],
                    code_challenge=params["code_challenge"],
                    redirect_uri=params["redirect_uri"],
                    redirect_uri_provided_explicitly=1
                    if params.get("redirect_uri_provided_explicitly")
                    else 0,
                    scopes_json=json.dumps(params.get("scopes") or [SCOPE_DEFAULT]),
                    resource=params.get("resource") or self.resource_url,
                    workspace_id=principal.workspace_id,
                    role=principal.role,
                    principal_preview=principal.principal_preview,
                    scopes_ops_json=json.dumps(scopes_ops),
                    credential_id=principal.credential_id,
                    grant_id=principal.grant_id,
                    max_sensitivity=principal.max_sensitivity,
                    expires_at=datetime.now(UTC) + timedelta(seconds=AUTH_CODE_TTL_SECONDS),
                )
            )
            db.delete(pending)
            db.commit()
            return construct_redirect_uri(
                params["redirect_uri"],
                code=code,
                state=params.get("state"),
            )

    def pending_summary(self, rid: str) -> dict | None:
        with SessionLocal() as db:
            pending = db.get(McpOAuthPending, rid)
            if pending is None:
                return None
            exp = (
                pending.expires_at
                if pending.expires_at.tzinfo
                else pending.expires_at.replace(tzinfo=UTC)
            )
            if exp < datetime.now(UTC):
                return None
            params = json.loads(pending.params_json)
            client = db.get(McpOAuthClient, params.get("client_id") or "")
            redirect_uri = str(params.get("redirect_uri") or "")
            redirect_label, redirect_known = self.redirect_target(redirect_uri)
            return {
                "rid": rid,
                "client_id": params.get("client_id"),
                "client_name": client.client_name if client is not None else None,
                "redirect_uri": redirect_uri,
                "redirect_host": redirect_label,
                "redirect_known": redirect_known,
                "scopes": params.get("scopes") or [SCOPE_DEFAULT],
            }


def _decode_basic_credentials(value: str) -> tuple[str, str]:
    try:
        client_id, secret = base64.b64decode(value, validate=True).decode("utf-8").split(":", 1)
    except ValueError as exc:
        raise AuthenticationError("Invalid Basic authentication header") from exc
    return unquote(client_id), unquote(secret)


class _HashedClientAuthenticator(ClientAuthenticator):
    def __init__(self, provider: BrainOAuthProvider) -> None:
        super().__init__(provider)
        self.provider = provider

    async def authenticate_request(self, request: Request) -> OAuthClientInformationFull:
        form = await request.form()
        scheme, _, credentials = request.headers.get("Authorization", "").partition(" ")
        basic = None
        client_id = form.get("client_id")
        if not client_id and scheme.lower() == "basic":
            basic = _decode_basic_credentials(credentials)
            client_id = basic[0]
        if not isinstance(client_id, str) or not client_id:
            raise AuthenticationError("Missing or invalid client_id")

        client, secret_hash = self.provider._get_client(client_id)
        if client is None:
            raise AuthenticationError("Invalid client_id")

        match client.token_endpoint_auth_method:
            case "none":
                return client
            case "client_secret_basic":
                if scheme.lower() != "basic":
                    raise AuthenticationError("Missing Basic authentication")
                basic_id, secret = basic or _decode_basic_credentials(credentials)
                if basic_id != client_id:
                    raise AuthenticationError("Client ID mismatch in Basic auth")
            case "client_secret_post":
                secret = form.get("client_secret")
            case _:
                raise AuthenticationError("Unsupported client authentication method")

        if not isinstance(secret, str) or not secret or not secret_hash:
            raise AuthenticationError("Client secret is required")
        if not hmac.compare_digest(secret_hash, _hash_secret(secret)):
            raise AuthenticationError("Invalid client_secret")
        return client


def hashed_client_auth_routes(provider: BrainOAuthProvider) -> dict[str, Route]:
    authenticator = _HashedClientAuthenticator(provider)
    handlers = {
        TOKEN_PATH: TokenHandler(provider, authenticator).handle,
        REVOCATION_PATH: RevocationHandler(provider, authenticator).handle,
    }
    return {
        path: Route(
            path,
            endpoint=handler,
            methods=["POST", "OPTIONS"],
            middleware=[
                Middleware(
                    CORSMiddleware,
                    allow_origins=["*"],
                    allow_methods=["POST", "OPTIONS"],
                    allow_headers=[MCP_PROTOCOL_VERSION_HEADER],
                ),
                Middleware(RequestBodyLimitMiddleware, max_body_size=DEFAULT_MAX_REQUEST_BODY_SIZE),
            ],
        )
        for path, handler in handlers.items()
    }
