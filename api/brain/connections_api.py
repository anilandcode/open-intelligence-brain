"""Connections hub + staged action queue (mcp-auth-bridge integration).

Routes:
    GET   /api/v1/connections                    connected accounts (masked)
    POST  /api/v1/connections/link               start an OAuth connect flow
    PATCH /api/v1/connections/{account_id}       rename an alias
    POST  /api/v1/oauth/verify                   redeem the bridge's session_uri
    GET   /api/v1/staged-actions                 the approval queue
    POST  /api/v1/staged-actions                 stage a registered non-read tool call
    POST  /api/v1/staged-actions/{id}/approve    execute exactly once
    POST  /api/v1/staged-actions/{id}/reject     discard

Identity follows the repo's single resolver (one credential class per
request). The bridge user key is derived from the resolved actor, so a human
and a machine credential never share connected accounts.
"""

from __future__ import annotations

import json
import logging
import time
from datetime import UTC, datetime
from uuid import uuid4

from fastapi import APIRouter, Depends, Header, HTTPException
from sqlalchemy import and_, or_, select, update
from sqlalchemy.orm import Session

from .access import (
    WorkspaceAccess,
    actor_ref,
    require_deployment_operator,
    require_scope,
    resolve_request_access,
)
from .bridge_client import BridgeClient, BridgeError
from .config import get_settings
from .connections import StagedAction
from .connections_schemas import (
    AliasUpdate,
    AppCredentialsUpdate,
    ConnectionRead,
    LinkStartRead,
    LinkStartRequest,
    StagedActionCreate,
    StagedActionDecision,
    StagedActionRead,
    VerifyRead,
    VerifyRequest,
)
from .database import get_db
from .plugins import egress, vault
from .plugins import tools as tool_runtime
from .plugins.models import PluginConnection
from .plugins.policies import check_policy
from .plugins.registry import ResolvedTool, ToolUnavailable, resolve_tool
from .plugins.runtime import connection_owner, oauth_refresher, payload_digest

logger = logging.getLogger("brain.connections")

router = APIRouter(prefix="/api/v1", tags=["Connections"])

# Risk classes whose approval needs an owner or admin, not just reviews:write.
ADMIN_RISKS = frozenset({"destructive", "external-send"})


class BridgeNotConfigured(RuntimeError):
    pass


def get_bridge() -> BridgeClient:
    settings = get_settings()
    if not settings.mab_bridge_url or not settings.mab_service_token:
        raise BridgeNotConfigured("mab bridge is not configured")
    return BridgeClient(settings.mab_bridge_url, settings.mab_service_token)


def _resolve_access(
    db: Session = Depends(get_db),
    x_brain_token: str = Header(""),
    x_brain_session: str = Header(""),
    x_brain_workspace: str | None = Header(None),
) -> WorkspaceAccess:
    # Same shape as studio_api: the shared resolver is a plain function, so
    # each router wraps it in its own FastAPI dependency exactly once.
    return resolve_request_access(db, x_brain_token, x_brain_session, x_brain_workspace)


def _bridge_user(access: WorkspaceAccess) -> str:
    """The bridge account owner key: unique, stable and bound to the workspace.

    Never derived from a display preview or a raw token: previews collide
    across keys and workspaces, and a raw legacy token is a secret. Legacy
    grants carry no credential id, so they cannot own bridge accounts.
    """
    if access.actor_kind == "user" and access.actor_id:
        return f"user:{access.workspace_id}:{access.actor_id}"
    if access.actor_kind == "token" and access.credential_id:
        return f"token:{access.workspace_id}:{access.credential_id}"
    raise HTTPException(403, "bridge_requires_api_key_or_session")


def _connection_read(raw: dict) -> ConnectionRead:
    return ConnectionRead(
        connected_account_id=str(raw.get("connected_account_id", "")),
        toolkit_slug=str(raw.get("toolkit_slug", "")),
        alias=str(raw.get("alias", "")),
        provider_account_id=str(raw.get("provider_account_id", "")),
        display_name=str(raw.get("display_name", "")),
        status=str(raw.get("status", "")),
        expires_at=raw.get("expires_at"),
        credential_state="present" if raw.get("access_token") else "none",
    )


