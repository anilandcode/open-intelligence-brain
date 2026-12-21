"""The schema every plugin manifest must satisfy.

Manifests are data, not code: a tool names one of a fixed set of handlers, so a
manifest can describe what a plugin offers but can never add a new way to run
something.
"""

from __future__ import annotations

import re
from typing import Literal
from urllib.parse import urlsplit

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from pydantic import BaseModel, ConfigDict, Field, model_validator

RISKS: tuple[str, ...] = ("read", "write", "destructive", "external-send")
Risk = Literal["read", "write", "destructive", "external-send"]
# Handlers a tool may name. Reads fetch content into the review queue; every
# other risk class runs only after a staged action is approved.
HANDLERS: dict[str, frozenset[str]] = {
    "connector.fetch_document": frozenset({"read"}),
    "bridge.call_tool": frozenset({"write", "destructive", "external-send"}),
    "sync.pull": frozenset({"read"}),
    "http.request": frozenset(RISKS),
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


class RequestSpec(_Strict):
    method: Literal["GET", "POST", "PUT", "PATCH", "DELETE"]
    url: str
    query: dict[str, str] = Field(default_factory=dict)
    fixed_query: dict[str, str] = Field(default_factory=dict)
    body: Literal["none", "json", "builder"] = "none"
    body_args: tuple[str, ...] = ()
    builder: str = ""
    result: str = "json"


class ToolSpec(_Strict):
    name: str = Field(pattern=_TOOL)
    description: str = Field(min_length=1, max_length=300)
    risk: Risk
    service: str = Field(pattern=_SLUG)
    handler: Literal["connector.fetch_document", "bridge.call_tool", "sync.pull", "http.request"]
    input_schema: dict = Field(default_factory=dict)
    request: RequestSpec | None = None

    @model_validator(mode="after")
    def _handler_matches_risk(self) -> ToolSpec:
        if self.risk not in HANDLERS[self.handler]:
            raise ValueError(f"{self.name}: handler {self.handler} cannot run {self.risk} tools")
        return self


_PLACEHOLDER = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")


class PluginManifest(_Strict):
    id: str = Field(pattern=_SLUG)
    name: str = Field(min_length=1, max_length=80)
    version: str = Field(pattern=r"^\d+\.\d+\.\d+$")
    description: str = Field(min_length=1, max_length=500)
    auth: AuthSpec
    hosts: tuple[str, ...] = ()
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
        if any(
            not re.fullmatch(r"[A-Za-z0-9.-]+", host) or host != host.lower() for host in self.hosts
        ):
            raise ValueError(f"{self.id}: hosts must be bare lowercase hostnames")
        for tool in self.tools:
            if tool.service not in service_ids:
                raise ValueError(f"{tool.name}: unknown service {tool.service}")
            if tool.handler == "bridge.call_tool" and self.auth.type != "bridge":
                raise ValueError(f"{tool.name}: bridge tools need bridge auth")
            if tool.handler == "http.request":
                self._validate_request(tool)
            elif tool.request is not None:
                raise ValueError(f"{tool.name}: only http.request tools may declare a request")
        return self

    def _validate_request(self, tool: ToolSpec) -> None:
        request = tool.request
        if request is None:
            raise ValueError(f"{tool.name}: http.request tools need a request")
        if request.method == "GET" and tool.risk != "read":
            raise ValueError(f"{tool.name}: GET requests must have read risk")
        if request.method != "GET" and tool.risk == "read":
            raise ValueError(f"{tool.name}: non-GET requests cannot have read risk")
        schema = tool.input_schema
        if schema.get("type") != "object" or schema.get("additionalProperties") is not False:
            raise ValueError(
                f"{tool.name}: http.request input_schema must be an object "
                "with additionalProperties false"
            )
        try:
            Draft202012Validator.check_schema(schema)
        except SchemaError:
            raise ValueError(f"{tool.name}: invalid input schema") from None

        if not request.url.startswith("https://") or "?" in request.url:
            raise ValueError(f"{tool.name}: request URL must be https and have no query string")
        raw_url = urlsplit(request.url)
        if "{" in raw_url.netloc or "}" in raw_url.netloc:
            raise ValueError(f"{tool.name}: placeholders are allowed only in the URL path")
        placeholders = _PLACEHOLDER.findall(request.url)
        if placeholders != _PLACEHOLDER.findall(raw_url.path):
            raise ValueError(f"{tool.name}: placeholders are allowed only in the URL path")
        clean_url = _PLACEHOLDER.sub("x", request.url)
        if "{" in clean_url or "}" in clean_url:
            raise ValueError(f"{tool.name}: malformed URL placeholder")
        parsed = urlsplit(clean_url)
        if parsed.scheme != "https" or not parsed.hostname:
            raise ValueError(f"{tool.name}: request URL must have a hostname")
        if "{" in parsed.netloc or "}" in parsed.netloc:
            raise ValueError(f"{tool.name}: placeholders are allowed only in the URL path")
        if parsed.netloc != parsed.hostname or parsed.hostname not in self.hosts:
            raise ValueError(f"{tool.name}: host {parsed.hostname} is not declared")

        properties = schema.get("properties", {})
        for name in placeholders:
            if name not in properties:
                raise ValueError(f"{tool.name}: URL placeholder {name} is not an input property")
        referenced = [*request.query.values(), *request.body_args]
        for name in referenced:
            if name not in properties:
                raise ValueError(f"{tool.name}: request argument {name} is not an input property")
        if request.body == "builder":
            if not request.builder:
                raise ValueError(f"{tool.name}: builder body needs a builder name")
            from .builders import BUILDERS, RESULTS

            if request.builder not in BUILDERS:
                raise ValueError(f"{tool.name}: unknown builder {request.builder}")
            if request.result not in RESULTS:
                raise ValueError(f"{tool.name}: unknown result shaper {request.result}")
        else:
            if request.builder:
                raise ValueError(f"{tool.name}: builder is only valid for body=builder")
            from .builders import RESULTS

            if request.result not in RESULTS:
                raise ValueError(f"{tool.name}: unknown result shaper {request.result}")
        if request.body == "none" and request.body_args:
            raise ValueError(f"{tool.name}: body_args require a request body")
        if request.body == "json" and not request.body_args:
            raise ValueError(f"{tool.name}: json body needs body_args")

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
