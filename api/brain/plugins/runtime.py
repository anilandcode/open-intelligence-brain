"""Run plugin tools: content reads and approved writes.

Reads fetch one provider document and hand it to the governed ingest path, so
it becomes a source version and proposals, never canonical knowledge. Writes
run only from an approved staged action.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlencode

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..access import WorkspaceAccess
from ..config import get_settings
from ..connectors import ConnectorError, FetchedDocument, get_connector
from . import egress
from .manifest import PluginManifest
from .models import PluginConnection, PluginOAuthApp
from .vault import CredentialUnavailable, Refresher, TokenBundle, access_token, open_secret

REFRESH_TIMEOUT = 20.0


def connection_owner(access: WorkspaceAccess) -> str:
    """The user a connection belongs to.

    A person is their user id. A machine credential is its credential id, or a
    digest of the token when it has none, so a raw token never lands in a row.
    """
    if access.actor_kind == "user" and access.actor_id:
        return f"user:{access.actor_id}"
    if access.credential_id:
        return f"credential:{access.credential_id}"
    return "token:" + hashlib.sha256(access.principal.encode()).hexdigest()[:32]


def owned_connection(
    db: Session, access: WorkspaceAccess, plugin_id: str, connection_id: str
) -> PluginConnection | None:
    return db.scalar(
        select(PluginConnection).where(
            PluginConnection.id == connection_id,
            PluginConnection.workspace_id == access.workspace_id,
            PluginConnection.user_id == connection_owner(access),
            PluginConnection.plugin_id == plugin_id,
        )
    )


def _server_oauth_client(plugin_id: str) -> dict[str, str] | None:
    raw = get_settings().plugin_oauth_clients
    if not raw:
        return None
    try:
        clients = json.loads(raw)
    except ValueError:
        return None
    client = clients.get(plugin_id) if isinstance(clients, dict) else None
    if not isinstance(client, dict) or not client.get("client_id"):
        return None
    return {
        "client_id": str(client["client_id"]),
        "client_secret": str(client.get("client_secret", "")),
    }


def oauth_client(db: Session, workspace_id: str, plugin_id: str) -> dict[str, str] | None:
    row = db.scalar(
        select(PluginOAuthApp).where(
            PluginOAuthApp.workspace_id == workspace_id,
            PluginOAuthApp.plugin_id == plugin_id,
        )
    )
    if row is not None:
        secret = ""
        if row.secret_ciphertext and row.secret_nonce:
            secret = open_secret(
                row.secret_ciphertext,
                row.secret_nonce,
                record_id=row.plugin_id,
                workspace_id=row.workspace_id,
                wrapped_dek=row.secret_wrapped_dek,
                kek_id=row.secret_kek_id,
                format=row.secret_format or 1,
            )
        return {"client_id": row.client_id, "client_secret": secret}
    return _server_oauth_client(plugin_id)


def oauth_client_for(
    db: Session, workspace_id: str, manifest: PluginManifest
) -> dict[str, str] | None:
    if manifest.mcp_url:
        if manifest.mcp_auth_type != "oauth" or not manifest.mcp_client_id:
            return None
        return {"client_id": manifest.mcp_client_id}
    return oauth_client(db, workspace_id, manifest.id)


def _refreshed_bundle(status_code: int, decode) -> TokenBundle:
    try:
        data = decode()
    except (ValueError, UnicodeDecodeError) as exc:
        raise CredentialUnavailable("refresh_failed") from exc

    if (
        status_code in (400, 401)
        and isinstance(data, dict)
        and data.get("error") in {"invalid_grant", "invalid_client", "unauthorized_client"}
    ):
        raise CredentialUnavailable("refresh_rejected")
    if status_code >= 300:
        raise CredentialUnavailable("refresh_failed")
    if not isinstance(data, dict) or not isinstance(data.get("access_token"), str):
        raise CredentialUnavailable("refresh_failed")
    if not data["access_token"]:
        raise CredentialUnavailable("refresh_failed")

    refresh_token = data.get("refresh_token")
    if refresh_token is not None and not isinstance(refresh_token, str):
        raise CredentialUnavailable("refresh_failed")
    refresh_token = refresh_token or ""
    expires_in = data.get("expires_in")
    if expires_in is not None and (
        isinstance(expires_in, bool) or not isinstance(expires_in, (int, str))
    ):
        raise CredentialUnavailable("refresh_failed")
    try:
        expires_seconds = int(expires_in) if expires_in is not None else None
    except (TypeError, ValueError, OverflowError) as exc:
        raise CredentialUnavailable("refresh_failed") from exc
    if expires_seconds is not None and expires_seconds <= 0:
        raise CredentialUnavailable("refresh_failed")
    return TokenBundle(
        access_token=data["access_token"],
        refresh_token=refresh_token,
        expires_at=(
            datetime.now(UTC) + timedelta(seconds=expires_seconds) if expires_seconds else None
        ),
    )


def oauth_refresher(db: Session, workspace_id: str, manifest: PluginManifest) -> Refresher | None:
    """Exchange a refresh token at the manifest's token URL, server-side."""
    if manifest.auth.type != "oauth2":
        return None
    client = oauth_client_for(db, workspace_id, manifest)
    if client is None:
        return None

    def refresh(bundle: TokenBundle) -> TokenBundle:
        form = {
            "grant_type": "refresh_token",
            "refresh_token": bundle.refresh_token,
            **client,
        }
        if manifest.mcp_url:
            form["resource"] = str(manifest.mcp_oauth_metadata.get("resource") or manifest.mcp_url)
            try:
                raw = egress.send_raw(
                    "POST",
                    manifest.auth.token_url,
                    token=None,
                    allowed_hosts=manifest.hosts,
                    headers={
                        "Accept": "application/json",
                        "Content-Type": "application/x-www-form-urlencoded",
                    },
                    content=urlencode(form).encode(),
                )
            except (egress.EgressFailed, egress.EgressUnknown, egress.EgressRefused) as exc:
                raise CredentialUnavailable("refresh_failed") from exc
            return _refreshed_bundle(raw.status_code, lambda: json.loads(raw.body))
        else:
            try:
                response = httpx.post(
                    manifest.auth.token_url,
                    data=form,
                    timeout=REFRESH_TIMEOUT,
                )
            except httpx.HTTPError as exc:
                raise CredentialUnavailable("refresh_failed") from exc
            return _refreshed_bundle(response.status_code, response.json)

    return refresh


def fetch_document(
    db: Session,
    manifest: PluginManifest,
    document_id: str,
    *,
    token: str | None = None,
    connection: PluginConnection | None = None,
) -> FetchedDocument:
    """Read one document with a one-time token or a stored connection."""
    if connection is not None:
        try:
            token = access_token(
                db,
                connection,
                refresher=oauth_refresher(db, connection.workspace_id, manifest),
            )
        except CredentialUnavailable as exc:
            raise ConnectorError(f"Connection credential unavailable: {exc}") from exc
    if not token:
        raise ConnectorError("No credential for this provider")
    return get_connector(manifest.id).fetch_document(document_id, token)


def payload_digest(payload: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
