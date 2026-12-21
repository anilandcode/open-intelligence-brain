"""Rendering, execution and audit logging for declared HTTP tools."""

from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

from fastapi import HTTPException
from jsonschema import Draft202012Validator, FormatChecker
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from ..access import WorkspaceAccess, actor_ref, require_scope
from ..connections import StagedAction
from ..credentials import api_credential_is_active
from ..models import ApiCredential, new_id
from ..schemas import SourceCreate
from ..services import create_source_with_proposals
from . import builders, egress, vault
from .manifest import ToolSpec
from .models import PluginConnection, ToolCall, ToolGrant
from .registry import (
    ToolUnavailable,
    enabled_services,
    get_manifest,
    load_manifests,
    plugin_row,
    resolve_tool,
)
from .runtime import connection_owner, oauth_refresher, payload_digest


class ToolArgumentError(ValueError):
    """An argument cannot be safely used by a tool."""


@dataclass(frozen=True)
class RenderedRequest:
    method: str
    url: str
    params: dict[str, str]
    body: dict | bytes | None
    content_type: str = ""


def _canonical(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def render(spec: ToolSpec, args: dict) -> RenderedRequest:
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
            PluginConnection.status == "active",
        )
    )
    if connection is None or not _connection_is_usable(db, access, connection, tool_name):
        raise HTTPException(404, "connection_not_found")
    return connection


def _tool_item(
    db: Session,
    access: WorkspaceAccess,
    manifest_id: str,
    spec: ToolSpec,
    *,
    include_schema: bool,
) -> dict | None:
    manifest = get_manifest(manifest_id)
    if manifest is None:
        return None
    service = manifest.service(spec.service)
    if (
        spec.handler != "http.request"
        or service is None
        or spec.service not in enabled_services(plugin_row(db, access.workspace_id, manifest_id))
    ):
        return None
    connections = db.scalars(
        select(PluginConnection)
        .where(
            PluginConnection.workspace_id == access.workspace_id,
            PluginConnection.plugin_id == manifest_id,
            PluginConnection.status == "active",
        )
        .order_by(PluginConnection.alias, PluginConnection.id)
    ).all()
    usable = [
        {"id": row.id, "alias": row.alias, "account_label": row.account_label}
        for row in connections
        if _connection_is_usable(db, access, row, spec.name)
    ]
    if not usable:
        return None
    item = {
        "name": spec.name,
        "description": spec.description,
        "plugin_id": manifest_id,
        "service": spec.service,
        "risk": spec.risk,
        "needs_approval": spec.risk != "read",
        "connections": usable,
    }
    if include_schema:
        item["input_schema"] = spec.input_schema
    return item


def list_available_tools(
    db: Session, access: WorkspaceAccess, *, query: str = "", plugin: str = ""
) -> list[dict]:
    terms = query.casefold().split()
    matched: list[tuple[tuple[int, int, str], dict]] = []
    for manifest in load_manifests().values():
        if plugin and manifest.id.casefold() != plugin.casefold():
            continue
        services = {service.id: service for service in manifest.services}
        for spec in manifest.tools:
            if spec.handler != "http.request" or spec.service not in services:
                continue
            item = _tool_item(db, access, manifest.id, spec, include_schema=False)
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


