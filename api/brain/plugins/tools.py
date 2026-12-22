"""Rendering, execution and audit logging for declared HTTP tools."""

from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from math import ceil
from typing import Any
from urllib.parse import quote, urlencode, urlsplit

from fastapi import HTTPException
from jsonschema import Draft202012Validator, FormatChecker
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from ..access import WorkspaceAccess, actor_ref, require_scope
from ..config import get_settings
from ..connections import StagedAction
from ..credentials import api_credential_is_active
from ..models import ApiCredential, new_id
from ..schemas import SourceCreate
from ..services import create_source_with_proposals
from . import builders, egress, mcp_client, screening, vault
from .manifest import PluginManifest, ToolSpec
from .models import PluginConnection, ToolCall, ToolGrant
from .policies import check_policy
from .registry import (
    ResolvedTool,
    ToolUnavailable,
    enabled_services,
    manifest_catalog,
    manifest_for,
    plugin_row,
    resolve_tool,
)
from .runtime import connection_owner, oauth_refresher, payload_digest


class ToolArgumentError(ValueError):
    """An argument cannot be safely used by a tool."""


class ToolDefinitionChanged(ToolArgumentError):
    pass


def connectors_url(plugin_id: str) -> str:
    public = get_settings().public_base_url.rstrip("/")
    return f"{public}/#/console/connectors?plugin={quote(plugin_id, safe='')}"


def connection_action_detail(plugin_id: str, status: str) -> str:
    return f"{status}; open Connectors to connect or reconnect: {connectors_url(plugin_id)}"


@dataclass(frozen=True)
class RenderedRequest:
    method: str
    url: str
    params: dict[str, str]
    body: dict | bytes | None
    content_type: str = ""


def _canonical(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def validate_arguments(spec: ToolSpec, args: dict) -> dict:
    if not isinstance(args, dict):
        raise ToolArgumentError("arguments: must be an object")
    errors = list(
        Draft202012Validator(spec.input_schema, format_checker=FormatChecker()).iter_errors(args)
    )
    if errors:
        error = errors[0]
        path = ".".join(str(part) for part in error.absolute_path) or "arguments"
        message = {
            "required": "is required",
            "additionalProperties": "contains an unsupported property",
            "type": f"must be {error.validator_value}",
            "minLength": "is shorter than allowed",
            "maxLength": "is longer than allowed",
            "pattern": "does not match the required pattern",
            "minimum": "is below the allowed minimum",
            "maximum": "is above the allowed maximum",
            "minItems": "has fewer items than allowed",
            "maxItems": "has more items than allowed",
            "format": "does not match the required format",
        }.get(error.validator, "does not satisfy a schema constraint")
        raise ToolArgumentError(f"{path}: {message}")
    return args


def render(spec: ToolSpec, args: dict) -> RenderedRequest:
    validate_arguments(spec, args)
    request = spec.request
    if spec.handler != "http.request" or request is None:
        raise ToolArgumentError("tool does not declare an HTTP request")

    def encode_path_value(match: re.Match[str]) -> str:
        name = match.group(1)
        value = args.get(name)
        if value is None:
            raise ToolArgumentError(f"{name}: is required")
        return quote(str(value), safe="")

    url = re.sub(r"\{([A-Za-z_][A-Za-z0-9_]*)\}", encode_path_value, request.url)
    params = dict(request.fixed_query)
    for name, argument in request.query.items():
        if argument in args:
            value = args[argument]
            params[name] = str(value).lower() if isinstance(value, bool) else str(value)

    body: dict | bytes | None = None
    content_type = ""
    if request.body == "json":
        body = {name: args[name] for name in request.body_args if name in args}
        content_type = "application/json"
    elif request.body == "builder":
        try:
            content_type, body = builders.BUILDERS[request.builder](args)
        except builders.ToolArgumentError as exc:
            raise ToolArgumentError(str(exc)) from None
        if isinstance(body, dict):
            content_type = "application/json"
    return RenderedRequest(request.method, url, params, body, content_type)


def proxy_request(spec: ToolSpec, manifest: PluginManifest, args: dict) -> dict:
    validate_arguments(spec, args)
    proxy = manifest.proxy
    if proxy is None or spec.handler != "http.proxy":
        raise ToolArgumentError("tool does not declare a proxy")
    method = str(args.get("method", "")).upper()
    allowed_methods = proxy.read_methods if spec.risk == "read" else proxy.write_methods
    if method not in allowed_methods:
        raise ToolArgumentError("method is not allowed for this tool")
    url = args.get("url")
    if not isinstance(url, str) or len(url) > 2000:
        raise ToolArgumentError("url: must be a short https URL")
    parsed = urlsplit(url)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.hostname not in proxy.hosts
        or parsed.netloc != parsed.hostname
        or parsed.query
        or parsed.fragment
    ):
        raise ToolArgumentError("url: host or URL form is not allowed")
    query = args.get("query") or {}
    if (
        not isinstance(query, dict)
        or len(query) > 30
        or any(
            not isinstance(key, str) or not isinstance(value, str) for key, value in query.items()
        )
    ):
        raise ToolArgumentError("query: must contain at most 30 string parameters")
    body = args.get("json")
    if body is not None and not isinstance(body, dict):
        raise ToolArgumentError("json: must be an object or null")
    if method == "GET" and body is not None:
        raise ToolArgumentError("GET requests cannot include a JSON body")
    return {
        "method": method,
        "url": url,
        "query": dict(sorted(query.items())),
        "json": body,
    }


