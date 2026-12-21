"""Admin routes for workspace-scoped remote MCP plugin imports."""

from __future__ import annotations

import json
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Header, HTTPException, Response
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from .access import WorkspaceAccess, audit_access, require_scope, resolve_request_access
from .database import get_db
from .plugins import egress, mcp_plugins, vault
from .plugins import tools as tool_runtime
from .plugins.models import (
    McpServer,
    McpServerTool,
    PluginConnection,
)
from .plugins.registry import plugin_row
from .plugins.runtime import connection_owner
from .plugins_schemas import (
    McpServerCreate,
    McpServerRead,
    McpServerToolRead,
    McpServerToolsEnable,
    McpServerToolsEnableRead,
    McpServerToolUpdate,
    McpServerUpdate,
)

router = APIRouter(prefix="/api/v1/mcp-servers", tags=["MCP Plugins"])


def _resolve_access(
    db: Session = Depends(get_db),
    x_brain_token: str = Header(""),
    x_brain_session: str = Header(""),
    x_brain_workspace: str | None = Header(None),
) -> WorkspaceAccess:
    return resolve_request_access(db, x_brain_token, x_brain_session, x_brain_workspace)


def _require_admin(access: WorkspaceAccess) -> None:
    require_scope(access, "admin")
    if access.actor_kind != "user" or not access.actor_id:
        raise HTTPException(403, "only_a_person_can_manage_mcp_servers")
    if not access.can_administer:
        raise HTTPException(403, "Only an owner or admin can manage MCP servers")


def _server_read(db: Session, row: McpServer) -> McpServerRead:
    tools = db.scalars(
        select(McpServerTool)
        .where(
            McpServerTool.server_id == row.id,
            McpServerTool.workspace_id == row.workspace_id,
        )
        .order_by(McpServerTool.name)
    ).all()
    return McpServerRead(
        id=row.id,
        plugin_id=f"mcp-{row.slug}",
        slug=row.slug,
        name=row.name,
        url=row.url,
        host=row.host,
        auth_type=row.auth_type,
        status=row.status,
        created_at=row.created_at,
        tools_refreshed_at=row.tools_refreshed_at,
        tools=[
            McpServerToolRead(
                id=tool.id,
                remote_name=tool.remote_name,
                name=tool.name,
                description=tool.description,
                screening_flags=json.loads(tool.screening_flags or "[]"),
                risk=tool.risk,
                risk_source=tool.risk_source,
                status=tool.status,
                definition_sha256=tool.definition_sha256,
            )
            for tool in tools
        ],
    )


def _server_or_404(db: Session, access: WorkspaceAccess, server_id: str) -> McpServer:
    row = db.scalar(
        select(McpServer).where(
            McpServer.id == server_id,
            McpServer.workspace_id == access.workspace_id,
        )
    )
    if row is None:
        raise HTTPException(404, "mcp_server_not_found")
    return row


def _compare_and_set_enable_tool(
    db: Session,
    *,
    workspace_id: str,
    server_id: str,
    tool_id: str,
    definition_sha256: str,
    screening_flags: str | None,
    risk: str,
    scope: str,
) -> bool:
    conditions = [
        McpServerTool.id == tool_id,
        McpServerTool.workspace_id == workspace_id,
        McpServerTool.server_id == server_id,
        McpServerTool.status == "pending_review",
        McpServerTool.definition_sha256 == definition_sha256,
        (
            McpServerTool.screening_flags.is_(None)
            if screening_flags is None
            else McpServerTool.screening_flags == screening_flags
        ),
    ]
    if scope == "read":
        conditions.append(McpServerTool.risk == risk)
    result = db.execute(
        update(McpServerTool)
        .where(*conditions)
        .values(status="enabled")
        .execution_options(synchronize_session=False)
    )
    return result.rowcount == 1


def _raise_plugin_error(exc: Exception) -> None:
    if isinstance(exc, mcp_plugins.McpPluginError):
        code = exc.code
        if code in {
            "url_too_long",
            "invalid_url",
            "https_url_required",
            "invalid_server_details",
            "invalid_auth_type",
            "mcp_oauth_pkce_unsupported",
        }:
            status = 422 if code != "mcp_oauth_pkce_unsupported" else 409
        elif code in {
            "mcp_server_slug_exists",
            "mcp_oauth_needs_registration",
            "mcp_oauth_registration_refused",
            "mcp_server_disabled",
            "plugin_not_enabled",
            "no_credential",
            "credential_expired",
        }:
            status = 409
        elif code.endswith("not_found"):
            status = 404
        else:
            status = 502
        raise HTTPException(status, code) from None
    if isinstance(exc, egress.EgressRefused):
        status = 422 if exc.code in {"host_not_public", "host_not_allowed"} else 502
        raise HTTPException(status, exc.code) from None
    if isinstance(exc, egress.EgressFailed):
        raise HTTPException(502, exc.code) from None
    if isinstance(exc, egress.EgressUnknown):
        raise HTTPException(502, exc.code) from None
    if isinstance(exc, mcp_plugins.mcp_client.McpError):
        status = 409 if exc.code == "unauthorized" else 502
        raise HTTPException(status, exc.code) from None
    raise exc


