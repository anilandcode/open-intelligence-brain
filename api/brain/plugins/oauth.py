"""Connect a provider account with OAuth 2: authorization code with PKCE.

`start` runs for a signed-in caller and remembers who asked in a single-use,
ten-minute `oauth_states` row. It also returns a browser binding nonce, which the
route sets as an HttpOnly cookie on the signed-in response and whose hash the row
keeps. The provider redirects the browser to the callback with no Brain
credentials, so the callback needs both the state and the matching nonce cookie:
a consent link opened in any other browser creates no connection. The connection
belongs to the workspace and user that started the flow. Scopes are the read-only
scopes of the services switched on when the flow started.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode, urlparse

import httpx
from fastapi import Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..access import WorkspaceAccess
from ..config import get_settings
from ..models import new_id
from ..services import audit
from . import egress, vault
from .manifest import PluginManifest
from .models import OAuthState, PluginConnection
from .registry import enabled_services, manifest_for, plugin_row
from .runtime import REFRESH_TIMEOUT, connection_owner, oauth_client_for

STATE_TTL = timedelta(minutes=10)


class OAuthError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def binding_cookie_name(state: str) -> str:
    """Per-flow cookie name, so two consents in one browser do not overwrite each other."""
    return f"brain_oauth_{_digest(state)[:16]}"


def _cookie_options(plugin_id: str) -> dict:
    return {
        "path": urlparse(redirect_uri(plugin_id)).path,
        "secure": get_settings().public_base_url.startswith("https://"),
        "httponly": True,
        "samesite": "lax",
    }


def bind_browser(response: Response, plugin_id: str, state: str, binding: str) -> None:
    """Set the nonce cookie on the signed-in response that started the flow."""
    response.set_cookie(
        binding_cookie_name(state),
        binding,
        max_age=int(STATE_TTL.total_seconds()),
        **_cookie_options(plugin_id),
    )


def unbind_browser(response: Response, plugin_id: str, state: str) -> None:
    response.delete_cookie(binding_cookie_name(state), **_cookie_options(plugin_id))


def redirect_uri(plugin_id: str) -> str:
    base = get_settings().public_base_url.rstrip("/")
    return f"{base}/api/v1/plugins/{plugin_id}/oauth/callback"


def requested_scopes(db: Session, workspace_id: str, manifest: PluginManifest) -> list[str]:
    on = enabled_services(plugin_row(db, workspace_id, manifest.id))
    return sorted({scope for s in manifest.services if s.id in on for scope in s.scopes})


def start(
    db: Session, access: WorkspaceAccess, manifest: PluginManifest, alias: str
) -> tuple[str, str, str]:
    """Remember who asked; return the consent URL, the state and the browser nonce."""
    if manifest.auth.type != "oauth2":
        raise OAuthError("not_an_oauth_plugin")
    client = oauth_client_for(db, access.workspace_id, manifest)
    if client is None:
        raise OAuthError("oauth_client_not_configured")
    if not vault.is_configured():
        raise OAuthError("vault_not_configured")
    if not enabled_services(plugin_row(db, access.workspace_id, manifest.id)):
        raise OAuthError("plugin_not_enabled")
    scopes = requested_scopes(db, access.workspace_id, manifest)
    if not scopes and not manifest.mcp_url:
        raise OAuthError("plugin_not_enabled")
    state = secrets.token_urlsafe(32)
    binding = secrets.token_urlsafe(32)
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
            browser_binding_hash=_digest(binding),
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
        "state": state,
        "code_challenge": challenge.decode().rstrip("="),
        "code_challenge_method": "S256",
    }
    if scopes:
        params["scope"] = " ".join(scopes)
    if manifest.mcp_url:
        params["resource"] = str(manifest.mcp_oauth_metadata.get("resource") or manifest.mcp_url)
    separator = "&" if "?" in manifest.auth.authorize_url else "?"
    return f"{manifest.auth.authorize_url}{separator}{urlencode(params)}", state, binding


def pending_identity(db: Session, plugin_id: str, state: str) -> tuple[str, str] | None:
    row = db.get(OAuthState, _digest(state)) if state else None
    if row is None or row.plugin_id != plugin_id:
        return None
    return row.workspace_id, row.user_id


def pending_workspace_id(db: Session, plugin_id: str, state: str) -> str | None:
    identity = pending_identity(db, plugin_id, state)
    return identity[0] if identity is not None else None


def _post_token(manifest: PluginManifest, data: dict[str, str]) -> dict:
    """Single token-endpoint chokepoint (mocked in tests). Never logs the response."""
    if manifest.mcp_url:
        data = {
            **data,
            "resource": str(manifest.mcp_oauth_metadata.get("resource") or manifest.mcp_url),
        }
        try:
            response = egress.send_raw(
                "POST",
                manifest.auth.token_url,
                token=None,
                allowed_hosts=manifest.hosts,
                headers={
                    "Accept": "application/json",
                    "Content-Type": "application/x-www-form-urlencoded",
                },
                content=urlencode(data).encode(),
            )
        except (egress.EgressFailed, egress.EgressUnknown, egress.EgressRefused) as exc:
            raise OAuthError("token_exchange_failed") from exc
        if response.status_code >= 400:
            raise OAuthError("token_exchange_rejected")
        try:
            body = json.loads(response.body)
        except (ValueError, UnicodeDecodeError) as exc:
            raise OAuthError("token_exchange_rejected") from exc
        if not isinstance(body, dict) or not body.get("access_token"):
            raise OAuthError("token_exchange_rejected")
        return body
    try:
        response = httpx.post(manifest.auth.token_url, data=data, timeout=REFRESH_TIMEOUT)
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


def complete(db: Session, plugin_id: str, state: str, code: str, binding: str) -> PluginConnection:
    """Exchange the code and save the connection for whoever started the flow.

    `binding` is the nonce cookie the callback request carried; it must match the
    one set on the browser that started the flow.
    """
    row = db.get(OAuthState, _digest(state)) if state else None
    if row is None or row.plugin_id != plugin_id:
        raise OAuthError("invalid_state")
    bound = bool(row.browser_binding_hash) and hmac.compare_digest(
        row.browser_binding_hash, _digest(binding or "")
    )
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
    if not bound:
        raise OAuthError("browser_mismatch")
    if pending["expires_at"] <= datetime.now(UTC):
        raise OAuthError("state_expired")
    manifest = manifest_for(db, pending["workspace_id"], plugin_id)
    client = (
        oauth_client_for(db, pending["workspace_id"], manifest) if manifest is not None else None
    )
    if manifest is None or client is None:
        raise OAuthError("oauth_client_not_configured")
    if not enabled_services(plugin_row(db, pending["workspace_id"], plugin_id)):
        raise OAuthError("plugin_not_enabled")
    if not code:
        raise OAuthError("missing_code")
    body = _post_token(
        manifest,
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
    from .sync import resume_reconnect_jobs

    resume_reconnect_jobs(db, connection.id, now=now)
    db.commit()
    db.refresh(connection)
    return connection