def _stage_values(spec: ToolSpec, manifest: PluginManifest, payload: dict) -> tuple[dict, str]:
    if spec.handler == "http.request":
        rendered = render(spec, payload)
        return payload, request_digest(rendered)
    if spec.handler == "mcp.call_tool":
        arguments = validate_arguments(spec, payload)
        request = _mcp_stage_request(spec, manifest, arguments)
    elif spec.handler == "http.proxy":
        request = proxy_request(spec, manifest, payload)
    else:
        raise ToolArgumentError("tool cannot be staged")
    return request, hashlib.sha256(_canonical(request)).hexdigest()


def _mcp_stage_request(spec: ToolSpec, manifest: PluginManifest, arguments: dict) -> dict:
    return {
        "server_id": manifest.mcp_server_id,
        "url": manifest.mcp_url,
        "remote_name": spec.remote_name,
        "arguments": arguments,
        "definition_sha256": spec.definition_sha256,
    }


def approval_values(spec: ToolSpec, manifest: PluginManifest, payload: dict) -> tuple[dict, str]:
    if spec.handler == "http.request":
        return payload, request_digest(render(spec, payload))
    if spec.handler == "mcp.call_tool":
        if (
            not isinstance(payload, dict)
            or payload.get("server_id") != manifest.mcp_server_id
            or payload.get("url") != manifest.mcp_url
            or payload.get("remote_name") != spec.remote_name
            or payload.get("definition_sha256") != spec.definition_sha256
            or not isinstance(payload.get("arguments"), dict)
        ):
            raise ToolDefinitionChanged("tool definition changed since staging")
        arguments = validate_arguments(spec, payload["arguments"])
        request = _mcp_stage_request(spec, manifest, arguments)
        return arguments, hashlib.sha256(_canonical(request)).hexdigest()
    if spec.handler == "http.proxy":
        request = proxy_request(spec, manifest, payload)
        return request, hashlib.sha256(_canonical(request)).hexdigest()
    raise ToolArgumentError("tool cannot be approved here")


def request_digest(rendered: RenderedRequest) -> str:
    body = (
        {"sha256": hashlib.sha256(rendered.body).hexdigest()}
        if isinstance(rendered.body, bytes)
        else rendered.body
    )
    canonical = {
        "method": rendered.method,
        "url": rendered.url,
        "params": dict(sorted(rendered.params.items())),
        "body": body,
    }
    return hashlib.sha256(_canonical(canonical)).hexdigest()


def _args_digest(args: dict) -> str:
    return hashlib.sha256(_canonical(args)).hexdigest()


