"""Load plugin manifests, register their tools and answer "may this run here?".

Manifests ship inside the package. Startup validates every one (a bad
manifest stops the server rather than registering half a plugin), rebuilds the
`plugin_tools` table, and leaves every plugin off until an admin enables it.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from ..models import new_id
from .manifest import AuthSpec, PluginManifest, ServiceSpec, ToolSpec, with_proxy_tools
from .models import McpServer, McpServerTool, Plugin, PluginTool

MANIFEST_DIR = Path(__file__).with_name("manifests")


class ToolUnavailable(Exception):
    """A tool is unknown, or its plugin or service is off in this workspace."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@lru_cache
def load_manifests() -> dict[str, PluginManifest]:
    manifests: dict[str, PluginManifest] = {}
    owners: dict[str, str] = {}
    for path in sorted(MANIFEST_DIR.glob("*.json")):
        manifest = with_proxy_tools(
            PluginManifest.model_validate_json(path.read_text(encoding="utf-8"))
        )
        if manifest.id in manifests:
            raise ValueError(f"Duplicate plugin id {manifest.id}")
        for tool in manifest.tools:
            if tool.name in owners:
                raise ValueError(f"Tool {tool.name} is declared by {owners[tool.name]} too")
            owners[tool.name] = manifest.id
        manifests[manifest.id] = manifest
    return manifests


def get_manifest(plugin_id: str) -> PluginManifest | None:
    return load_manifests().get(plugin_id)


def manifest_for(db: Session, workspace_id: str, plugin_id: str) -> PluginManifest | None:
    """Resolve a shipped manifest or synthesize an imported MCP plugin in this workspace."""
    manifest = get_manifest(plugin_id)
    if manifest is not None or not plugin_id.startswith("mcp-"):
        return manifest
    server = db.scalar(
        select(McpServer).where(
            McpServer.workspace_id == workspace_id,
            McpServer.slug == plugin_id.removeprefix("mcp-"),
        )
    )
    if server is None:
        return None
    try:
        oauth_metadata = json.loads(server.oauth_metadata or "{}")
        declared_hosts = json.loads(server.declared_hosts or "[]")
    except ValueError:
        return None
    if not isinstance(oauth_metadata, dict) or not isinstance(declared_hosts, list):
        return None
    enabled_tools = (
        db.scalars(
            select(McpServerTool)
            .where(
                McpServerTool.server_id == server.id,
                McpServerTool.workspace_id == workspace_id,
                McpServerTool.status == "enabled",
            )
            .order_by(McpServerTool.name)
        ).all()
        if server.status == "active"
        else []
    )
    auth = (
        AuthSpec(
            type="oauth2",
            authorize_url=str(oauth_metadata.get("authorization_endpoint", "")),
            token_url=str(oauth_metadata.get("token_endpoint", "")),
        )
        if server.auth_type == "oauth"
        else AuthSpec(type="token")
    )
    scopes = oauth_metadata.get("scopes_supported", [])
    services = (
        ServiceSpec(
            id="tools",
            name="Tools",
            scopes=tuple(scope for scope in scopes if isinstance(scope, str))
            if isinstance(scopes, list)
            else (),
        ),
    )
    tools: list[ToolSpec] = []
    for row in enabled_tools:
        try:
            input_schema = json.loads(row.input_schema)
            annotations = json.loads(row.annotations or "{}")
        except ValueError:
            continue
        if not isinstance(input_schema, dict) or not isinstance(annotations, dict):
            continue
        tools.append(
            ToolSpec(
                name=row.name,
                description=row.description,
                risk=row.risk,
                service="tools",
                handler="mcp.call_tool",
                input_schema=input_schema,
                remote_name=row.remote_name,
                definition_sha256=row.definition_sha256,
            )
        )
    return PluginManifest(
        id=plugin_id,
        name=server.name,
        version="1.0.0",
        description=f"Imported remote MCP server at {server.host}.",
        auth=auth,
        hosts=tuple(host for host in declared_hosts if isinstance(host, str)),
        services=services,
        tools=tuple(tools),
        mcp_url=server.url,
        mcp_server_id=server.id,
        mcp_auth_type=server.auth_type,
        mcp_client_id=server.client_id,
        mcp_oauth_metadata=oauth_metadata,
    )


def manifest_catalog(db: Session, workspace_id: str) -> dict[str, PluginManifest]:
    manifests = dict(load_manifests())
    servers = db.scalars(
        select(McpServer).where(McpServer.workspace_id == workspace_id).order_by(McpServer.name)
    ).all()
    for server in servers:
        manifest = manifest_for(db, workspace_id, f"mcp-{server.slug}")
        if manifest is not None:
            manifests[manifest.id] = manifest
    return manifests


