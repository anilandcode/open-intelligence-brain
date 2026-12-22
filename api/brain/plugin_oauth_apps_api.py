"""Workspace-owned OAuth client configuration for built-in plugins."""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from .access import WorkspaceAccess, audit_access, require_scope, resolve_request_access
from .database import get_db
from .models import new_id
from .plugins import oauth, vault
from .plugins.models import PluginConnection, PluginOAuthApp
from .plugins.registry import manifest_for
from .plugins.runtime import _server_oauth_client
from .plugins_schemas import PluginOAuthAppRead

router = APIRouter(prefix="/api/v1", tags=["Plugins"])


def _resolve_access(
    db: Session = Depends(get_db),
    x_brain_token: str = Header(""),
    x_brain_session: str = Header(""),
    x_brain_workspace: str | None = Header(None),
) -> WorkspaceAccess:
    return resolve_request_access(db, x_brain_token, x_brain_session, x_brain_workspace)


def _require_admin_person(access: WorkspaceAccess) -> None:
    require_scope(access, "admin")
    if access.actor_kind != "user" or not access.actor_id:
        raise HTTPException(403, "only_a_person_can_manage_plugin_oauth_apps")
    if not access.can_administer:
        raise HTTPException(403, "Only an owner or admin can manage plugin OAuth apps")


def _manifest_or_404(db: Session, access: WorkspaceAccess, plugin_id: str):
    manifest = manifest_for(db, access.workspace_id, plugin_id)
    if manifest is None or manifest.auth.type != "oauth2" or manifest.mcp_url:
        raise HTTPException(404, "plugin_oauth_app_not_supported")
    return manifest


def _row(db: Session, workspace_id: str, plugin_id: str) -> PluginOAuthApp | None:
    return db.scalar(
        select(PluginOAuthApp).where(
            PluginOAuthApp.workspace_id == workspace_id,
            PluginOAuthApp.plugin_id == plugin_id,
        )
    )


def _read(workspace_id: str, manifest, row: PluginOAuthApp | None) -> PluginOAuthAppRead:
    server_client = _server_oauth_client(manifest.id)
    if row is not None:
        source = "console"
        client_id = row.client_id
        has_secret = bool(row.secret_ciphertext)
    elif server_client is not None:
        source = "server"
        client_id = server_client["client_id"]
        has_secret = bool(server_client.get("client_secret"))
    else:
        source = "none"
        client_id = None
        has_secret = False
    return PluginOAuthAppRead(
        source=source,
        client_id=client_id,
        has_secret=has_secret,
        redirect_uri=oauth.redirect_uri(manifest.id),
        scopes=sorted({scope for service in manifest.services for scope in service.scopes}),
        setup=(manifest.setup.model_dump() if manifest.setup is not None else None),
    )


@router.get("/plugins/{plugin_id}/oauth-app", response_model=PluginOAuthAppRead)
def get_plugin_oauth_app(
    plugin_id: str,
    access: WorkspaceAccess = Depends(_resolve_access),
    db: Session = Depends(get_db),
) -> PluginOAuthAppRead:
    _require_admin_person(access)
    manifest = _manifest_or_404(db, access, plugin_id)
    return _read(access.workspace_id, manifest, _row(db, access.workspace_id, plugin_id))


@router.put("/plugins/{plugin_id}/oauth-app", response_model=PluginOAuthAppRead)
async def put_plugin_oauth_app(
    plugin_id: str,
    request: Request,
    access: WorkspaceAccess = Depends(_resolve_access),
    db: Session = Depends(get_db),
) -> PluginOAuthAppRead:
    _require_admin_person(access)
    manifest = _manifest_or_404(db, access, plugin_id)
    try:
        payload = await request.json()
    except ValueError as exc:
        raise HTTPException(422, "invalid_oauth_app_request") from exc
    if not isinstance(payload, dict):
        raise HTTPException(422, "invalid_oauth_app_request")
    client_id_value = payload.get("client_id")
    secret_value = payload.get("client_secret")
    if not isinstance(client_id_value, str) or not client_id_value.strip():
        raise HTTPException(422, "oauth_client_id_required")
    client_id = client_id_value.strip()
    if len(client_id) > 500:
        raise HTTPException(422, "oauth_client_id_too_long")
    if secret_value is not None and not isinstance(secret_value, str):
        raise HTTPException(422, "invalid_oauth_client_secret")
    if isinstance(secret_value, str) and len(secret_value) > 8192:
        raise HTTPException(422, "oauth_client_secret_too_long")

    row = _row(db, access.workspace_id, plugin_id)
    server_client = _server_oauth_client(plugin_id)
    previous_client_id = (
        row.client_id if row is not None else server_client["client_id"] if server_client else None
    )
    client_id_changed = previous_client_id != client_id
    secret_provided = bool(secret_value)
    has_stored_secret = bool(row and row.secret_ciphertext)
    if (row is None or not has_stored_secret or client_id_changed) and not secret_provided:
        raise HTTPException(422, "oauth_client_secret_required")

    now = datetime.now(UTC)
    if row is None:
        row = PluginOAuthApp(
            id=new_id("poa"),
            workspace_id=access.workspace_id,
            plugin_id=plugin_id,
            client_id=client_id,
        )
        db.add(row)
    else:
        row.client_id = client_id
    if secret_provided:
        secret_value = str(secret_value)
        (
            row.secret_ciphertext,
            row.secret_nonce,
            row.secret_wrapped_dek,
            row.secret_kek_id,
            row.secret_format,
        ) = vault.seal_secret(
            secret_value,
            record_id=plugin_id,
            workspace_id=access.workspace_id,
        )
    row.updated_by_kind = access.actor_kind
    row.updated_by_id = access.actor_id
    row.updated_at = now
    if client_id_changed:
        connections = db.scalars(
            select(PluginConnection).where(
                PluginConnection.workspace_id == access.workspace_id,
                PluginConnection.plugin_id == plugin_id,
                PluginConnection.status == "active",
            )
        ).all()
        for connection in connections:
            connection.status = "needs_reconnect"
            connection.updated_at = now
    audit_access(db, access, "plugin_oauth_app.updated", f"{plugin_id} OAuth app updated")
    db.commit()
    db.refresh(row)
    return _read(access.workspace_id, manifest, row)


@router.delete("/plugins/{plugin_id}/oauth-app", status_code=204)
def delete_plugin_oauth_app(
    plugin_id: str,
    access: WorkspaceAccess = Depends(_resolve_access),
    db: Session = Depends(get_db),
) -> Response:
    _require_admin_person(access)
    _manifest_or_404(db, access, plugin_id)
    row = _row(db, access.workspace_id, plugin_id)
    if row is None:
        raise HTTPException(404, "plugin_oauth_app_not_found")
    server_client = _server_oauth_client(plugin_id)
    fallback_client_id = server_client["client_id"] if server_client else None
    if row.client_id != fallback_client_id:
        connections = db.scalars(
            select(PluginConnection).where(
                PluginConnection.workspace_id == access.workspace_id,
                PluginConnection.plugin_id == plugin_id,
                PluginConnection.status == "active",
            )
        ).all()
        now = datetime.now(UTC)
        for connection in connections:
            connection.status = "needs_reconnect"
            connection.updated_at = now
    db.delete(row)
    audit_access(db, access, "plugin_oauth_app.deleted", f"{plugin_id} OAuth app deleted")
    db.commit()
    return Response(status_code=204)