def enforce_tool_rate_limit(db: Session, access: WorkspaceAccess, action: str) -> None:
    settings = get_settings()
    if action == "read":
        limit = settings.tool_reads_per_minute
        window = timedelta(minutes=1)
        conditions = [ToolCall.risk == "read"]
    elif action == "stage":
        limit = settings.tool_stages_per_hour
        window = timedelta(hours=1)
        conditions = [ToolCall.status == "staged", ToolCall.risk != "read"]
    else:
        raise ValueError(f"unknown tool rate-limit action: {action}")

    now = datetime.now(UTC)
    query_conditions = [
        ToolCall.workspace_id == access.workspace_id,
        ToolCall.user_id == connection_owner(access),
        ToolCall.created_at >= now - window,
        *conditions,
    ]
    count = db.scalar(select(func.count(ToolCall.id)).where(*query_conditions)) or 0
    if count < limit:
        return
    oldest = db.scalar(select(func.min(ToolCall.created_at)).where(*query_conditions))
    if oldest is None:
        retry_after = ceil(window.total_seconds())
    else:
        if oldest.tzinfo is None:
            oldest = oldest.replace(tzinfo=UTC)
        retry_after = max(1, ceil((oldest + window - now).total_seconds()))
    raise HTTPException(
        status_code=429,
        detail="tool_rate_limited",
        headers={"Retry-After": str(retry_after)},
    )


def _call_row(
    access: WorkspaceAccess,
    *,
    plugin_id: str,
    tool_name: str,
    risk: str,
    connection_id: str,
    args: dict,
    status: str,
    duration_ms: int,
    staged_action_id: str = "",
    http_status: int | None = None,
    error: str = "",
    screening_flags: list[str] | None = None,
) -> ToolCall:
    return ToolCall(
        id=new_id("tcl"),
        workspace_id=access.workspace_id,
        user_id=connection_owner(access),
        actor_kind=access.actor_kind,
        actor_id=access.actor_id or "",
        plugin_id=plugin_id,
        tool_name=tool_name,
        risk=risk,
        connection_id=connection_id,
        staged_action_id=staged_action_id,
        args_sha256=_args_digest(args),
        arg_names=json.dumps(sorted(args)),
        screening_flags=json.dumps(screening_flags) if screening_flags else None,
        status=status,
        http_status=http_status,
        error=error[:64],
        duration_ms=max(0, duration_ms),
    )


def _send(rendered: RenderedRequest, token: str, hosts: tuple[str, ...]) -> egress.EgressResponse:
    kwargs: dict[str, Any] = {
        "token": token,
        "allowed_hosts": hosts,
        "params": rendered.params or None,
    }
    if isinstance(rendered.body, bytes):
        kwargs["content"] = rendered.body
        kwargs["headers"] = {"Content-Type": rendered.content_type}
    elif isinstance(rendered.body, dict):
        kwargs["json"] = rendered.body
    return egress.send(rendered.method, rendered.url, **kwargs)


def _proxy_send(request: dict, token: str | None, manifest: PluginManifest) -> egress.RawResponse:
    if manifest.proxy is None:
        raise egress.EgressRefused("host_not_allowed")
    url = request["url"]
    if request["query"]:
        url += "?" + urlencode(request["query"])
    body = request["json"]
    return egress.send_raw(
        request["method"],
        url,
        token=token,
        allowed_hosts=manifest.proxy.hosts,
        headers={"Content-Type": "application/json"} if body is not None else None,
        content=_canonical(body) if body is not None else None,
    )


def _proxy_result(response: egress.RawResponse) -> tuple[Any, bool]:
    try:
        data = json.loads(response.body) if response.body else None
    except (ValueError, UnicodeDecodeError):
        data = {"text": response.body.decode("utf-8", errors="replace")[:20_000]}
    encoded = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    if len(encoded.encode()) > 100_000:
        return {"preview": encoded[:100_000]}, True
    return data, False


def _record_failure(
    db: Session,
    access: WorkspaceAccess,
    spec: ToolSpec,
    manifest: PluginManifest,
    connection: PluginConnection,
    args: dict,
    *,
    status: str,
    started: float,
    error: str,
    http_status: int | None = None,
) -> None:
    db.add(
        _call_row(
            access,
            plugin_id=manifest.id,
            tool_name=spec.name,
            risk=spec.risk,
            connection_id=connection.id,
            args=args,
            status=status,
            duration_ms=int((time.monotonic() - started) * 1000),
            http_status=http_status,
            error=error,
        )
    )
    db.commit()


def _connection_is_usable(
    db: Session, access: WorkspaceAccess, connection: PluginConnection, tool_name: str
) -> bool:
    if connection.user_id == connection_owner(access):
        return True
    credential_id = access.credential_id
    if not credential_id or not api_credential_is_active(db, credential_id):
        return False
    credential = db.get(ApiCredential, credential_id)
    if credential is None or credential.workspace_id != access.workspace_id:
        return False
    return (
        db.scalar(
            select(ToolGrant.id).where(
                ToolGrant.workspace_id == access.workspace_id,
                ToolGrant.credential_id == credential_id,
                ToolGrant.connection_id == connection.id,
                ToolGrant.tool_name == tool_name,
                ToolGrant.revoked_at.is_(None),
            )
        )
        is not None
    )