@router.get("", response_model=list[McpServerRead])
def list_mcp_servers(
    access: WorkspaceAccess = Depends(_resolve_access),
    db: Session = Depends(get_db),
) -> list[McpServerRead]:
    _require_admin(access)
    rows = db.scalars(
        select(McpServer)
        .where(McpServer.workspace_id == access.workspace_id)
        .order_by(McpServer.created_at.desc())
    ).all()
    return [_server_read(db, row) for row in rows]


@router.post("", response_model=McpServerRead, status_code=201)
def create_mcp_server(
    body: McpServerCreate,
    access: WorkspaceAccess = Depends(_resolve_access),
    db: Session = Depends(get_db),
) -> McpServerRead:
    _require_admin(access)
    try:
        row = mcp_plugins.import_server(
            db,
            access,
            name=body.name,
            slug=body.slug,
            url=body.url,
            auth_type=body.auth_type,
        )
    except (
        mcp_plugins.McpPluginError,
        egress.EgressRefused,
        egress.EgressFailed,
        egress.EgressUnknown,
        mcp_plugins.mcp_client.McpError,
    ) as exc:
        _raise_plugin_error(exc)
    audit_access(db, access, "mcp_server.created", f"{row.name} at {row.host}")
    db.commit()
    db.refresh(row)
    return _server_read(db, row)


@router.patch("/{server_id}", response_model=McpServerRead)
def update_mcp_server(
    server_id: str,
    body: McpServerUpdate,
    access: WorkspaceAccess = Depends(_resolve_access),
    db: Session = Depends(get_db),
) -> McpServerRead:
    _require_admin(access)
    row = _server_or_404(db, access, server_id)
    row.status = body.status
    plugin = plugin_row(db, access.workspace_id, f"mcp-{row.slug}")
    if plugin is not None:
        plugin.enabled = body.status == "active"
        plugin.updated_by_kind = access.actor_kind
        plugin.updated_by_id = access.actor_id
        plugin.updated_at = datetime.now(UTC)
    audit_access(db, access, "mcp_server.updated", f"{row.name}: {row.status}")
    db.commit()
    db.refresh(row)
    return _server_read(db, row)


@router.delete("/{server_id}", status_code=204)
def delete_mcp_server(
    server_id: str,
    access: WorkspaceAccess = Depends(_resolve_access),
    db: Session = Depends(get_db),
) -> Response:
    _require_admin(access)
    row = _server_or_404(db, access, server_id)
    now = datetime.now(UTC)
    row.status = "disabled"
    for tool in db.scalars(
        select(McpServerTool).where(
            McpServerTool.server_id == row.id,
            McpServerTool.workspace_id == access.workspace_id,
        )
    ).all():
        tool.status = "disabled"
    connections = db.scalars(
        select(PluginConnection)
        .where(
            PluginConnection.workspace_id == access.workspace_id,
            PluginConnection.plugin_id == f"mcp-{row.slug}",
        )
        .order_by(PluginConnection.id)
        .with_for_update()
    ).all()
    revoked_grants = 0
    for connection in connections:
        vault.forget(db, connection)
        connection.status = "revoked"
        connection.updated_at = now
        revoked_grants += tool_runtime.revoke_connection_tool_grants(
            db, access.workspace_id, connection.id, now
        )
    plugin = plugin_row(db, access.workspace_id, f"mcp-{row.slug}")
    if plugin is not None:
        plugin.enabled = False
        plugin.services = "[]"
        plugin.updated_by_kind = access.actor_kind
        plugin.updated_by_id = access.actor_id
        plugin.updated_at = now
    audit_access(
        db,
        access,
        "tool_grants.revoked_for_server",
        f"{revoked_grants} grants for {row.name}",
    )
    audit_access(db, access, "mcp_server.deleted", f"{row.name} at {row.host}")
    db.commit()
    return Response(status_code=204)


