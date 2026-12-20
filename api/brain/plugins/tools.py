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
from sqlalchemy.orm import Session

from ..access import ReadScope, WorkspaceAccess, require_scope
from ..models import new_id
from ..schemas import SourceCreate
from ..services import create_source_with_proposals
from . import builders, egress, vault
from .manifest import ToolSpec
from .models import PluginConnection, ToolCall
from .registry import ToolUnavailable, resolve_tool
from .runtime import connection_owner, oauth_refresher, owned_connection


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
            "type": f"must be {error.validator}",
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
    try:
        rendered = render(spec, args)
    except ToolArgumentError as exc:
        raise HTTPException(422, str(exc)) from None
    connection = owned_connection(db, access, manifest.id, connection_id)
    if connection is None or connection.status != "active":
        raise HTTPException(404, "connection_not_found")
    service = manifest.service(spec.service)
    if service is None or not set(service.scopes).issubset(
        set(json.loads(connection.scopes or "[]"))
    ):
        raise HTTPException(409, "scope_not_granted")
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


def stage_connection(
    db: Session,
    access: WorkspaceAccess,
    manifest_id: str,
    connection_id: str,
) -> PluginConnection:
    from sqlalchemy import select

    row = db.scalar(
        select(PluginConnection).where(
            PluginConnection.id == connection_id,
            PluginConnection.workspace_id == access.workspace_id,
            PluginConnection.plugin_id == manifest_id,
        )
    )
    if row is None or row.status != "active":
        raise HTTPException(404, "connection_not_found")
    return row


def granted_scopes(connection: PluginConnection, spec: ToolSpec, manifest) -> bool:
    service = manifest.service(spec.service)
    return service is not None and set(service.scopes).issubset(
        set(json.loads(connection.scopes or "[]"))
    )


def record_tool_call(db: Session, row: ToolCall) -> None:
    db.add(row)
    db.flush()


def read_scope(access: WorkspaceAccess) -> ReadScope:
    return ReadScope.of(access)