def usable_connection(
    db: Session, access: WorkspaceAccess, manifest_id: str, connection_id: str, tool_name: str
) -> PluginConnection:
    connection = db.scalar(
        select(PluginConnection).where(
            PluginConnection.id == connection_id,
            PluginConnection.workspace_id == access.workspace_id,
            PluginConnection.plugin_id == manifest_id,
        )
    )
    if connection is None:
        raise HTTPException(409, connection_action_detail(manifest_id, "not_connected"))
    if not _connection_is_usable(db, access, connection, tool_name):
        raise HTTPException(404, "connection_not_found")
    if connection.status == "needs_reconnect":
        raise HTTPException(409, connection_action_detail(manifest_id, "needs_reconnect"))
    if connection.status != "active":
        raise HTTPException(409, connection_action_detail(manifest_id, "expired"))
    return connection


def connection_health(db: Session, connection: PluginConnection, manifest: PluginManifest) -> str:
    if connection.status == "needs_reconnect":
        return "needs_reconnect"
    if connection.status != "active":
        return "expired"
    if manifest.mcp_auth_type == "none":
        return "connected"
    state, _ = vault.credential_state(db, connection)
    if state == "none":
        return "expired"
    if state == "expired" and not vault.stored_refresh_token(db, connection):
        return "expired"
    return "connected"


def _tool_item(
    db: Session,
    access: WorkspaceAccess,
    manifest_id: str,
    spec: ToolSpec,
    *,
    include_schema: bool,
    include_unconnected: bool = False,
) -> dict | None:
    manifest = manifest_for(db, access.workspace_id, manifest_id)
    if manifest is None:
        return None
    service = manifest.service(spec.service)
    if (
        spec.handler not in {"http.request", "mcp.call_tool", "http.proxy"}
        or service is None
        or spec.service not in enabled_services(plugin_row(db, access.workspace_id, manifest_id))
    ):
        return None
    policy = check_policy(
        db,
        access,
        ResolvedTool(manifest=manifest, spec=spec),
        {},
        "discover",
    )
    if policy.hidden:
        return None
    connections = db.scalars(
        select(PluginConnection)
        .where(
            PluginConnection.workspace_id == access.workspace_id,
            PluginConnection.plugin_id == manifest_id,
        )
        .order_by(PluginConnection.alias, PluginConnection.id)
    ).all()
    visible_connections = []
    for row in connections:
        if not _connection_is_usable(db, access, row, spec.name):
            continue
        health = connection_health(db, row, manifest)
        visible_connections.append(
            {
                "id": row.id,
                "alias": row.alias,
                "account_label": row.account_label,
                "health": health,
                "connect_url": None if health == "connected" else connectors_url(manifest_id),
            }
        )
    if not visible_connections and not include_unconnected:
        return None
    health_states = {row["health"] for row in visible_connections}
    if "connected" in health_states:
        connection_status = "connected"
    elif "needs_reconnect" in health_states:
        connection_status = "needs_reconnect"
    elif "expired" in health_states:
        connection_status = "expired"
    else:
        connection_status = "not_connected"
    item = {
        "name": spec.name,
        "description": spec.description,
        "plugin_id": manifest_id,
        "service": spec.service,
        "risk": spec.risk,
        "needs_approval": spec.risk != "read",
        "connections": visible_connections,
        "connection_status": connection_status,
        "connect_url": (None if connection_status == "connected" else connectors_url(manifest_id)),
        "policy_notes": policy.notes,
    }
    if include_schema:
        item["input_schema"] = spec.input_schema
    return item