def _staged_read(row: StagedAction) -> StagedActionRead:
    try:
        payload = json.loads(row.payload_json or "{}")
    except ValueError:
        payload = {}
    return StagedActionRead(
        id=row.id,
        tool_name=row.tool_name,
        plugin_id=row.plugin_id,
        risk=row.risk,
        payload_sha256=row.payload_sha256,
        connection_id=row.connection_id,
        account_alias=row.account_alias,
        payload=payload if isinstance(payload, dict) else {},
        status=row.status,
        result_urn=row.result_urn,
        error=row.error,
        created_by_kind=row.created_by_kind,
        created_at=row.created_at,
        decided_at=row.decided_at,
    )


@router.get("/connections", response_model=list[ConnectionRead])
def list_connections(
    access: WorkspaceAccess = Depends(_resolve_access), db: Session = Depends(get_db)
) -> list[ConnectionRead]:
    require_scope(access, "connectors:manage")
    bridge_user = _bridge_user(access)
    try:
        bridge = get_bridge()
    except BridgeNotConfigured:
        raise HTTPException(503, "bridge_not_configured") from None
    try:
        raw = bridge.list_accounts(bridge_user)
    except BridgeError as exc:
        raise HTTPException(502 if exc.status >= 500 else exc.status, exc.code) from exc
    return [_connection_read(item) for item in raw]


@router.post("/connections/link", response_model=LinkStartRead)
def start_link(
    body: LinkStartRequest,
    access: WorkspaceAccess = Depends(_resolve_access),
    db: Session = Depends(get_db),
) -> LinkStartRead:
    require_scope(access, "connectors:manage")
    bridge_user = _bridge_user(access)
    settings = get_settings()
    # The provider must send the browser to the BROKER's callback: the broker
    # exchanges the code and then redirects to Open Brain's verifier with the
    # single-use session_uri.
    redirect_uri = f"{settings.mab_bridge_url.rstrip('/')}/oauth/callback"
    try:
        bridge = get_bridge()
        result = bridge.start_link(
            user_id=bridge_user,
            toolkit_slug=body.toolkit_slug,
            alias=body.alias,
            redirect_uri=redirect_uri,
        )
    except BridgeNotConfigured:
        raise HTTPException(503, "bridge_not_configured") from None
    except BridgeError as exc:
        raise HTTPException(502, exc.code) from exc
    return LinkStartRead(
        authorization_url=str(result.get("authorization_url", "")),
        session_uri=str(result.get("session_uri", "")),
    )


@router.get("/connections/app-config")
def app_config(
    access: WorkspaceAccess = Depends(_resolve_access),
    db: Session = Depends(get_db),
) -> dict:
    """Where the provider must send the browser back after authorization."""
    settings = get_settings()
    return {"redirect_uri": f"{settings.mab_bridge_url.rstrip('/')}/oauth/callback"}


@router.put("/connections/app-credentials")
def set_app_credentials(
    body: AppCredentialsUpdate,
    access: WorkspaceAccess = Depends(_resolve_access),
    db: Session = Depends(get_db),
) -> dict:
    """Save a user-supplied developer app (Composio-style own credentials).

    The broker keeps one app per toolkit for every workspace on the deployment,
    so only the deployment operator may replace it.
    """
    require_scope(access, "admin")
    require_deployment_operator(
        access, "Only the deployment operator can set shared app credentials"
    )
    try:
        bridge = get_bridge()
        result = bridge.set_app_credentials(
            toolkit_slug=body.toolkit_slug,
            client_id=body.client_id,
            client_secret=body.client_secret,
            environment=body.environment,
            scopes=body.scopes,
        )
    except BridgeNotConfigured:
        raise HTTPException(503, "bridge_not_configured") from None
    except BridgeError as exc:
        if exc.status == 404:
            raise HTTPException(404, "not_found") from None
        raise HTTPException(502, exc.code) from exc
    return {
        "toolkit_slug": str(result.get("toolkit_slug", body.toolkit_slug)),
        "client_id": str(result.get("client_id", body.client_id)),
        "environment": str(result.get("environment", body.environment)),
        "scopes": result.get("scopes", body.scopes),
        "saved": True,
    }