@router.post("/{server_id}/refresh", response_model=McpServerRead)
def refresh_mcp_server(
    server_id: str,
    access: WorkspaceAccess = Depends(_resolve_access),
    db: Session = Depends(get_db),
) -> McpServerRead:
    _require_admin(access)
    server = _server_or_404(db, access, server_id)
    connection = db.scalar(
        select(PluginConnection).where(
            PluginConnection.workspace_id == access.workspace_id,
            PluginConnection.plugin_id == f"mcp-{server.slug}",
            PluginConnection.user_id == connection_owner(access),
            PluginConnection.status == "active",
        )
    )
    if connection is None:
        raise HTTPException(404, "connection_not_found")
    try:
        mcp_plugins.refresh_tools(db, access, server, connection)
    except (
        mcp_plugins.McpPluginError,
        egress.EgressRefused,
        egress.EgressFailed,
        egress.EgressUnknown,
        mcp_plugins.mcp_client.McpError,
    ) as exc:
        _raise_plugin_error(exc)
    audit_access(db, access, "mcp_server.tools_refreshed", f"{server.name}")
    db.commit()
    db.refresh(server)
    return _server_read(db, server)


@router.patch("/{server_id}/tools/{tool_id}", response_model=McpServerToolRead)
def update_mcp_server_tool(
    server_id: str,
    tool_id: str,
    body: McpServerToolUpdate,
    access: WorkspaceAccess = Depends(_resolve_access),
    db: Session = Depends(get_db),
) -> McpServerToolRead:
    _require_admin(access)
    server = _server_or_404(db, access, server_id)
    tool = db.scalar(
        select(McpServerTool).where(
            McpServerTool.id == tool_id,
            McpServerTool.server_id == server.id,
            McpServerTool.workspace_id == access.workspace_id,
        )
    )
    if tool is None:
        raise HTTPException(404, "mcp_tool_not_found")
    if body.status is None and body.risk is None:
        raise HTTPException(422, "tool_update_required")
    if body.status == "enabled" and server.status != "active":
        raise HTTPException(409, "mcp_server_disabled")
    if body.status is not None:
        tool.status = body.status
    if body.risk is not None:
        tool.risk = body.risk
        tool.risk_source = "admin"
    audit_access(
        db,
        access,
        "mcp_server.tool_updated",
        f"{tool.name}: status {tool.status}, risk {tool.risk}",
    )
    db.commit()
    db.refresh(tool)
    return McpServerToolRead(
        id=tool.id,
        remote_name=tool.remote_name,
        name=tool.name,
        description=tool.description,
        screening_flags=json.loads(tool.screening_flags or "[]"),
        risk=tool.risk,
        risk_source=tool.risk_source,
        status=tool.status,
        definition_sha256=tool.definition_sha256,
    )


@router.post(
    "/{server_id}/tools/enable",
    response_model=McpServerToolsEnableRead,
)
def enable_reviewed_mcp_tools(
    server_id: str,
    body: McpServerToolsEnable,
    access: WorkspaceAccess = Depends(_resolve_access),
    db: Session = Depends(get_db),
) -> McpServerToolsEnableRead:
    _require_admin(access)
    server = _server_or_404(db, access, server_id)
    if server.status != "active":
        raise HTTPException(409, "mcp_server_disabled")
    pending = db.scalars(
        select(McpServerTool).where(
            McpServerTool.server_id == server.id,
            McpServerTool.workspace_id == access.workspace_id,
            McpServerTool.status == "pending_review",
        )
    ).all()
    enabled = 0
    skipped_screened = 0
    skipped_out_of_scope = 0
    skipped_changed = 0
    for tool in pending:
        definition_sha256 = tool.definition_sha256
        screening_flags = tool.screening_flags
        risk = tool.risk
        try:
            flags = json.loads(screening_flags or "[]")
        except ValueError:
            flags = ["invalid_screening_data"]
        if not isinstance(flags, list) or flags:
            skipped_screened += 1
            continue
        if body.scope == "read" and risk != "read":
            skipped_out_of_scope += 1
            continue
        if _compare_and_set_enable_tool(
            db,
            workspace_id=access.workspace_id,
            server_id=server.id,
            tool_id=tool.id,
            definition_sha256=definition_sha256,
            screening_flags=screening_flags,
            risk=risk,
            scope=body.scope,
        ):
            enabled += 1
        else:
            skipped_changed += 1
    audit_access(
        db,
        access,
        "mcp_server.tools_bulk_enabled",
        (
            f"{server.name}: scope={body.scope}; enabled={enabled}; "
            f"skipped_screened={skipped_screened}; "
            f"skipped_out_of_scope={skipped_out_of_scope}; "
            f"skipped_changed={skipped_changed}"
        ),
    )
    db.commit()
    return McpServerToolsEnableRead(
        scope=body.scope,
        enabled=enabled,
        skipped_screened=skipped_screened,
        skipped_out_of_scope=skipped_out_of_scope,
        skipped_changed=skipped_changed,
    )