def list_available_tools(
    db: Session,
    access: WorkspaceAccess,
    *,
    query: str = "",
    plugin: str = "",
    include_unconnected: bool = False,
) -> list[dict]:
    terms = query.casefold().split()
    matched: list[tuple[tuple[int, int, str], dict]] = []
    for manifest in manifest_catalog(db, access.workspace_id).values():
        if plugin and manifest.id.casefold() != plugin.casefold():
            continue
        services = {service.id: service for service in manifest.services}
        for spec in manifest.tools:
            if (
                spec.handler not in {"http.request", "mcp.call_tool", "http.proxy"}
                or spec.service not in services
            ):
                continue
            item = _tool_item(
                db,
                access,
                manifest.id,
                spec,
                include_schema=False,
                include_unconnected=include_unconnected,
            )
            if item is None:
                continue
            name = spec.name.casefold()
            description = spec.description.casefold()
            service_text = f"{spec.service} {services[spec.service].name}".casefold()
            if any(term not in f"{name} {description} {service_text}" for term in terms):
                continue
            name_hits = sum(term in name for term in terms)
            description_hits = sum(term in description for term in terms)
            matched.append(((-name_hits, -description_hits, name), item))
    matched.sort(key=lambda row: row[0])
    return [item for _, item in matched[:25]]


def available_tool_schema(
    db: Session,
    access: WorkspaceAccess,
    tool_name: str,
    *,
    include_unconnected: bool = False,
) -> dict:
    try:
        resolved = resolve_tool(db, access.workspace_id, tool_name)
    except ToolUnavailable:
        raise HTTPException(404, "tool_not_found") from None
    item = _tool_item(
        db,
        access,
        resolved.manifest.id,
        resolved.spec,
        include_schema=True,
        include_unconnected=include_unconnected,
    )
    if item is None:
        raise HTTPException(404, "tool_not_found")
    return item


def create_tool_grants(
    db: Session,
    access: WorkspaceAccess,
    credential_id: str,
    connection_id: str,
    tool_names: list[str],
) -> tuple[PluginConnection, ApiCredential, list[ToolGrant]]:
    if access.actor_kind != "user" or not access.actor_id:
        raise HTTPException(403, "only_a_person_can_grant")
    connection = db.scalar(
        select(PluginConnection)
        .where(
            PluginConnection.id == connection_id,
            PluginConnection.workspace_id == access.workspace_id,
            PluginConnection.status == "active",
        )
        .with_for_update()
    )
    if connection is None or connection.user_id != connection_owner(access):
        raise HTTPException(404, "connection_not_found")
    credential = db.get(ApiCredential, credential_id)
    if (
        credential is None
        or credential.workspace_id != access.workspace_id
        or not api_credential_is_active(db, credential_id)
    ):
        raise HTTPException(404, "credential_not_found")
    manifest = manifest_for(db, access.workspace_id, connection.plugin_id)
    specs = {spec.name: spec for spec in manifest.tools} if manifest else {}
    for tool_name in dict.fromkeys(tool_names):
        spec = specs.get(tool_name)
        if spec is None or spec.handler not in {"http.request", "mcp.call_tool", "http.proxy"}:
            raise HTTPException(422, f"unknown_tool:{tool_name}")

    grants: list[ToolGrant] = []
    for tool_name in dict.fromkeys(tool_names):
        grant = db.scalar(
            select(ToolGrant).where(
                ToolGrant.credential_id == credential_id,
                ToolGrant.connection_id == connection.id,
                ToolGrant.tool_name == tool_name,
            )
        )
        if grant is None:
            grant = ToolGrant(
                id=new_id("tgr"),
                workspace_id=access.workspace_id,
                credential_id=credential_id,
                connection_id=connection.id,
                tool_name=tool_name,
                granted_by=connection_owner(access),
            )
        else:
            grant.revoked_at = None
            grant.granted_by = connection_owner(access)
        db.add(grant)
        grants.append(grant)
    db.flush()
    return connection, credential, grants


def mark_tool_grant_revoked(grant: ToolGrant, revoked_at: datetime | None = None) -> bool:
    if grant.revoked_at is not None:
        return False
    grant.revoked_at = revoked_at or datetime.now(UTC)
    return True


def revoke_connection_tool_grants(
    db: Session,
    workspace_id: str,
    connection_id: str,
    revoked_at: datetime | None = None,
) -> int:
    grants = db.scalars(
        select(ToolGrant)
        .where(
            ToolGrant.workspace_id == workspace_id,
            ToolGrant.connection_id == connection_id,
            ToolGrant.revoked_at.is_(None),
        )
        .order_by(ToolGrant.id)
        .with_for_update()
    ).all()
    return sum(mark_tool_grant_revoked(grant, revoked_at) for grant in grants)


def owned_connection_ids(db: Session, access: WorkspaceAccess):
    return select(PluginConnection.id).where(
        PluginConnection.workspace_id == access.workspace_id,
        PluginConnection.user_id == connection_owner(access),
    )