@router.patch("/connections/{account_id}")
def rename_connection(
    account_id: str,
    body: AliasUpdate,
    access: WorkspaceAccess = Depends(_resolve_access),
    db: Session = Depends(get_db),
) -> dict:
    require_scope(access, "connectors:manage")
    bridge_user = _bridge_user(access)
    try:
        bridge = get_bridge()
        accounts = bridge.list_accounts(bridge_user)
    except BridgeNotConfigured:
        raise HTTPException(503, "bridge_not_configured") from None
    except BridgeError as exc:
        raise HTTPException(502 if exc.status >= 500 else exc.status, exc.code) from exc
    if not any(str(item.get("connected_account_id", "")) == account_id for item in accounts):
        raise HTTPException(404, "Connection not found")
    try:
        bridge.rename_alias(account_id, body.alias)
    except BridgeNotConfigured:
        raise HTTPException(503, "bridge_not_configured") from None
    except BridgeError as exc:
        if exc.status == 409:
            raise HTTPException(409, "alias_taken") from exc
        raise HTTPException(502, exc.code) from exc
    return {"connected_account_id": account_id, "alias": body.alias}


@router.post("/oauth/verify", response_model=VerifyRead)
def verify_link(
    body: VerifyRequest,
    access: WorkspaceAccess = Depends(_resolve_access),
    db: Session = Depends(get_db),
) -> VerifyRead:
    """Redeem the bridge's single-use session_uri as the signed-in caller."""
    require_scope(access, "connectors:manage")
    bridge_user = _bridge_user(access)
    try:
        bridge = get_bridge()
        result = bridge.complete_auth(session_uri=body.session_uri, user_id=bridge_user)
    except BridgeNotConfigured:
        raise HTTPException(503, "bridge_not_configured") from None
    except BridgeError as exc:
        if exc.status == 404:
            raise HTTPException(404, "not_found") from exc
        if exc.status == 400:
            raise HTTPException(400, exc.code) from exc
        raise HTTPException(502, exc.code) from exc
    return VerifyRead(
        connected_account_id=str(result.get("connected_account_id", "")),
        status=str(result.get("status", "")),
    )


@router.get("/staged-actions", response_model=list[StagedActionRead])
def list_staged(
    access: WorkspaceAccess = Depends(_resolve_access), db: Session = Depends(get_db)
) -> list[StagedActionRead]:
    require_scope(access, "reviews:write")
    query = select(StagedAction).where(StagedAction.workspace_id == access.workspace_id)
    if not access.can_administer:
        # Payloads are drafted outbound messages: a non-admin sees only the
        # rows they staged or that would run on a connection they own.
        kind, actor = actor_ref(access)
        owned = select(PluginConnection.id).where(
            PluginConnection.workspace_id == access.workspace_id,
            PluginConnection.user_id == connection_owner(access),
        )
        query = query.where(
            or_(
                and_(StagedAction.created_by_kind == kind, StagedAction.created_by_id == actor),
                and_(StagedAction.connection_id != "", StagedAction.connection_id.in_(owned)),
            )
        )
    rows = db.scalars(query.order_by(StagedAction.created_at.desc())).all()
    return [_staged_read(row) for row in rows]


