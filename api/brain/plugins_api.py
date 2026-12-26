"""Plugins: what is installed, what is on, and whose accounts it may use.

Routes:
    GET    /api/v1/plugins                                  catalog with this workspace's state
    PATCH  /api/v1/plugins/{plugin_id}                      enable a plugin or its services (admin)
    GET    /api/v1/plugins/{plugin_id}/connections          the caller's connections
    POST   /api/v1/plugins/{plugin_id}/connections          save a connection's token in the vault
    DELETE /api/v1/plugins/{plugin_id}/connections/{id}     revoke a connection and forget its token
    POST   /api/v1/plugins/{plugin_id}/oauth/start          begin OAuth consent for the caller
    GET    /api/v1/plugins/{plugin_id}/oauth/callback       the provider's redirect back
    POST   /api/v1/plugins/{plugin_id}/oauth/confirm        the CLI initiator finishes its flow
    GET    /api/v1/sync-jobs                                the caller's sync jobs
    POST   /api/v1/sync-jobs                                sync one service through a connection
    POST   /api/v1/sync-jobs/{id}/run                       queue a job to run on the next sweep
    DELETE /api/v1/sync-jobs/{id}                           stop syncing (sources stay)
    POST   /api/v1/sync-jobs/{id}/push                      enable Google push notifications
    DELETE /api/v1/sync-jobs/{id}/push                      stop Google push notifications
    GET    /api/v1/triggers                                 the caller's provider watches
    POST   /api/v1/tools/{tool_name}/run                    run a declared read tool
    GET    /api/v1/tool-calls                               the caller's tool-call log

No route returns a token. A connection belongs to one user in one workspace.
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from fastapi.responses import RedirectResponse
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from .access import (
    ReadScope,
    WorkspaceAccess,
    actor_ref,
    audit_access,
    require_scope,
    resolve_request_access,
    set_workspace_context,
)
from .config import get_settings
from .database import get_db
from .models import ApiCredential, WorkspaceMember, new_id
from .plugins import oauth, vault
from .plugins import tools as tool_runtime
from .plugins import triggers as push_triggers
from .plugins.manifest import PluginManifest
from .plugins.models import (
    Plugin,
    PluginConnection,
    SyncedItem,
    SyncJob,
    ToolCall,
    ToolGrant,
    WatchChannel,
)
from .plugins.registry import (
    enabled_services,
    manifest_catalog,
    manifest_for,
    plugin_row,
    set_state,
)
from .plugins.runtime import connection_owner, oauth_client_for, owned_connection
from .plugins_schemas import (
    ConnectionSave,
    OAuthConfirm,
    OAuthStart,
    OAuthStarted,
    PluginConnectionRead,
    PluginRead,
    PluginServiceRead,
    PluginToolRead,
    PluginUpdate,
    PushStatusRead,
    SyncJobCreate,
    SyncJobRead,
    ToolCallRead,
    ToolCatalogRead,
    ToolDetailRead,
    ToolGrantCreate,
    ToolGrantRead,
    ToolRun,
    ToolRunResult,
)
from .services import audit

router = APIRouter(prefix="/api/v1", tags=["Plugins"])
logger = logging.getLogger(__name__)


def _resolve_access(
    db: Session = Depends(get_db),
    x_brain_token: str = Header(""),
    x_brain_session: str = Header(""),
    x_brain_workspace: str | None = Header(None),
) -> WorkspaceAccess:
    return resolve_request_access(db, x_brain_token, x_brain_session, x_brain_workspace)


def _manifest_or_404(db: Session, workspace_id: str, plugin_id: str) -> PluginManifest:
    manifest = manifest_for(db, workspace_id, plugin_id)
    if manifest is None:
        raise HTTPException(404, "Plugin not found")
    return manifest


def _plugin_read(
    db: Session, workspace_id: str, manifest: PluginManifest, row: Plugin | None
) -> PluginRead:
    on = enabled_services(row)
    settings = get_settings()
    return PluginRead(
        id=manifest.id,
        name=manifest.name,
        version=manifest.version,
        description=manifest.description,
        auth_type=manifest.mcp_auth_type or manifest.auth.type,
        enabled=bool(row and row.enabled),
        can_ingest=manifest.ingest_tool is not None,
        can_sync=any(t.handler == "sync.pull" for t in manifest.tools),
        oauth_ready=manifest.auth.type == "oauth2"
        and oauth_client_for(db, workspace_id, manifest) is not None,
        gmail_push_ready=manifest.id == "google"
        and bool(
            settings.google_pubsub_topic
            and settings.google_pubsub_audience
            and settings.google_pubsub_service_account
        ),
        services=[
            PluginServiceRead(id=s.id, name=s.name, scopes=list(s.scopes), enabled=s.id in on)
            for s in manifest.services
        ],
        tools=[
            PluginToolRead(
                name=t.name,
                description=t.description,
                risk=t.risk,
                service=t.service,
                handler=t.handler,
                input_schema=t.input_schema,
                runnable=t.handler in {"http.request", "mcp.call_tool", "http.proxy"}
                and t.risk == "read",
            )
            for t in manifest.tools
        ],
    )


@router.get("/tools", response_model=list[ToolCatalogRead])
def find_tools(
    query: str = Query(default="", max_length=200),
    plugin: str = Query(default="", max_length=40),
    access: WorkspaceAccess = Depends(_resolve_access),
    db: Session = Depends(get_db),
) -> list[ToolCatalogRead]:
    require_scope(access, "tools:run")
    return [
        ToolCatalogRead.model_validate(item)
        for item in tool_runtime.list_available_tools(
            db,
            access,
            query=query,
            plugin=plugin,
            include_unconnected=access.credential_id is None,
        )
    ]


@router.get("/tools/{tool_name}", response_model=ToolDetailRead)
def get_tool(
    tool_name: str,
    access: WorkspaceAccess = Depends(_resolve_access),
    db: Session = Depends(get_db),
) -> ToolDetailRead:
    require_scope(access, "tools:run")
    return ToolDetailRead.model_validate(
        tool_runtime.available_tool_schema(
            db,
            access,
            tool_name,
            include_unconnected=access.credential_id is None,
        )
    )


def _tool_grant_read(grant: ToolGrant, credential: ApiCredential, connection: PluginConnection):
    return ToolGrantRead(
        id=grant.id,
        credential_id=credential.id,
        credential_name=credential.name,
        connection_id=connection.id,
        connection_alias=connection.alias,
        tool_name=grant.tool_name,
        created_at=grant.created_at,
        revoked_at=grant.revoked_at,
    )


@router.get("/tool-grants", response_model=list[ToolGrantRead])
def list_tool_grants(
    access: WorkspaceAccess = Depends(_resolve_access),
    db: Session = Depends(get_db),
) -> list[ToolGrantRead]:
    rows = db.execute(
        select(ToolGrant, ApiCredential, PluginConnection)
        .join(ApiCredential, ApiCredential.id == ToolGrant.credential_id)
        .join(PluginConnection, PluginConnection.id == ToolGrant.connection_id)
        .where(
            ToolGrant.workspace_id == access.workspace_id,
            PluginConnection.workspace_id == access.workspace_id,
            PluginConnection.user_id == tool_runtime.connection_owner(access),
        )
        .order_by(ToolGrant.created_at.desc(), ToolGrant.tool_name)
    ).all()
    return [
        _tool_grant_read(grant, credential, connection) for grant, credential, connection in rows
    ]


@router.post("/tool-grants", response_model=list[ToolGrantRead], status_code=201)
def grant_tools(
    body: ToolGrantCreate,
    access: WorkspaceAccess = Depends(_resolve_access),
    db: Session = Depends(get_db),
) -> list[ToolGrantRead]:
    connection, credential, grants = tool_runtime.create_tool_grants(
        db, access, body.credential_id, body.connection_id, body.tools
    )
    audit_access(
        db,
        access,
        "tool_grant.created",
        f"{len(grants)} tools for {credential.name} on {connection.alias}",
    )
    db.commit()
    return [_tool_grant_read(grant, credential, connection) for grant in grants]


@router.delete("/tool-grants/{grant_id}", status_code=204)
def revoke_tool_grant(
    grant_id: str,
    access: WorkspaceAccess = Depends(_resolve_access),
    db: Session = Depends(get_db),
) -> Response:
    if access.actor_kind != "user" or not access.actor_id:
        raise HTTPException(403, "only_a_person_can_grant")
    grant = db.scalar(
        select(ToolGrant).where(
            ToolGrant.id == grant_id,
            ToolGrant.workspace_id == access.workspace_id,
        )
    )
    connection = (
        db.scalar(
            select(PluginConnection).where(
                PluginConnection.id == grant.connection_id,
                PluginConnection.workspace_id == access.workspace_id,
            )
        )
        if grant
        else None
    )
    if (
        grant is None
        or connection is None
        or connection.user_id != tool_runtime.connection_owner(access)
    ):
        raise HTTPException(404, "tool_grant_not_found")
    if tool_runtime.mark_tool_grant_revoked(grant):
        credential = db.get(ApiCredential, grant.credential_id)
        audit_access(
            db,
            access,
            "tool_grant.revoked",
            f"{grant.tool_name} for {credential.name if credential else grant.credential_id} on {connection.alias}",
        )
        db.commit()
    return Response(status_code=204)


@router.post("/tools/{tool_name}/run", response_model=ToolRunResult)
def run_tool(
    tool_name: str,
    body: ToolRun,
    access: WorkspaceAccess = Depends(_resolve_access),
    db: Session = Depends(get_db),
) -> ToolRunResult:
    require_scope(access, "tools:run")
    return ToolRunResult(
        **tool_runtime.run_read(
            db,
            access,
            tool_name,
            body.connection_id,
            body.arguments,
            capture=body.capture,
        )
    )


@router.get("/tool-calls", response_model=list[ToolCallRead])
def list_tool_calls(
    access: WorkspaceAccess = Depends(_resolve_access),
    db: Session = Depends(get_db),
) -> list[ToolCallRead]:
    require_scope(access, "tools:run")
    scope = ReadScope.of(access)
    rows = db.scalars(
        scope.apply(select(ToolCall), ToolCall)
        .where(tool_runtime.visible_tool_call_filter(db, access))
        .order_by(ToolCall.created_at.desc())
        .limit(100)
    ).all()
    return [ToolCallRead.model_validate(row, from_attributes=True) for row in rows]


def _connection_read(db: Session, row: PluginConnection) -> PluginConnectionRead:
    state, expires_at = vault.credential_state(db, row)
    if row.status == "needs_reconnect":
        health = "needs_reconnect"
    elif row.status != "active":
        health = "expired"
    elif state == "none" and (
        (manifest := manifest_for(db, row.workspace_id, row.plugin_id)) is None
        or manifest.mcp_auth_type != "none"
    ):
        health = "expired"
    elif state == "expired" and not vault.stored_refresh_token(db, row):
        health = "expired"
    else:
        health = "connected"
    return PluginConnectionRead(
        id=row.id,
        plugin_id=row.plugin_id,
        alias=row.alias,
        status=row.status,
        scopes=json.loads(row.scopes or "[]"),
        account_label=row.account_label,
        credential_state=state if row.status == "active" else "none",
        expires_at=expires_at,
        health=health,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


@router.get("/plugins", response_model=list[PluginRead])
def list_plugins(
    access: WorkspaceAccess = Depends(_resolve_access), db: Session = Depends(get_db)
) -> list[PluginRead]:
    require_scope(access, "connectors:read")
    rows = {
        row.plugin_id: row
        for row in db.scalars(select(Plugin).where(Plugin.workspace_id == access.workspace_id))
    }
    return [
        _plugin_read(db, access.workspace_id, manifest, rows.get(manifest.id))
        for manifest in manifest_catalog(db, access.workspace_id).values()
    ]


@router.patch("/plugins/{plugin_id}", response_model=PluginRead)
def update_plugin(
    plugin_id: str,
    body: PluginUpdate,
    access: WorkspaceAccess = Depends(_resolve_access),
    db: Session = Depends(get_db),
) -> PluginRead:
    require_scope(access, "admin")
    if not access.can_administer:
        raise HTTPException(403, "Only an owner or admin can change plugins")
    manifest = _manifest_or_404(db, access.workspace_id, plugin_id)
    try:
        row = set_state(
            db,
            access.workspace_id,
            manifest,
            enabled=body.enabled,
            services=body.services,
            actor=actor_ref(access),
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    enabled = enabled_services(row)
    channels = db.scalars(
        select(WatchChannel)
        .join(SyncJob, SyncJob.id == WatchChannel.sync_job_id)
        .where(
            SyncJob.workspace_id == access.workspace_id,
            SyncJob.plugin_id == manifest.id,
            WatchChannel.status.in_(("active", "error")),
        )
    ).all()
    for channel in channels:
        if channel.service not in enabled:
            push_triggers.stop_watch(db, channel)
    audit(
        db,
        access.workspace_id,
        "plugin.updated",
        "plugin",
        manifest.id,
        f"{manifest.name}: {'on' if row.enabled else 'off'}, services {row.services}",
        actor=access,
    )
    db.commit()
    db.refresh(row)
    return _plugin_read(db, access.workspace_id, manifest, row)


def _owned(db: Session, access: WorkspaceAccess, plugin_id: str):
    return select(PluginConnection).where(
        PluginConnection.workspace_id == access.workspace_id,
        PluginConnection.user_id == connection_owner(access),
        PluginConnection.plugin_id == plugin_id,
    )


@router.get("/plugins/{plugin_id}/connections", response_model=list[PluginConnectionRead])
def list_plugin_connections(
    plugin_id: str,
    access: WorkspaceAccess = Depends(_resolve_access),
    db: Session = Depends(get_db),
) -> list[PluginConnectionRead]:
    require_scope(access, "connectors:read")
    _manifest_or_404(db, access.workspace_id, plugin_id)
    rows = db.scalars(_owned(db, access, plugin_id).order_by(PluginConnection.alias)).all()
    return [_connection_read(db, row) for row in rows]


@router.post(
    "/plugins/{plugin_id}/connections", response_model=PluginConnectionRead, status_code=201
)
def save_plugin_connection(
    plugin_id: str,
    body: ConnectionSave,
    access: WorkspaceAccess = Depends(_resolve_access),
    db: Session = Depends(get_db),
) -> PluginConnectionRead:
    require_scope(access, "connectors:manage")
    manifest = _manifest_or_404(db, access.workspace_id, plugin_id)
    if manifest.auth.type == "bridge":
        raise HTTPException(400, "connect_through_bridge")
    if manifest.mcp_auth_type == "oauth":
        raise HTTPException(400, "connect_through_oauth")
    no_auth = manifest.mcp_auth_type == "none"
    if no_auth and (body.access_token or body.refresh_token):
        raise HTTPException(422, "no_auth_plugin_does_not_accept_tokens")
    if not no_auth and not body.access_token:
        raise HTTPException(422, "access_token_required")
    if not enabled_services(plugin_row(db, access.workspace_id, plugin_id)):
        raise HTTPException(409, "plugin_not_enabled")
    if not no_auth and not vault.is_configured():
        raise HTTPException(503, "vault_not_configured")
    now = datetime.now(UTC)
    row = db.scalar(_owned(db, access, plugin_id).where(PluginConnection.alias == body.alias))
    if row is None:
        row = PluginConnection(
            id=new_id("con"),
            workspace_id=access.workspace_id,
            user_id=connection_owner(access),
            plugin_id=plugin_id,
            alias=body.alias,
            created_at=now,
        )
        db.add(row)
        db.flush()
    row.status = "active"
    row.scopes = json.dumps([] if manifest.mcp_auth_type else body.scopes)
    row.account_label = body.account_label
    row.updated_at = now
    if no_auth:
        vault.forget(db, row)
    else:
        vault.store(
            db,
            row,
            vault.TokenBundle(
                access_token=body.access_token,
                refresh_token=body.refresh_token or "",
                expires_at=body.expires_at,
            ),
        )
    audit(
        db,
        access.workspace_id,
        "connection.saved",
        "connection",
        row.id,
        f"{manifest.name} connection {row.alias}",
        actor=access,
    )
    db.commit()
    db.refresh(row)
    return _connection_read(db, row)


@router.delete("/plugins/{plugin_id}/connections/{connection_id}", status_code=204)
def revoke_plugin_connection(
    plugin_id: str,
    connection_id: str,
    access: WorkspaceAccess = Depends(_resolve_access),
    db: Session = Depends(get_db),
) -> Response:
    require_scope(access, "connectors:manage")
    row = db.scalar(
        _owned(db, access, plugin_id).where(PluginConnection.id == connection_id).with_for_update()
    )
    if row is None:
        raise HTTPException(404, "Connection not found")
    now = datetime.now(UTC)
    channels = db.scalars(
        select(WatchChannel).where(
            WatchChannel.connection_id == row.id,
            WatchChannel.status.in_(("active", "error")),
        )
    ).all()
    for channel in channels:
        push_triggers.stop_watch(db, channel)
    vault.forget(db, row)
    revoked_grants = tool_runtime.revoke_connection_tool_grants(
        db, access.workspace_id, row.id, now
    )
    for job in db.scalars(select(SyncJob).where(SyncJob.connection_id == row.id)):
        job.status = "paused"
        job.pause_reason = ""
        job.last_error = "connection_revoked"
        job.next_run_at = None
    row.status = "revoked"
    row.updated_at = now
    audit_access(
        db,
        access,
        "tool_grants.revoked_for_connection",
        f"{revoked_grants} grants for {plugin_id} connection {row.alias}",
    )
    audit(
        db,
        access.workspace_id,
        "connection.revoked",
        "connection",
        row.id,
        f"{plugin_id} connection {row.alias}",
        actor=access,
    )
    db.commit()
    return Response(status_code=204)


@router.post("/plugins/{plugin_id}/oauth/start", response_model=OAuthStarted)
def start_plugin_oauth(
    plugin_id: str,
    body: OAuthStart,
    response: Response,
    access: WorkspaceAccess = Depends(_resolve_access),
    db: Session = Depends(get_db),
) -> OAuthStarted:
    """Begin consent. The browser that receives this response is the only one whose
    callback can complete it: the binding nonce rides in an HttpOnly cookie."""
    require_scope(access, "connectors:manage")
    manifest = _manifest_or_404(db, access.workspace_id, plugin_id)
    try:
        url, state, binding = oauth.start(
            db, access, manifest, body.alias, cli_port=body.cli_redirect_port
        )
    except oauth.OAuthError as exc:
        status = 503 if exc.code.endswith("not_configured") else 409
        raise HTTPException(status, exc.code) from exc
    if binding:
        oauth.bind_browser(response, plugin_id, state, binding)
    return OAuthStarted(authorize_url=url)


@router.post("/plugins/{plugin_id}/oauth/confirm", response_model=PluginConnectionRead)
def confirm_plugin_oauth(
    plugin_id: str,
    body: OAuthConfirm,
    access: WorkspaceAccess = Depends(_resolve_access),
    db: Session = Depends(get_db),
) -> PluginConnectionRead:
    """Finish a CLI flow with the confirmation its loopback listener received. Only
    the credential that started the flow may finish it."""
    require_scope(access, "connectors:manage")
    try:
        connection = oauth.confirm(db, access, plugin_id, body.state, body.confirmation)
    except oauth.OAuthError as exc:
        if exc.code.endswith("not_configured"):
            status = 503
        elif exc.code == "not_initiator":
            status = 403
        else:
            status = 409
        raise HTTPException(status, exc.code) from exc
    _refresh_mcp_tools(db, plugin_id, connection, connection.user_id)
    return _connection_read(db, connection)


def _console(result: str) -> RedirectResponse:
    base = get_settings().public_base_url.rstrip("/")
    return RedirectResponse(f"{base}/#/console/connectors?oauth={result}", status_code=303)


@router.get("/plugins/{plugin_id}/oauth/callback", include_in_schema=False)
def plugin_oauth_callback(
    plugin_id: str,
    request: Request,
    state: str = Query("", max_length=200),
    code: str = Query("", max_length=4000),
    error: str = Query("", max_length=200),
    db: Session = Depends(get_db),
) -> RedirectResponse:
    """The provider's redirect. Carries no Brain credential; the state row decides
    whose connection this is, and only the browser holding the state's binding
    cookie may complete it. The response never echoes a code or token."""
    binding = request.cookies.get(oauth.binding_cookie_name(state), "")
    if oauth.cli_port_for(db, plugin_id, state):
        workspace_id = oauth.pending_workspace_id(db, plugin_id, state)
        if workspace_id is not None:
            set_workspace_context(db, workspace_id)
        try:
            target = oauth.hold_for_cli(db, plugin_id, state, code, error)
        except oauth.OAuthError as exc:
            return _console(exc.code)
        return RedirectResponse(target, status_code=303)
    response = _finish_oauth_callback(db, plugin_id, state, code, error, binding)
    oauth.unbind_browser(response, plugin_id, state)
    return response


def _finish_oauth_callback(
    db: Session, plugin_id: str, state: str, code: str, error: str, binding: str
) -> RedirectResponse:
    pending = oauth.pending_identity(db, plugin_id, state)
    workspace_id = pending[0] if pending is not None else None
    state_user_id = pending[1] if pending is not None else ""
    if workspace_id is not None:
        set_workspace_context(db, workspace_id)
    if error:
        # Consume the state so a denied consent cannot be completed later.
        try:
            oauth.complete(db, plugin_id, state, "", binding)
        except oauth.OAuthError:
            pass
        return _console("denied")
    try:
        connection = oauth.complete(db, plugin_id, state, code, binding)
    except oauth.OAuthError as exc:
        return _console(exc.code)
    _refresh_mcp_tools(db, plugin_id, connection, state_user_id)
    return _console("connected")


def _refresh_mcp_tools(
    db: Session, plugin_id: str, connection: PluginConnection, state_user_id: str
) -> None:
    if plugin_id.startswith("mcp-"):
        from .plugins import mcp_plugins
        from .plugins.models import McpServer

        server = db.scalar(
            select(McpServer).where(
                McpServer.workspace_id == connection.workspace_id,
                McpServer.slug == plugin_id.removeprefix("mcp-"),
            )
        )
        if server is not None:
            state_user = (
                state_user_id.removeprefix("user:")
                if state_user_id.startswith("user:") and state_user_id == connection.user_id
                else ""
            )
            member = (
                db.scalar(
                    select(WorkspaceMember).where(
                        WorkspaceMember.workspace_id == connection.workspace_id,
                        WorkspaceMember.user_id == state_user,
                    )
                )
                if state_user
                else None
            )
            if member is None or member.role not in {"owner", "admin"}:
                return
            try:
                mcp_plugins.refresh_tools(db, connection.workspace_id, server, connection)
                db.commit()
            except Exception:
                db.rollback()
                logger.warning("MCP tool refresh after OAuth callback failed")


def _job_read(db: Session, row: SyncJob) -> SyncJobRead:
    result = SyncJobRead.model_validate(row, from_attributes=True)
    channel = db.scalar(
        select(WatchChannel)
        .where(
            WatchChannel.sync_job_id == row.id,
            WatchChannel.status.in_(("active", "error")),
        )
        .order_by(WatchChannel.created_at.desc())
    )
    if channel is None:
        return result
    return result.model_copy(
        update={"push": PushStatusRead(status=channel.status, expires_at=channel.expires_at)}
    )


def _owned_job(db: Session, access: WorkspaceAccess, job_id: str) -> SyncJob:
    row = db.scalar(
        select(SyncJob).where(
            SyncJob.id == job_id,
            SyncJob.workspace_id == access.workspace_id,
            SyncJob.user_id == connection_owner(access),
        )
    )
    if row is None:
        raise HTTPException(404, "Sync job not found")
    return row


@router.get("/sync-jobs", response_model=list[SyncJobRead])
def list_sync_jobs(
    access: WorkspaceAccess = Depends(_resolve_access), db: Session = Depends(get_db)
) -> list[SyncJobRead]:
    require_scope(access, "connectors:read")
    rows = db.scalars(
        select(SyncJob)
        .where(
            SyncJob.workspace_id == access.workspace_id,
            SyncJob.user_id == connection_owner(access),
        )
        .order_by(SyncJob.created_at.desc())
    ).all()
    return [_job_read(db, row) for row in rows]


@router.post("/sync-jobs", response_model=SyncJobRead, status_code=201)
def create_sync_job(
    body: SyncJobCreate,
    access: WorkspaceAccess = Depends(_resolve_access),
    db: Session = Depends(get_db),
) -> SyncJobRead:
    require_scope(access, "connectors:manage")
    connection = db.scalar(
        select(PluginConnection).where(
            PluginConnection.id == body.connection_id,
            PluginConnection.workspace_id == access.workspace_id,
            PluginConnection.user_id == connection_owner(access),
        )
    )
    if (
        connection is None
        or owned_connection(db, access, connection.plugin_id, connection.id) is None
    ):
        raise HTTPException(404, "Connection not found")
    if connection.status != "active":
        raise HTTPException(409, "connection_not_active")
    manifest = _manifest_or_404(db, access.workspace_id, connection.plugin_id)
    service = manifest.service(body.service)
    if service is None or manifest.sync_tool(body.service) is None:
        raise HTTPException(422, "This service does not sync")
    if body.service not in enabled_services(plugin_row(db, access.workspace_id, manifest.id)):
        raise HTTPException(409, "plugin_not_enabled")
    granted = set(json.loads(connection.scopes or "[]"))
    if not set(service.scopes) <= granted:
        raise HTTPException(409, "scope_not_granted")
    existing = db.scalar(
        select(SyncJob).where(
            SyncJob.connection_id == connection.id, SyncJob.service == body.service
        )
    )
    if existing is not None:
        raise HTTPException(409, "already_syncing")
    now = datetime.now(UTC)
    row = SyncJob(
        id=new_id("syn"),
        workspace_id=access.workspace_id,
        user_id=connection.user_id,
        connection_id=connection.id,
        plugin_id=manifest.id,
        service=body.service,
        status="idle",
        sensitivity=body.sensitivity,
        interval_minutes=body.interval_minutes,
        next_run_at=now,
        created_at=now,
    )
    db.add(row)
    audit(
        db,
        access.workspace_id,
        "sync.created",
        "sync_job",
        row.id,
        f"{manifest.name} {service.name} through {connection.alias}",
        actor=access,
    )
    db.commit()
    db.refresh(row)
    return _job_read(db, row)


@router.post("/sync-jobs/{job_id}/run", response_model=SyncJobRead)
def run_sync_job(
    job_id: str,
    access: WorkspaceAccess = Depends(_resolve_access),
    db: Session = Depends(get_db),
) -> SyncJobRead:
    require_scope(access, "connectors:manage")
    row = _owned_job(db, access, job_id)
    if row.status != "running":
        row.status = "idle"
        row.last_error = ""
        row.next_run_at = datetime.now(UTC)
        db.commit()
        db.refresh(row)
    return _job_read(db, row)


@router.post("/sync-jobs/{job_id}/push", response_model=SyncJobRead)
def start_sync_job_push(
    job_id: str,
    access: WorkspaceAccess = Depends(_resolve_access),
    db: Session = Depends(get_db),
) -> SyncJobRead:
    require_scope(access, "connectors:manage")
    row = _owned_job(db, access, job_id)
    try:
        push_triggers.start_watch(db, row)
    except push_triggers.TriggerError as exc:
        db.rollback()
        raise HTTPException(409, exc.code) from None
    db.commit()
    db.refresh(row)
    return _job_read(db, row)


@router.delete("/sync-jobs/{job_id}/push", status_code=204)
def stop_sync_job_push(
    job_id: str,
    access: WorkspaceAccess = Depends(_resolve_access),
    db: Session = Depends(get_db),
) -> Response:
    require_scope(access, "connectors:manage")
    row = _owned_job(db, access, job_id)
    channels = db.scalars(
        select(WatchChannel).where(
            WatchChannel.sync_job_id == row.id,
            WatchChannel.status.in_(("active", "error")),
        )
    ).all()
    for channel in channels:
        push_triggers.stop_watch(db, channel)
    db.commit()
    return Response(status_code=204)


@router.delete("/sync-jobs/{job_id}", status_code=204)
def delete_sync_job(
    job_id: str,
    access: WorkspaceAccess = Depends(_resolve_access),
    db: Session = Depends(get_db),
) -> Response:
    require_scope(access, "connectors:manage")
    row = _owned_job(db, access, job_id)
    channels = db.scalars(
        select(WatchChannel).where(
            WatchChannel.sync_job_id == row.id,
            WatchChannel.status.in_(("active", "error")),
        )
    ).all()
    for channel in channels:
        push_triggers.stop_watch(db, channel)
    db.execute(delete(SyncedItem).where(SyncedItem.sync_job_id == row.id))
    db.delete(row)
    audit(
        db,
        access.workspace_id,
        "sync.deleted",
        "sync_job",
        job_id,
        f"{row.plugin_id} {row.service}; synced sources stay",
        actor=access,
    )
    db.commit()
    return Response(status_code=204)