def visible_tool_call_filter(db: Session, access: WorkspaceAccess):
    return or_(
        ToolCall.user_id == connection_owner(access),
        ToolCall.connection_id.in_(owned_connection_ids(db, access)),
    )


def stage_http_action(
    db: Session,
    access: WorkspaceAccess,
    tool_name: str,
    connection_id: str,
    payload: dict,
    *,
    resolved=None,
) -> StagedAction:
    require_scope(access, "reviews:write")
    if resolved is None:
        try:
            resolved = resolve_tool(db, access.workspace_id, tool_name)
        except ToolUnavailable as exc:
            raise HTTPException(409, exc.code) from None
    spec, manifest = resolved.spec, resolved.manifest
    if spec.handler not in {"http.request", "mcp.call_tool", "http.proxy"} or spec.risk == "read":
        raise HTTPException(400, "read_tools_are_not_staged")
    if not connection_id:
        raise HTTPException(422, "connection_id_required")
    connection = usable_connection(db, access, manifest.id, connection_id, tool_name)
    if not granted_scopes(connection, spec, manifest):
        raise HTTPException(409, "scope_not_granted")
    try:
        stored_payload, rendered_digest = _stage_values(spec, manifest, payload)
    except ToolArgumentError as exc:
        raise HTTPException(422, str(exc)) from None
    check_policy(
        db,
        access,
        resolved,
        payload,
        "stage",
        connection_id=connection.id,
    )
    enforce_tool_rate_limit(db, access, "stage")
    kind, actor = actor_ref(access)
    row = StagedAction(
        id=new_id("sta"),
        workspace_id=access.workspace_id,
        tool_name=tool_name,
        plugin_id=manifest.id,
        risk=spec.risk,
        payload_sha256=payload_digest(stored_payload),
        connection_id=connection.id,
        request_sha256=rendered_digest,
        account_alias=connection.alias,
        payload_json=json.dumps(stored_payload, ensure_ascii=False, sort_keys=True),
        status="PENDING",
        created_by_kind=kind,
        created_by_id=actor,
    )
    db.add(row)
    db.add(
        _call_row(
            access,
            plugin_id=manifest.id,
            tool_name=tool_name,
            risk=spec.risk,
            connection_id=connection.id,
            staged_action_id=row.id,
            args=payload,
            status="staged",
            duration_ms=0,
        )
    )
    db.commit()
    db.refresh(row)
    return row