@router.post("/staged-actions", response_model=StagedActionRead, status_code=201)
def stage_action(
    body: StagedActionCreate,
    access: WorkspaceAccess = Depends(_resolve_access),
    db: Session = Depends(get_db),
) -> StagedActionRead:
    require_scope(access, "reviews:write")
    resolved = _resolve_or_refuse(db, access.workspace_id, body.tool_name)
    if resolved.spec.risk == "read":
        raise HTTPException(400, "read_tools_are_not_staged")
    if resolved.spec.handler in {"http.request", "mcp.call_tool", "http.proxy"}:
        row = tool_runtime.stage_http_action(
            db,
            access,
            body.tool_name,
            body.connection_id or "",
            body.payload,
            resolved=resolved,
        )
        return _staged_read(row)
    connection_id = ""
    request_sha256 = ""
    account_alias = body.account_alias
    payload = body.payload
    if not body.account_alias:
        raise HTTPException(422, "account_alias_required")
    check_policy(db, access, resolved, body.payload, "stage")
    tool_runtime.enforce_tool_rate_limit(db, access, "stage")
    kind, actor = actor_ref(access)
    row = StagedAction(
        id=f"sta_{uuid4().hex}",
        workspace_id=access.workspace_id,
        tool_name=body.tool_name,
        plugin_id=resolved.manifest.id,
        risk=resolved.spec.risk,
        payload_sha256=payload_digest(body.payload),
        connection_id=connection_id,
        request_sha256=request_sha256,
        account_alias=account_alias,
        payload_json=json.dumps(payload, sort_keys=True),
        status="PENDING",
        created_by_kind=kind,
        created_by_id=actor,
    )
    db.add(row)
    db.add(
        tool_runtime._call_row(
            access,
            plugin_id=resolved.manifest.id,
            tool_name=body.tool_name,
            risk=resolved.spec.risk,
            connection_id=connection_id,
            staged_action_id=row.id,
            args=payload,
            status="staged",
            duration_ms=0,
        )
    )
    db.commit()
    db.refresh(row)
    return _staged_read(row)


