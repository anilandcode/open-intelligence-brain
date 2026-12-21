"""The schema every plugin manifest must satisfy.

Manifests are data, not code: a tool names one of a fixed set of handlers, so a
manifest can describe what a plugin offers but can never add a new way to run
something.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

RISKS: tuple[str, ...] = ("read", "write", "destructive", "external-send")
Risk = Literal["read", "write", "destructive", "external-send"]
# Handlers a tool may name. Reads fetch content into the review queue; every
# other risk class runs only after a staged action is approved.
HANDLERS: dict[str, frozenset[str]] = {
    "connector.fetch_document": frozenset({"read"}),
    "bridge.call_tool": frozenset({"write", "destructive", "external-send"}),
    "sync.pull": frozenset({"read"}),
}

_SLUG = r"^[a-z0-9][a-z0-9-]{0,31}$"
_TOOL = r"^[A-Z][A-Z0-9_]{2,63}$"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ServiceSpec(_Strict):
    id: str = Field(pattern=_SLUG)
    name: str = Field(min_length=1, max_length=80)
    # Provider scopes requested when this service is connected. Read-only by
    # policy for every content service.
    scopes: tuple[str, ...] = ()


class AuthSpec(_Strict):
    # token: a credential the user supplies, kept in the vault.
    # oauth2: the same, with server-side refresh through token_url.
    # bridge: accounts held by the optional mcp-auth-bridge broker.
    type: Literal["token", "oauth2", "bridge"]
    token_url: str = ""
    authorize_url: str = ""
    # Extra query parameters for the consent URL (e.g. offline access).
    authorize_params: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _token_url(self) -> AuthSpec:
        if self.type == "oauth2" and not self.token_url.startswith("https://"):
            raise ValueError("oauth2 plugins need an https token_url")
        if self.authorize_url and not self.authorize_url.startswith("https://"):
            raise ValueError("authorize_url must be https")
        return self


class ToolSpec(_Strict):
    name: str = Field(pattern=_TOOL)
    description: str = Field(min_length=1, max_length=300)
    risk: Risk
    service: str = Field(pattern=_SLUG)
    handler: Literal["connector.fetch_document", "bridge.call_tool", "sync.pull"]
    input_schema: dict = Field(default_factory=dict)

    @model_validator(mode="after")
    def _handler_matches_risk(self) -> ToolSpec:
        if self.risk not in HANDLERS[self.handler]:
            raise ValueError(f"{self.name}: handler {self.handler} cannot run {self.risk} tools")
        return self


class PluginManifest(_Strict):
    id: str = Field(pattern=_SLUG)
    name: str = Field(min_length=1, max_length=80)
    version: str = Field(pattern=r"^\d+\.\d+\.\d+$")
    description: str = Field(min_length=1, max_length=500)
    auth: AuthSpec
    services: tuple[ServiceSpec, ...] = Field(min_length=1)
    tools: tuple[ToolSpec, ...] = ()

    @model_validator(mode="after")
    def _consistent(self) -> PluginManifest:
        service_ids = [service.id for service in self.services]
        if len(set(service_ids)) != len(service_ids):
            raise ValueError(f"{self.id}: duplicate service id")
        names = [tool.name for tool in self.tools]
        if len(set(names)) != len(names):
            raise ValueError(f"{self.id}: duplicate tool name")
        for tool in self.tools:
            if tool.service not in service_ids:
                raise ValueError(f"{tool.name}: unknown service {tool.service}")
            if tool.handler == "bridge.call_tool" and self.auth.type != "bridge":
                raise ValueError(f"{tool.name}: bridge tools need bridge auth")
        return self

    def service(self, service_id: str) -> ServiceSpec | None:
        return next((s for s in self.services if s.id == service_id), None)

    def tool(self, name: str) -> ToolSpec | None:
        return next((t for t in self.tools if t.name == name), None)

    def sync_tool(self, service_id: str) -> ToolSpec | None:
        return next(
            (t for t in self.tools if t.handler == "sync.pull" and t.service == service_id), None
        )

    @property
    def ingest_tool(self) -> ToolSpec | None:
        return next((t for t in self.tools if t.handler == "connector.fetch_document"), None)
