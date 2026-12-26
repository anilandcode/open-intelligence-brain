"""Workspace-scoped Connectors routes for the hosted MCP app catalog."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from .access import WorkspaceAccess, audit_access, require_scope
from .database import get_db
from .mcp_plugins_api import _raise_plugin_error, _require_admin, _resolve_access
from .plugins import egress, mcp_plugins, oauth
from .plugins import tools as tool_runtime
from .plugins.mcp_catalog import MCP_CATALOG, McpCatalogEntry
from .plugins.models import McpServer, PluginConnection, ToolGrant
from .plugins.registry import manifest_for
from .plugins.runtime import connection_owner
from .plugins_schemas import (
    McpCatalogConnectRead,
    McpCatalogConnectRequest,
    McpCatalogEntryRead,
    McpCatalogRead,
)

router = APIRouter(prefix="/api/v1", tags=["MCP Catalog"])
_CATALOG_BY_SLUG = {entry.slug: entry for entry in MCP_CATALOG}


def _caller_connections(
    db: Session, access: WorkspaceAccess, plugin_id: str
) -> list[PluginConnection]:
    statement = select(PluginConnection).where(
        PluginConnection.workspace_id == access.workspace_id,
        PluginConnection.plugin_id == plugin_id,
    )
    if access.credential_id:
        statement = statement.join(ToolGrant, ToolGrant.connection_id == PluginConnection.id).where(
            ToolGrant.workspace_id == access.workspace_id,
            ToolGrant.credential_id == access.credential_id,
            ToolGrant.revoked_at.is_(None),
        )
    else:
        statement = statement.where(PluginConnection.user_id == connection_owner(access))
    return db.scalars(statement.order_by(PluginConnection.updated_at.desc())).all()


def _connection_health(db: Session, access: WorkspaceAccess, plugin_id: str) -> str:
    manifest = manifest_for(db, access.workspace_id, plugin_id)
    if manifest is None:
        return "not_connected"
    health = {
        tool_runtime.connection_health(db, connection, manifest)
        for connection in _caller_connections(db, access, plugin_id)
    }
    if "connected" in health:
        return "connected"
    if "needs_reconnect" in health:
        return "needs_reconnect"
    if "expired" in health:
        return "expired"
    return "not_connected"


def _catalog_entry(
    db: Session, access: WorkspaceAccess, entry: McpCatalogEntry
) -> McpCatalogEntryRead:
    server = db.scalar(
        select(McpServer).where(
            McpServer.workspace_id == access.workspace_id,
            McpServer.slug == entry.slug,
        )
    )
    plugin_id = f"mcp-{entry.slug}"
    return McpCatalogEntryRead(
        **entry.model_dump(),
        installed_server_id=server.id if server is not None else None,
        installed_server_name=server.name if server is not None else None,
        installed_server_url=server.url if server is not None else None,
        installed_server_auth_type=server.auth_type if server is not None else None,
        connection_health=(
            _connection_health(db, access, plugin_id) if server is not None else "not_connected"
        ),
    )


@router.get("/mcp-catalog", response_model=McpCatalogRead)
def list_mcp_catalog(
    access: WorkspaceAccess = Depends(_resolve_access),
    db: Session = Depends(get_db),
) -> McpCatalogRead:
    require_scope(access, "connectors:manage")
    return McpCatalogRead(entries=[_catalog_entry(db, access, entry) for entry in MCP_CATALOG])


@router.post(
    "/mcp-catalog/{slug}/connect",
    response_model=McpCatalogConnectRead,
)
def connect_catalog_mcp_app(
    slug: str,
    body: McpCatalogConnectRequest,
    response: Response,
    access: WorkspaceAccess = Depends(_resolve_access),
    db: Session = Depends(get_db),
) -> McpCatalogConnectRead:
    require_scope(access, "connectors:manage")
    if access.actor_kind != "user" or not access.actor_id:
        raise HTTPException(403, "only_a_person_can_connect_mcp_apps")
    entry = _CATALOG_BY_SLUG.get(slug)
    if entry is None:
        raise HTTPException(404, "mcp_catalog_app_not_found")

    server = db.scalar(
        select(McpServer).where(
            McpServer.workspace_id == access.workspace_id,
            McpServer.slug == entry.slug,
        )
    )
    if server is None:
        _require_admin(access)
        try:
            server = mcp_plugins.import_server(
                db,
                access,
                name=entry.name,
                slug=entry.slug,
                url=entry.url,
                auth_type="oauth",
            )
        except (
            mcp_plugins.McpPluginError,
            egress.EgressRefused,
            egress.EgressFailed,
            egress.EgressUnknown,
            mcp_plugins.mcp_client.McpError,
        ) as exc:
            _raise_plugin_error(exc)
        audit_access(db, access, "mcp_server.created", f"{server.name} at {server.host}")
    elif server.auth_type != "oauth":
        raise HTTPException(409, "mcp_catalog_server_not_oauth")

    manifest = manifest_for(db, access.workspace_id, f"mcp-{entry.slug}")
    if manifest is None:
        raise HTTPException(404, "mcp_server_not_found")
    try:
        authorization_url, state, binding = oauth.start(db, access, manifest, body.alias)
    except oauth.OAuthError as exc:
        status = 503 if exc.code.endswith("not_configured") else 409
        raise HTTPException(status, exc.code) from exc
    oauth.bind_browser(response, manifest.id, state, binding)
    return McpCatalogConnectRead(
        authorization_url=authorization_url,
        server_id=server.id,
    )