@router.post("/staged-actions/{action_id}/approve", response_model=StagedActionRead)
def approve_action(
    action_id: str,
    body: StagedActionDecision | None = None,
    access: WorkspaceAccess = Depends(_resolve_access),
    db: Session = Depends(get_db),
) -> StagedActionRead:
    require_scope(access, "reviews:write")
    row = db.get(StagedAction, action_id)
    if row is None or row.workspace_id != access.workspace_id:
        raise HTTPException(404, "not_found")
    if row.status != "PENDING":
        raise HTTPException(409, "already_decided")
    # The registry decides, not the row: a plugin switched off since staging,
    # or a tool whose risk class changed, is checked again at approval.
    try:
        resolved = resolve_tool(db, access.workspace_id, row.tool_name)
    except ToolUnavailable as exc:
        if row.plugin_id.startswith("mcp-"):
            raise HTTPException(409, "tool_changed_since_staging") from None
        if exc.code == "tool_not_registered":
            raise HTTPException(400, "tool_not_staged") from None
        raise HTTPException(409, exc.code) from None
    payload = json.loads(row.payload_json or "{}")
    staged_digest = payload_digest(payload)
    if resolved.spec.handler in {"http.request", "mcp.call_tool", "http.proxy"}:
        if resolved.spec.risk == "read":
            raise HTTPException(409, "tool_not_staged")
        if body is not None and body.payload_sha256 and body.payload_sha256 != staged_digest:
            raise HTTPException(409, "payload_changed")
        connection = db.scalar(
            select(PluginConnection).where(
                PluginConnection.id == row.connection_id,
                PluginConnection.workspace_id == access.workspace_id,
                PluginConnection.plugin_id == resolved.manifest.id,
                PluginConnection.status == "active",
            )
        )
        if connection is None:
            raise HTTPException(404, "connection_not_found")
        if connection_owner(access) != connection.user_id:
            raise HTTPException(403, "connection_owner_must_approve")
        if resolved.spec.risk in ADMIN_RISKS and not access.can_administer:
            raise HTTPException(
                403, f"Only an owner or admin can approve {resolved.spec.risk} actions"
            )
        if staged_digest != row.payload_sha256:
            raise HTTPException(409, "payload_changed")
        if not tool_runtime.granted_scopes(connection, resolved.spec, resolved.manifest):
            raise HTTPException(409, "scope_not_granted")
        try:
            approval_args, rendered_digest = tool_runtime.approval_values(
                resolved.spec, resolved.manifest, payload
            )
        except tool_runtime.ToolDefinitionChanged:
            raise HTTPException(409, "tool_changed_since_staging") from None
        except tool_runtime.ToolArgumentError:
            raise HTTPException(409, "tool_changed") from None
        if rendered_digest != row.request_sha256:
            error = (
                "tool_changed_since_staging"
                if resolved.spec.handler == "mcp.call_tool"
                else "tool_changed"
            )
            raise HTTPException(409, error)
        check_policy(
            db,
            access,
            resolved,
            approval_args,
            "approve",
            connection_id=connection.id,
            staged_action_id=row.id,
        )
        token = None
        if resolved.manifest.mcp_auth_type != "none":
            try:
                token = vault.access_token(
                    db,
                    connection,
                    refresher=oauth_refresher(db, connection.workspace_id, resolved.manifest),
                )
            except vault.CredentialUnavailable as exc:
                status = "needs_reconnect" if connection.status == "needs_reconnect" else "expired"
                raise HTTPException(
                    409,
                    f"{str(exc)}; {tool_runtime.connection_action_detail(resolved.manifest.id, status)}",
                ) from None

        claimed = db.execute(
            update(StagedAction)
            .where(StagedAction.id == action_id, StagedAction.status == "PENDING")
            .values(status="EXECUTING")
        )
        db.commit()
        if claimed.rowcount != 1:
            raise HTTPException(409, "already_decided")
        started = time.monotonic()
        call_status = "ok"
        call_error = ""
        http_status = None
        try:
            if resolved.spec.handler == "http.request":
                rendered = tool_runtime.render(resolved.spec, approval_args)
                response = tool_runtime._send(rendered, token or "", resolved.manifest.hosts)
                http_status = response.status_code
                successful = 200 <= response.status_code < 300
                if successful and isinstance(response.json_or_none, dict):
                    result_id = response.json_or_none.get("id")
                    row.result_urn = result_id if isinstance(result_id, str) else ""
            elif resolved.spec.handler == "mcp.call_tool":
                result = tool_runtime.mcp_client.call_tool(
                    resolved.manifest.mcp_url,
                    token=token,
                    allowed_hosts=resolved.manifest.hosts,
                    name=resolved.spec.remote_name,
                    arguments=approval_args,
                )
                successful = not bool(result.get("isError"))
                if not successful:
                    call_status = "provider_error"
                    call_error = "provider_error"
            elif resolved.spec.handler == "http.proxy":
                proxy = tool_runtime.proxy_request(resolved.spec, resolved.manifest, approval_args)
                response = tool_runtime._proxy_send(proxy, token, resolved.manifest)
                http_status = response.status_code
                successful = 200 <= response.status_code < 300
            else:
                raise HTTPException(409, "tool_not_staged")
            if not successful:
                row.status = "FAILED"
                if call_status == "ok":
                    call_status = "error"
                    call_error = f"provider_error:{http_status}"
                row.error = call_error
            else:
                row.status = "EXECUTED"
        except egress.EgressFailed as exc:
            row.status = "FAILED"
            row.error = exc.code
            call_status = "error"
            call_error = exc.code
        except (egress.EgressUnknown, egress.EgressRefused) as exc:
            if isinstance(exc, egress.EgressRefused) and exc.code == "host_not_allowed":
                row.status = "FAILED"
                row.error = exc.code
                call_status = "error"
                call_error = exc.code
            else:
                row.status = "UNKNOWN"
                row.error = "outcome_unknown"
                call_status = "unknown"
                call_error = "outcome_unknown"
        except tool_runtime.mcp_client.McpError as exc:
            row.status = "FAILED"
            call_status = "error" if exc.code == "unauthorized" else "provider_error"
            call_error = exc.code
            if exc.code == "unauthorized":
                vault.mark_needs_reconnect(connection)
                call_error = tool_runtime.connection_action_detail(
                    resolved.manifest.id, "needs_reconnect"
                )
            row.error = call_error
            http_status = exc.status_code
        kind, actor = actor_ref(access)
        row.decided_by_kind = kind
        row.decided_by_id = actor
        row.decided_at = datetime.now(UTC).replace(tzinfo=None)
        tool_runtime.record_tool_call(
            db,
            tool_runtime._call_row(
                access,
                plugin_id=resolved.manifest.id,
                tool_name=row.tool_name,
                risk=resolved.spec.risk,
                connection_id=connection.id,
                staged_action_id=row.id,
                args=approval_args,
                status=call_status,
                http_status=http_status,
                error=call_error,
                duration_ms=int((time.monotonic() - started) * 1000),
            ),
        )
        db.commit()
        db.refresh(row)
        return _staged_read(row)

    if resolved.spec.risk == "read" or resolved.spec.handler != "bridge.call_tool":
        raise HTTPException(409, "tool_not_staged")
    if resolved.spec.risk in ADMIN_RISKS and not access.can_administer:
        raise HTTPException(403, f"Only an owner or admin can approve {resolved.spec.risk} actions")
    if body is not None and body.payload_sha256 and body.payload_sha256 != staged_digest:
        raise HTTPException(409, "payload_changed")
    check_policy(
        db,
        access,
        resolved,
        payload,
        "approve",
        staged_action_id=row.id,
    )
    bridge_user = _bridge_user(access)
    # Exactly-once: only one caller can move PENDING -> EXECUTING.
    claimed = db.execute(
        update(StagedAction)
        .where(StagedAction.id == action_id, StagedAction.status == "PENDING")
        .values(status="EXECUTING")
    )
    db.commit()
    if claimed.rowcount != 1:
        raise HTTPException(409, "already_decided")
    try:
        bridge = get_bridge()
        result = bridge.call_tool(
            user_id=bridge_user,
            pinned_aliases=[row.account_alias],
            tool_name=row.tool_name,
            arguments={**json.loads(row.payload_json or "{}"), "account": row.account_alias},
        )
        urn = _extract_urn(result)
        row.status = "EXECUTED"
        row.result_urn = urn
    except BridgeNotConfigured:
        row.status = "PENDING"
        db.commit()
        raise HTTPException(503, "bridge_not_configured") from None
    except BridgeError as exc:
        row.status = "FAILED"
        row.error = exc.code
    kind, actor = actor_ref(access)
    row.decided_by_kind = kind
    row.decided_by_id = actor
    row.decided_at = datetime.now(UTC).replace(tzinfo=None)
    db.commit()
    db.refresh(row)
    return _staged_read(row)