def available_tool_schema(db: Session, access: WorkspaceAccess, tool_name: str) -> dict:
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
        select(PluginConnection).where(
            PluginConnection.id == connection_id,
            PluginConnection.workspace_id == access.workspace_id,
            PluginConnection.status == "active",
        )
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
    manifest = get_manifest(connection.plugin_id)
    specs = {spec.name: spec for spec in manifest.tools} if manifest else {}
    for tool_name in dict.fromkeys(tool_names):
        spec = specs.get(tool_name)
        if spec is None or spec.handler != "http.request":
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
    if spec.handler != "http.request" or spec.risk == "read":
        raise HTTPException(400, "read_tools_are_not_staged")
    if not connection_id:
        raise HTTPException(422, "connection_id_required")
    connection = usable_connection(db, access, manifest.id, connection_id, tool_name)
    if not granted_scopes(connection, spec, manifest):
        raise HTTPException(409, "scope_not_granted")
    try:
        rendered = render(spec, payload)
    except ToolArgumentError as exc:
        raise HTTPException(422, str(exc)) from None
    kind, actor = actor_ref(access)
    row = StagedAction(
        id=new_id("sta"),
        workspace_id=access.workspace_id,
        tool_name=tool_name,
        plugin_id=manifest.id,
        risk=spec.risk,
        payload_sha256=payload_digest(payload),
        connection_id=connection.id,
        request_sha256=request_digest(rendered),
        account_alias=connection.alias,
        payload_json=json.dumps(payload, sort_keys=True),
        status="PENDING",
        created_by_kind=kind,
        created_by_id=actor,
    )
    db.add(row)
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
    if spec.handler != "http.request" or spec.risk != "read":
        raise HTTPException(409, "stage_required")
    connection = usable_connection(db, access, manifest.id, connection_id, tool_name)
    service = manifest.service(spec.service)
    if service is None or not set(service.scopes).issubset(
        set(json.loads(connection.scopes or "[]"))
    ):
        raise HTTPException(409, "scope_not_granted")
    try:
        rendered = render(spec, args)
    except ToolArgumentError as exc:
        raise HTTPException(422, str(exc)) from None
    if capture:
        require_scope(access, "sources:write")
    try:
        token = vault.access_token(db, connection, refresher=oauth_refresher(manifest))
    except vault.CredentialUnavailable as exc:
        raise HTTPException(409, str(exc)) from None

    started = time.monotonic()
    try:
        response = _send(rendered, token, manifest.hosts)
    except egress.EgressFailed as exc:
        db.add(
            _call_row(
                access,
                plugin_id=manifest.id,
                tool_name=tool_name,
                risk=spec.risk,
                connection_id=connection.id,
                args=args,
                status="error",
                duration_ms=int((time.monotonic() - started) * 1000),
                error=exc.code,
            )
        )
        db.commit()
        raise HTTPException(502, exc.code) from None
    except (egress.EgressUnknown, egress.EgressRefused) as exc:
        code = exc.code
        db.add(
            _call_row(
                access,
                plugin_id=manifest.id,
                tool_name=tool_name,
                risk=spec.risk,
                connection_id=connection.id,
                args=args,
                status="unknown" if isinstance(exc, egress.EgressUnknown) else "error",
                duration_ms=int((time.monotonic() - started) * 1000),
                error=code,
            )
        )
        db.commit()
        raise HTTPException(502, code) from None

    duration = int((time.monotonic() - started) * 1000)
    if response.status_code >= 400 or 300 <= response.status_code < 400:
        db.add(
            _call_row(
                access,
                plugin_id=manifest.id,
                tool_name=tool_name,
                risk=spec.risk,
                connection_id=connection.id,
                args=args,
                status="error",
                duration_ms=duration,
                http_status=response.status_code,
                error=f"provider_error:{response.status_code}",
            )
        )
        db.commit()
        raise HTTPException(502, f"provider_error:{response.status_code}")

    shaped = builders.RESULTS[spec.request.result](response.json_or_none or {})
    serialized = json.dumps(shaped, ensure_ascii=False, sort_keys=True, indent=2)
    truncated = len(serialized) > 100_000
    if truncated:
        shaped = {"preview": serialized[:100_000]}
    db.add(
        _call_row(
            access,
            plugin_id=manifest.id,
            tool_name=tool_name,
            risk=spec.risk,
            connection_id=connection.id,
            args=args,
            status="ok",
            duration_ms=duration,
            http_status=response.status_code,
        )
    )
    source_id = None
    if capture:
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
