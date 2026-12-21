"""Connect a provider account with OAuth 2: authorization code with PKCE.

`start` runs for a signed-in caller and remembers who asked in a single-use,
ten-minute `oauth_states` row. The provider redirects the browser to the callback
with no Brain credentials, so the callback trusts only that row: the connection
it creates belongs to the workspace and user that started the flow. Scopes are
the read-only scopes of the services switched on when the flow started.
"""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..access import WorkspaceAccess
from ..config import get_settings
from ..models import new_id
from ..services import audit
from . import vault
from .manifest import PluginManifest
from .models import OAuthState, PluginConnection
from .registry import enabled_services, get_manifest, plugin_row
from .runtime import REFRESH_TIMEOUT, connection_owner, oauth_client

STATE_TTL = timedelta(minutes=10)


class OAuthError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def redirect_uri(plugin_id: str) -> str:
    base = get_settings().public_base_url.rstrip("/")
    return f"{base}/api/v1/plugins/{plugin_id}/oauth/callback"


def requested_scopes(db: Session, workspace_id: str, manifest: PluginManifest) -> list[str]:
    on = enabled_services(plugin_row(db, workspace_id, manifest.id))
    return sorted({scope for s in manifest.services if s.id in on for scope in s.scopes})


def start(db: Session, access: WorkspaceAccess, manifest: PluginManifest, alias: str) -> str:
    """Remember who asked and return the provider's consent URL."""
    if manifest.auth.type != "oauth2":
        raise OAuthError("not_an_oauth_plugin")
    client = oauth_client(manifest.id)
    if client is None:
        raise OAuthError("oauth_client_not_configured")
    if not vault.is_configured():
        raise OAuthError("vault_not_configured")
    scopes = requested_scopes(db, access.workspace_id, manifest)
    if not scopes:
        raise OAuthError("plugin_not_enabled")
    state = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
    now = datetime.now(UTC)
    db.add(
        OAuthState(
            state_hash=_digest(state),
            workspace_id=access.workspace_id,
            user_id=connection_owner(access),
            plugin_id=manifest.id,
            alias=alias,
            code_verifier=verifier,
            scopes=json.dumps(scopes),
            created_at=now,
            expires_at=now + STATE_TTL,
        )
    )
    db.commit()
    params = {
        **manifest.auth.authorize_params,
        "response_type": "code",
        "client_id": client["client_id"],
        "redirect_uri": redirect_uri(manifest.id),
        "scope": " ".join(scopes),
        "state": state,
        "code_challenge": challenge.decode().rstrip("="),
        "code_challenge_method": "S256",
    }
    return f"{manifest.auth.authorize_url}?{urlencode(params)}"


def _post_token(url: str, data: dict[str, str]) -> dict:
    """Single token-endpoint chokepoint (mocked in tests). Never logs the response."""
    try:
        response = httpx.post(url, data=data, timeout=REFRESH_TIMEOUT)
    except httpx.HTTPError as exc:
        raise OAuthError("token_exchange_failed") from exc
    if response.status_code >= 400:
        raise OAuthError("token_exchange_rejected")
    try:
        body = response.json()
    except ValueError as exc:
        raise OAuthError("token_exchange_rejected") from exc
    if not isinstance(body, dict) or not body.get("access_token"):
        raise OAuthError("token_exchange_rejected")
    return body


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def complete(db: Session, plugin_id: str, state: str, code: str) -> PluginConnection:
    """Exchange the code and save the connection for whoever started the flow."""
    row = db.get(OAuthState, _digest(state)) if state else None
    if row is None or row.plugin_id != plugin_id:
        raise OAuthError("invalid_state")
    # Single use, consumed before any network call.
    pending = {
        "workspace_id": row.workspace_id,
        "user_id": row.user_id,
        "alias": row.alias,
        "verifier": row.code_verifier,
        "scopes": json.loads(row.scopes or "[]"),
        "expires_at": _aware(row.expires_at),
    }
    db.delete(row)
    db.commit()
    if pending["expires_at"] <= datetime.now(UTC):
        raise OAuthError("state_expired")
    manifest = get_manifest(plugin_id)
    client = oauth_client(plugin_id)
    if manifest is None or client is None:
        raise OAuthError("oauth_client_not_configured")
    if not enabled_services(plugin_row(db, pending["workspace_id"], plugin_id)):
        raise OAuthError("plugin_not_enabled")
    if not code:
        raise OAuthError("missing_code")
    body = _post_token(
        manifest.auth.token_url,
        {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri(plugin_id),
            "code_verifier": pending["verifier"],
            **client,
        },
    )
    granted = str(body.get("scope") or "").split() or pending["scopes"]
    expires_in = body.get("expires_in")
    now = datetime.now(UTC)
    connection = db.scalar(
        select(PluginConnection).where(
            PluginConnection.workspace_id == pending["workspace_id"],
            PluginConnection.user_id == pending["user_id"],
            PluginConnection.plugin_id == plugin_id,
            PluginConnection.alias == pending["alias"],
        )
    )
    refresh = str(body.get("refresh_token") or "")
    if connection is None:
        connection = PluginConnection(
            id=new_id("con"),
            workspace_id=pending["workspace_id"],
            user_id=pending["user_id"],
            plugin_id=plugin_id,
            alias=pending["alias"],
            created_at=now,
        )
        db.add(connection)
        db.flush()
    elif not refresh:
        refresh = vault.stored_refresh_token(db, connection)
    connection.status = "active"
    connection.scopes = json.dumps(sorted(set(granted)))
    connection.updated_at = now
    vault.store(
        db,
        connection,
        vault.TokenBundle(
            access_token=str(body["access_token"]),
            refresh_token=refresh,
            expires_at=now + timedelta(seconds=int(expires_in)) if expires_in else None,
        ),
    )
    audit(
        db,
        pending["workspace_id"],
        "connection.saved",
        "connection",
        connection.id,
        f"{manifest.name} connection {connection.alias} through OAuth",
    )
    db.commit()
    db.refresh(connection)
    return connection