@router.post("/staged-actions/{action_id}/reject", response_model=StagedActionRead)
def reject_action(
    action_id: str,
    access: WorkspaceAccess = Depends(_resolve_access),
    db: Session = Depends(get_db),
) -> StagedActionRead:
    require_scope(access, "reviews:write")
    row = db.get(StagedAction, action_id)
    if row is None or row.workspace_id != access.workspace_id:
        raise HTTPException(404, "not_found")
    claimed = db.execute(
        update(StagedAction)
        .where(StagedAction.id == action_id, StagedAction.status == "PENDING")
        .values(status="REJECTED")
    )
    db.commit()
    if claimed.rowcount != 1:
        raise HTTPException(409, "already_decided")
    kind, actor = actor_ref(access)
    row.decided_by_kind = kind
    row.decided_by_id = actor
    row.decided_at = datetime.now(UTC).replace(tzinfo=None)
    db.commit()
    db.refresh(row)
    return _staged_read(row)


def _resolve_or_refuse(db: Session, workspace_id: str, tool_name: str) -> ResolvedTool:
    try:
        return resolve_tool(db, workspace_id, tool_name)
    except ToolUnavailable as exc:
        if exc.code == "tool_not_registered":
            raise HTTPException(400, "tool_not_staged") from None
        raise HTTPException(409, exc.code) from None


def _extract_urn(result: dict) -> str:
    content = (
        result.get("result", {}).get("content") if isinstance(result.get("result"), dict) else None
    )
    if isinstance(content, list) and content and isinstance(content[0], dict):
        try:
            payload = json.loads(str(content[0].get("text", "{}")))
        except ValueError:
            return ""
        if isinstance(payload, dict):
            for key in ("result_urn", "id", "urn"):
                value = payload.get(key)
                if isinstance(value, str) and value:
                    return value
            data = payload.get("data")
            if isinstance(data, dict):
                value = data.get("id")
                if isinstance(value, str):
                    return value
    return ""
