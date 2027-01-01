"""Workspace-scoped import and refresh operations for remote MCP servers."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime
from urllib.parse import urlsplit, urlunsplit

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..access import WorkspaceAccess
from ..models import new_id
from . import egress, mcp_client, screening, vault
from .models import McpServer, McpServerTool, Plugin, PluginConnection
from .registry import enabled_services, manifest_for, plugin_row
from .runtime import connection_owner, oauth_refresher

MAX_INPUT_SCHEMA_BYTES = 32 * 1024
MAX_DESCRIPTION_CHARS = 32 * 1024
_SAFE_HOST = re.compile(r"^[a-z0-9.-]+$")
_RESOURCE_METADATA = re.compile(r'resource_metadata\s*=\s*"?([^",\s]+)')


class McpPluginError(RuntimeError):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _https_url(value: str, *, max_length: int = 2048, allow_query: bool = False) -> tuple[str, str]:
    if len(value) > max_length:
        raise McpPluginError("url_too_long")
    try:
        parsed = urlsplit(value)
        host = (parsed.hostname or "").lower().rstrip(".")
        has_port = parsed.port is not None
    except ValueError:
        raise McpPluginError("invalid_url") from None
    if (
        parsed.scheme.lower() != "https"
        or not host
        or not _SAFE_HOST.fullmatch(host)
        or parsed.username is not None
        or parsed.password is not None
        or (parsed.query and not allow_query)
        or parsed.fragment
        or has_port
    ):
        raise McpPluginError("https_url_required")
    path = parsed.path or "/"
    return urlunsplit(("https", host, path, parsed.query if allow_query else "", "")), host


def _origin(url: str) -> str:
    parsed = urlsplit(url)
    return urlunsplit((parsed.scheme, parsed.netloc, "", "", ""))


def _canonical(value) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def _json_object(response: egress.RawResponse) -> dict:
    try:
        data = json.loads(response.body)
    except (ValueError, UnicodeDecodeError):
        raise McpPluginError("invalid_oauth_metadata") from None
    if not isinstance(data, dict):
        raise McpPluginError("invalid_oauth_metadata")
    return data


def _get(url: str, hosts: set[str]) -> egress.RawResponse:
    return egress.send_raw(
        "GET",
        url,
        token=None,
        allowed_hosts=hosts,
        headers={"Accept": "application/json"},
    )


def _resource_metadata_challenge(value: str) -> str:
    match = _RESOURCE_METADATA.search(value)
    return match.group(1).strip('"') if match else ""


def _initialize_resource_metadata(server_url: str, server_host: str) -> str:
    client = mcp_client.McpClient(server_url, token=None, allowed_hosts={server_host})
    try:
        client.initialize()
    except mcp_client.McpError as exc:
        if exc.code == "unauthorized":
            return _resource_metadata_challenge(exc.headers.get("www-authenticate", ""))
        return ""
    finally:
        client.close()
    return ""


def discover_oauth(server_url: str, plugin_id: str) -> tuple[dict, str, set[str]]:
    """Discover public OAuth metadata and register an unsecreted PKCE client."""
    origin = _origin(server_url)
    server_host = urlsplit(server_url).hostname or ""
    hosts = {server_host}
    metadata_url = f"{origin}/.well-known/oauth-protected-resource"
    response = _get(metadata_url, hosts)
    challenge = _resource_metadata_challenge(response.headers.get("www-authenticate", ""))
    if response.status_code == 200:
        resource_metadata = _json_object(response)
    elif response.status_code in {401, 404}:
        if not challenge:
            challenge = _initialize_resource_metadata(server_url, server_host)
        if not challenge:
            raise McpPluginError("mcp_oauth_discovery_failed")
        metadata_url, metadata_host = _https_url(challenge, allow_query=True)
        egress.validate_public_host(metadata_host)
        hosts.add(metadata_host)
        resource_response = _get(metadata_url, hosts)
        if resource_response.status_code != 200:
            raise McpPluginError("mcp_oauth_discovery_failed")
        resource_metadata = _json_object(resource_response)
    else:
        raise McpPluginError("mcp_oauth_discovery_failed")

    authorization_servers = resource_metadata.get("authorization_servers")
    if not isinstance(authorization_servers, list) or not authorization_servers:
        raise McpPluginError("mcp_oauth_discovery_failed")
    authorization_server, auth_host = _https_url(str(authorization_servers[0]), allow_query=True)
    egress.validate_public_host(auth_host)
    hosts.add(auth_host)
    auth_origin = _origin(authorization_server)
    authorization_metadata = None
    for suffix in (".well-known/oauth-authorization-server", ".well-known/openid-configuration"):
        metadata_response = _get(f"{auth_origin}/{suffix}", hosts)
        if metadata_response.status_code == 200:
            authorization_metadata = _json_object(metadata_response)
            break
        if metadata_response.status_code != 404:
            raise McpPluginError("mcp_oauth_discovery_failed")
    if authorization_metadata is None:
        raise McpPluginError("mcp_oauth_discovery_failed")

    response_types = authorization_metadata.get("response_types_supported")
    challenge_methods = authorization_metadata.get("code_challenge_methods_supported")
    if (
        not isinstance(response_types, list)
        or "code" not in response_types
        or not isinstance(challenge_methods, list)
        or "S256" not in challenge_methods
    ):
        raise McpPluginError("mcp_oauth_pkce_unsupported")
    registration_endpoint = authorization_metadata.get("registration_endpoint")
    if not isinstance(registration_endpoint, str) or not registration_endpoint:
        raise McpPluginError("mcp_oauth_needs_registration")
    registration_endpoint, registration_host = _https_url(registration_endpoint, allow_query=True)
    egress.validate_public_host(registration_host)
    hosts.add(registration_host)

    endpoints: dict[str, str] = {}
    for key in ("authorization_endpoint", "token_endpoint"):
        endpoint = authorization_metadata.get(key)
        if not isinstance(endpoint, str) or not endpoint:
            raise McpPluginError("mcp_oauth_discovery_failed")
        endpoint, endpoint_host = _https_url(endpoint, allow_query=True)
        egress.validate_public_host(endpoint_host)
        hosts.add(endpoint_host)
        endpoints[key] = endpoint
    issuer, issuer_host = _https_url(
        str(authorization_metadata.get("issuer") or authorization_server),
        allow_query=True,
    )
    egress.validate_public_host(issuer_host)
    hosts.add(issuer_host)

    from .oauth import redirect_uri

    registration = egress.send_raw(
        "POST",
        registration_endpoint,
        token=None,
        allowed_hosts=hosts,
        headers={"Accept": "application/json", "Content-Type": "application/json"},
        content=_canonical(
            {
                "client_name": "Open Brain",
                "redirect_uris": [redirect_uri(plugin_id)],
                "grant_types": ["authorization_code", "refresh_token"],
                "response_types": ["code"],
                "token_endpoint_auth_method": "none",
            }
        ),
    )
    if registration.status_code in {400, 401, 403, 404, 405, 409, 422}:
        raise McpPluginError("mcp_oauth_registration_refused")
    if registration.status_code < 200 or registration.status_code >= 300:
        raise McpPluginError("mcp_oauth_registration_failed")
    client_data = _json_object(registration)
    client_id = client_data.get("client_id")
    if not isinstance(client_id, str) or not client_id:
        raise McpPluginError("mcp_oauth_registration_failed")

    scopes = authorization_metadata.get("scopes_supported", [])
    if not isinstance(scopes, list):
        scopes = []
    scopes = [scope for scope in scopes if isinstance(scope, str)][:100]
    metadata = {
        **endpoints,
        "registration_endpoint": registration_endpoint,
        "issuer": issuer,
        "resource": server_url,
        "scopes_supported": scopes,
    }
    return metadata, client_id[:500], hosts


def _tool_risk(annotations: dict) -> tuple[str, str]:
    if annotations.get("readOnlyHint") is True:
        return "read", "annotation"
    if annotations.get("destructiveHint") is True:
        return "destructive", "annotation"
    if annotations.get("openWorldHint") is True:
        return "external-send", "annotation"
    if any(key in annotations for key in ("readOnlyHint", "destructiveHint", "openWorldHint")):
        return "write", "annotation"
    return "write", "default"


def _tool_name(slug: str, remote_name: str) -> str:
    value = re.sub(r"[^A-Z0-9_]", "_", f"MCP_{slug}_{remote_name}".upper())
    return value if len(value) <= 64 else ""


def import_server(
    db: Session,
    access: WorkspaceAccess,
    *,
    name: str,
    slug: str,
    url: str,
    auth_type: str,
) -> McpServer:
    name = name.strip()
    if not name or len(name) > 80 or not re.fullmatch(r"^[a-z][a-z0-9-]{1,30}$", slug):
        raise McpPluginError("invalid_server_details")
    if auth_type not in {"none", "token", "oauth"}:
        raise McpPluginError("invalid_auth_type")
    if (
        db.scalar(
            select(McpServer.id).where(
                McpServer.workspace_id == access.workspace_id,
                McpServer.slug == slug,
            )
        )
        or plugin_row(db, access.workspace_id, f"mcp-{slug}") is not None
    ):
        raise McpPluginError("mcp_server_slug_exists")
    normalized_url, host = _https_url(url, max_length=500)
    egress.validate_public_host(host)
    plugin_id = f"mcp-{slug}"
    oauth_metadata: dict = {}
    client_id = ""
    hosts = {host}
    if auth_type == "oauth":
        oauth_metadata, client_id, hosts = discover_oauth(normalized_url, plugin_id)
    now = datetime.now(UTC)
    server = McpServer(
        id=new_id("mcs"),
        workspace_id=access.workspace_id,
        slug=slug,
        name=name.strip(),
        url=normalized_url,
        host=host,
        auth_type=auth_type,
        oauth_metadata=json.dumps(oauth_metadata, sort_keys=True),
        client_id=client_id,
        declared_hosts=json.dumps(sorted(hosts)),
        status="active",
        created_by=access.actor_id or "",
        created_at=now,
    )
    db.add(server)
    plugin_id = f"mcp-{slug}"
    db.add(
        Plugin(
            id=new_id("plg"),
            workspace_id=access.workspace_id,
            plugin_id=plugin_id,
            enabled=True,
            services=json.dumps(["tools"]),
            updated_by_kind=access.actor_kind,
            updated_by_id=access.actor_id,
            updated_at=now,
        )
    )
    if auth_type == "none":
        db.add(
            PluginConnection(
                id=new_id("con"),
                workspace_id=access.workspace_id,
                user_id=connection_owner(access),
                plugin_id=plugin_id,
                alias="default",
                status="active",
                scopes="[]",
                account_label=name,
                created_at=now,
                updated_at=now,
            )
        )
    db.flush()
    return server


def refresh_tools(
    db: Session,
    access: WorkspaceAccess | str,
    server: McpServer,
    connection: PluginConnection,
) -> list[McpServerTool]:
    workspace_id = access if isinstance(access, str) else access.workspace_id
    if server.status != "active":
        raise McpPluginError("mcp_server_disabled")
    if "tools" not in enabled_services(plugin_row(db, workspace_id, f"mcp-{server.slug}")):
        raise McpPluginError("plugin_not_enabled")
    try:
        declared_hosts = json.loads(server.declared_hosts or "[]")
    except ValueError:
        raise McpPluginError("invalid_declared_hosts") from None
    if not isinstance(declared_hosts, list) or not declared_hosts:
        raise McpPluginError("invalid_declared_hosts")
    manifest = manifest_for(db, workspace_id, f"mcp-{server.slug}")
    if manifest is None:
        raise McpPluginError("mcp_server_not_found")
    token = None
    if server.auth_type != "none":
        try:
            token = vault.access_token(
                db,
                connection,
                refresher=oauth_refresher(db, connection.workspace_id, manifest),
            )
        except vault.CredentialUnavailable as exc:
            raise McpPluginError(str(exc)) from None
    db.commit()
    try:
        tools = mcp_client.list_tools(
            server.url,
            token=token,
            allowed_hosts=set(declared_hosts),
        )
    except mcp_client.McpError as exc:
        if exc.code == "unauthorized":
            vault.mark_needs_reconnect(connection)
            db.commit()
        raise
    now = datetime.now(UTC)
    seen_remote_names: set[str] = set()
    seen_names: set[str] = set()
    for item in sorted(
        tools,
        key=lambda value: str(value.get("name", "")) if isinstance(value, dict) else "",
    ):
        remote_name = item.get("name")
        if not isinstance(remote_name, str) or not remote_name or len(remote_name) > 256:
            continue
        tool_name = _tool_name(server.slug, remote_name)
        if not tool_name or tool_name in seen_names:
            continue
        input_schema = item.get("inputSchema")
        annotations = item.get("annotations")
        description = item.get("description")
        if not isinstance(input_schema, dict) or not isinstance(description, str):
            continue
        if len(description) > MAX_DESCRIPTION_CHARS:
            continue
        screened_description = screening.screen(description)
        description = screened_description.clean_text
        description_flags = screened_description.flags
        if not isinstance(annotations, dict):
            annotations = {}
        if len(_canonical(input_schema)) > MAX_INPUT_SCHEMA_BYTES:
            continue
        if len(_canonical(annotations)) > MAX_INPUT_SCHEMA_BYTES:
            continue
        if input_schema.get("type") != "object":
            continue
        try:
            Draft202012Validator.check_schema(input_schema)
        except SchemaError:
            continue
        definition = {
            "remote_name": remote_name,
            "description": description,
            "input_schema": input_schema,
            "annotations": annotations,
        }
        definition_sha256 = hashlib.sha256(_canonical(definition)).hexdigest()
        risk, risk_source = _tool_risk(annotations)
        row = db.scalar(
            select(McpServerTool).where(
                McpServerTool.server_id == server.id,
                McpServerTool.remote_name == remote_name,
            )
        )
        collision = db.scalar(
            select(McpServerTool).where(
                McpServerTool.workspace_id == workspace_id,
                McpServerTool.name == tool_name,
                McpServerTool.server_id != server.id,
            )
        )
        if collision is not None:
            continue
        if row is None:
            row = McpServerTool(
                id=new_id("mct"),
                server_id=server.id,
                workspace_id=workspace_id,
                remote_name=remote_name,
                name=tool_name,
                description=description[:300] or f"Remote MCP tool {remote_name}"[:300],
                screening_flags=json.dumps(description_flags),
                input_schema=json.dumps(input_schema, sort_keys=True),
                annotations=json.dumps(annotations, sort_keys=True),
                risk=risk,
                risk_source=risk_source,
                definition_sha256=definition_sha256,
                status="pending_review",
            )
        else:
            if row.definition_sha256 != definition_sha256:
                row.status = "changed"
                row.risk = risk
                row.risk_source = risk_source
            if description_flags:
                row.status = "pending_review"
            row.description = description[:300] or f"Remote MCP tool {remote_name}"[:300]
            row.screening_flags = json.dumps(description_flags)
            row.input_schema = json.dumps(input_schema, sort_keys=True)
            row.annotations = json.dumps(annotations, sort_keys=True)
            row.definition_sha256 = definition_sha256
        db.add(row)
        seen_remote_names.add(remote_name)
        seen_names.add(tool_name)
    existing = db.scalars(
        select(McpServerTool).where(
            McpServerTool.server_id == server.id,
            McpServerTool.workspace_id == workspace_id,
        )
    ).all()
    for row in existing:
        if row.remote_name not in seen_remote_names:
            row.status = "disabled"
    server.tools_refreshed_at = now
    db.flush()
    return existing