def sync_tools(db: Session) -> int:
    """Make plugin_tools match the manifests exactly. Returns the tool count."""
    wanted = {
        tool.name: (manifest, tool)
        for manifest in load_manifests().values()
        for tool in manifest.tools
    }
    db.execute(delete(PluginTool).where(PluginTool.name.not_in(list(wanted))))
    for name, (manifest, tool) in wanted.items():
        row = db.get(PluginTool, name) or PluginTool(name=name)
        row.plugin_id = manifest.id
        row.service = tool.service
        row.risk = tool.risk
        row.handler = tool.handler
        row.description = tool.description
        row.input_schema = json.dumps(tool.input_schema, sort_keys=True)
        row.plugin_version = manifest.version
        db.add(row)
    return len(wanted)


def plugin_row(db: Session, workspace_id: str, plugin_id: str) -> Plugin | None:
    return db.scalar(
        select(Plugin).where(Plugin.workspace_id == workspace_id, Plugin.plugin_id == plugin_id)
    )


def enabled_services(row: Plugin | None) -> set[str]:
    if row is None or not row.enabled:
        return set()
    try:
        return set(json.loads(row.services or "[]"))
    except ValueError:
        return set()


def set_state(
    db: Session,
    workspace_id: str,
    manifest: PluginManifest,
    *,
    enabled: bool | None,
    services: list[str] | None,
    actor: tuple[str, str | None],
) -> Plugin:
    row = plugin_row(db, workspace_id, manifest.id)
    if row is None:
        row = Plugin(id=new_id("plg"), workspace_id=workspace_id, plugin_id=manifest.id)
        row.enabled = False
        row.services = "[]"
        db.add(row)
    if services is not None:
        unknown = [s for s in services if manifest.service(s) is None]
        if unknown:
            raise ValueError(f"Unknown service: {', '.join(unknown)}")
        row.services = json.dumps(sorted(set(services)))
    if enabled is not None:
        row.enabled = enabled
    row.updated_by_kind, row.updated_by_id = actor
    row.updated_at = datetime.now(UTC)
    return row


def service_enabled(db: Session, workspace_id: str, plugin_id: str, service: str) -> bool:
    return service in enabled_services(plugin_row(db, workspace_id, plugin_id))


@dataclass(frozen=True)
class ResolvedTool:
    manifest: PluginManifest
    spec: ToolSpec


def resolve_tool(db: Session, workspace_id: str, name: str) -> ResolvedTool:
    """The registered tool, if its plugin and service are on in this workspace."""
    if name.startswith("MCP_"):
        row = db.scalar(
            select(McpServerTool).where(
                McpServerTool.workspace_id == workspace_id,
                McpServerTool.name == name,
                McpServerTool.status == "enabled",
            )
        )
        server = db.get(McpServer, row.server_id) if row is not None else None
        if server is not None and server.status != "active":
            raise ToolUnavailable("plugin_not_enabled")
        manifest = (
            manifest_for(db, workspace_id, f"mcp-{server.slug}") if server is not None else None
        )
        spec = manifest.tool(name) if manifest is not None else None
    else:
        row = db.get(PluginTool, name)
        manifest = get_manifest(row.plugin_id) if row is not None else None
        spec = manifest.tool(name) if manifest is not None else None
    if spec is None:
        raise ToolUnavailable("tool_not_registered")
    if not service_enabled(db, workspace_id, manifest.id, spec.service):
        raise ToolUnavailable("plugin_not_enabled")
    return ResolvedTool(manifest=manifest, spec=spec)


def backfill_enablement(db: Session) -> list[str]:
    """Keep existing use working when plugins become opt-in.

    A workspace that already staged actions for a tool, or watches a provider
    folder, gets that plugin and service enabled once. Workspaces with no prior
    use stay off. Never touches a plugin that already has a row.
    """
    from ..connections import StagedAction
    from ..models import ConnectorWatch

    used: set[tuple[str, str, str]] = set()
    for workspace_id, tool_name in db.execute(
        select(StagedAction.workspace_id, StagedAction.tool_name).distinct()
    ):
        for manifest in load_manifests().values():
            spec = manifest.tool(tool_name)
            if spec is not None:
                used.add((workspace_id, manifest.id, spec.service))
    for workspace_id, provider in db.execute(
        select(ConnectorWatch.workspace_id, ConnectorWatch.provider).distinct()
    ):
        manifest = get_manifest(provider)
        if manifest is not None and manifest.ingest_tool is not None:
            used.add((workspace_id, manifest.id, manifest.ingest_tool.service))
    services: dict[tuple[str, str], set[str]] = {}
    for workspace_id, plugin_id, service in used:
        services.setdefault((workspace_id, plugin_id), set()).add(service)
    enabled: list[str] = []
    for (workspace_id, plugin_id), names in sorted(services.items()):
        if plugin_row(db, workspace_id, plugin_id) is not None:
            continue
        db.add(
            Plugin(
                id=new_id("plg"),
                workspace_id=workspace_id,
                plugin_id=plugin_id,
                enabled=True,
                services=json.dumps(sorted(names)),
            )
        )
        enabled.append(f"{workspace_id}:{plugin_id}")
    db.flush()
    return enabled