def run_read(
    db: Session,
    access: WorkspaceAccess,
    tool_name: str,
    connection_id: str,
    args: dict,
    capture: bool = False,
) -> dict:
    try:
        resolved = resolve_tool(db, access.workspace_id, tool_name)
    except ToolUnavailable as exc:
        raise HTTPException(409, exc.code) from None
    spec, manifest = resolved.spec, resolved.manifest
    if spec.handler not in {"http.request", "mcp.call_tool", "http.proxy"} or spec.risk != "read":
        raise HTTPException(409, "stage_required")
    connection = usable_connection(db, access, manifest.id, connection_id, tool_name)
    service = manifest.service(spec.service)
    if service is None or not set(service.scopes).issubset(
        set(json.loads(connection.scopes or "[]"))
    ):
        raise HTTPException(409, "scope_not_granted")
    try:
        rendered = render(spec, args) if spec.handler == "http.request" else None
        proxy = proxy_request(spec, manifest, args) if spec.handler == "http.proxy" else None
        if spec.handler == "mcp.call_tool":
            validate_arguments(spec, args)
    except ToolArgumentError as exc:
        raise HTTPException(422, str(exc)) from None
    check_policy(db, access, resolved, args, "run", connection_id=connection.id)
    enforce_tool_rate_limit(db, access, "read")
    if capture:
        require_scope(access, "sources:write")
    token = None
    if manifest.mcp_auth_type != "none":
        try:
            token = vault.access_token(
                db, connection, refresher=oauth_refresher(db, connection.workspace_id, manifest)
            )
        except vault.CredentialUnavailable as exc:
            status = "needs_reconnect" if connection.status == "needs_reconnect" else "expired"
            raise HTTPException(
                409, f"{str(exc)}; {connection_action_detail(manifest.id, status)}"
            ) from None

    started = time.monotonic()
    try:
        if spec.handler == "http.request":
            response = _send(rendered, token or "", manifest.hosts)
            http_status = response.status_code
            if http_status >= 300:
                data = None
                truncated = False
            else:
                data = builders.RESULTS[spec.request.result](response.json_or_none or {})
                truncated = len(json.dumps(data, ensure_ascii=False)) > 100_000
                if truncated:
                    data = {"preview": json.dumps(data, ensure_ascii=False)[:100_000]}
        elif spec.handler == "mcp.call_tool":
            data = mcp_client.call_tool(
                manifest.mcp_url,
                token=token,
                allowed_hosts=manifest.hosts,
                name=spec.remote_name,
                arguments=args,
            )
            http_status = None
            truncated = False
        else:
            response = _proxy_send(proxy, token, manifest)
            http_status = response.status_code
            data, truncated = _proxy_result(response)
    except egress.EgressFailed as exc:
        _record_failure(
            db,
            access,
            spec,
            manifest,
            connection,
            args,
            status="error",
            started=started,
            error=exc.code,
        )
        raise HTTPException(502, exc.code) from None
    except egress.EgressUnknown as exc:
        _record_failure(
            db,
            access,
            spec,
            manifest,
            connection,
            args,
            status="unknown",
            started=started,
            error=exc.code,
        )
        raise HTTPException(502, exc.code) from None
    except egress.EgressRefused as exc:
        _record_failure(
            db,
            access,
            spec,
            manifest,
            connection,
            args,
            status="error",
            started=started,
            error=exc.code,
        )
        raise HTTPException(502, exc.code) from None
    except mcp_client.McpError as exc:
        status = "error" if exc.code == "unauthorized" else "provider_error"
        if exc.code == "unauthorized":
            vault.mark_needs_reconnect(connection)
        _record_failure(
            db,
            access,
            spec,
            manifest,
            connection,
            args,
            status=status,
            started=started,
            error=exc.code,
            http_status=exc.status_code,
        )
        if exc.code == "unauthorized":
            detail = connection_action_detail(manifest.id, "needs_reconnect")
            raise HTTPException(409, f"unauthorized; {detail}") from None
        raise HTTPException(502, exc.code) from None

    duration = int((time.monotonic() - started) * 1000)
    provider_error = spec.handler == "mcp.call_tool" and bool(data.get("isError"))
    if spec.handler != "mcp.call_tool" and http_status >= 300:
        _record_failure(
            db,
            access,
            spec,
            manifest,
            connection,
            args,
            status="error",
            started=started,
            error=f"provider_error:{http_status}",
            http_status=http_status,
        )
        raise HTTPException(502, f"provider_error:{http_status}")
    shaped = data
    serialized = json.dumps(shaped, ensure_ascii=False, sort_keys=True, indent=2)
    if len(serialized.encode()) > 100_000:
        shaped = {"preview": serialized[:100_000]}
        truncated = True
    shaped, screening_flags = screening.screen_value(shaped)
    db.add(
        _call_row(
            access,
            plugin_id=manifest.id,
            tool_name=tool_name,
            risk=spec.risk,
            connection_id=connection.id,
            args=args,
            status="provider_error" if provider_error else "ok",
            duration_ms=duration,
            http_status=http_status,
            error="provider_error" if provider_error else "",
            screening_flags=screening_flags,
        )
    )
    source_id = None
    if capture and not provider_error:
        content = json.dumps(shaped, ensure_ascii=False, sort_keys=True, indent=2)[:100_000]
        if len(content) < 20:
            content += " " * (20 - len(content))
        source = create_source_with_proposals(
            db,
            SourceCreate(
                title=f"{tool_name} result",
                kind="document",
                sensitivity="private",
                content=content,
            ),
            access.workspace_id,
            access,
            allow_auto_approval=False,
        )
        source_id = source.id
    else:
        db.commit()
    return {
        "tool": tool_name,
        "untrusted": True,
        "data": shaped,
        "truncated": truncated,
        "screening": {"flags": screening_flags},
        **({"source_id": source_id} if source_id else {}),
    }


def granted_scopes(connection: PluginConnection, spec: ToolSpec, manifest) -> bool:
    service = manifest.service(spec.service)
    return service is not None and set(service.scopes).issubset(
        set(json.loads(connection.scopes or "[]"))
    )


def record_tool_call(db: Session, row: ToolCall) -> None:
    db.add(row)
    db.flush()
