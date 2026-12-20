"""Request and response models for plugins, connections and sync jobs."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class PluginServiceRead(BaseModel):
    id: str
    name: str
    scopes: list[str]
    enabled: bool


class PluginToolRead(BaseModel):
    name: str
    description: str
    risk: str
    service: str
    handler: str
    input_schema: dict
    runnable: bool


class PluginRead(BaseModel):
    id: str
    name: str
    version: str
    description: str
    auth_type: str
    enabled: bool
    can_ingest: bool
    # Has services that sync on a schedule through a saved connection.
    can_sync: bool = False
    # An OAuth plugin whose client id and secret are configured on the server.
    oauth_ready: bool = False
    # Gmail push is available only when all server-side Pub/Sub settings exist.
    gmail_push_ready: bool = False
    services: list[PluginServiceRead]
    tools: list[PluginToolRead]


class PluginUpdate(BaseModel):
    enabled: bool | None = None
    services: list[str] | None = Field(default=None, max_length=20)


class ConnectionSave(BaseModel):
    alias: str = Field(
        default="default", min_length=1, max_length=63, pattern=r"^[a-z0-9][a-z0-9_-]{0,62}$"
    )
    access_token: str = Field(default="", max_length=8192)
    refresh_token: str | None = Field(default=None, max_length=8192)
    expires_at: datetime | None = None
    scopes: list[str] = Field(default_factory=list, max_length=50)
    account_label: str = Field(default="", max_length=200)


class PluginConnectionRead(BaseModel):
    id: str
    plugin_id: str
    alias: str
    status: str
    scopes: list[str]
    account_label: str
    # "stored", "expired" or "none". Never the token.
    credential_state: str
    expires_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class PushStatusRead(BaseModel):
    status: str
    expires_at: datetime


class SyncJobRead(BaseModel):
    id: str
    connection_id: str
    plugin_id: str
    service: str
    status: str
    sensitivity: str = "private"
    interval_minutes: int = 60
    items_synced: int = 0
    last_run_at: datetime | None = None
    next_run_at: datetime | None = None
    last_error: str = ""
    created_at: datetime
    push: PushStatusRead | None = None


class WatchChannelRead(BaseModel):
    id: str
    sync_job_id: str
    connection_id: str
    service: str
    status: str
    expires_at: datetime
    error: str
    last_notified_at: datetime | None = None
    created_at: datetime


class WebhookCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    channel: str = Field(
        min_length=9,
        max_length=48,
        pattern=r"^webhook:[a-z0-9-]{1,40}$",
    )
    format: Literal["brain", "github"]


class WebhookRead(BaseModel):
    id: str
    name: str
    channel: str
    format: Literal["brain", "github"]
    status: str
    last_event_at: datetime | None = None
    created_at: datetime


class WebhookCreated(WebhookRead):
    url: str
    secret: str


class OAuthStart(BaseModel):
    alias: str = Field(
        default="default", min_length=1, max_length=63, pattern=r"^[a-z0-9][a-z0-9_-]{0,62}$"
    )


class OAuthStarted(BaseModel):
    authorize_url: str


class McpServerCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    slug: str = Field(pattern=r"^[a-z][a-z0-9-]{1,30}$")
    url: str = Field(min_length=12, max_length=500)
    auth_type: Literal["none", "token", "oauth"]


class McpServerToolRead(BaseModel):
    id: str
    remote_name: str
    name: str
    description: str
    risk: str
    risk_source: str
    status: str
    definition_sha256: str


class McpServerRead(BaseModel):
    id: str
    plugin_id: str
    slug: str
    name: str
    url: str
    host: str
    auth_type: Literal["none", "token", "oauth"]
    status: Literal["active", "disabled"]
    created_at: datetime
    tools_refreshed_at: datetime | None = None
    tools: list[McpServerToolRead]


class McpServerUpdate(BaseModel):
    status: Literal["active", "disabled"]


class McpServerToolUpdate(BaseModel):
    status: Literal["enabled", "disabled"] | None = None
    risk: Literal["read", "write", "destructive", "external-send"] | None = None


class SyncJobCreate(BaseModel):
    connection_id: str = Field(min_length=1, max_length=32)
    service: str = Field(min_length=1, max_length=40)
    sensitivity: str = Field(default="private", pattern="^(private|internal|public)$")
    interval_minutes: int = Field(default=60, ge=15, le=1440)


class ToolRun(BaseModel):
    connection_id: str = Field(min_length=1, max_length=64)
    arguments: dict
    capture: bool = False


class ToolRunResult(BaseModel):
    tool: str
    untrusted: bool
    data: dict
    truncated: bool
    source_id: str | None = None


class ToolCallRead(BaseModel):
    id: str
    plugin_id: str
    tool_name: str
    risk: str
    connection_id: str
    staged_action_id: str
    status: str
    http_status: int | None = None
    error: str
    duration_ms: int
    created_at: datetime


class ToolConnectionRead(BaseModel):
    id: str
    alias: str
    account_label: str


class ToolCatalogRead(BaseModel):
    name: str
    description: str
    plugin_id: str
    service: str
    risk: str
    needs_approval: bool
    connections: list[ToolConnectionRead]


class ToolDetailRead(ToolCatalogRead):
    input_schema: dict


class ToolGrantCreate(BaseModel):
    credential_id: str = Field(min_length=1, max_length=32)
    connection_id: str = Field(min_length=1, max_length=64)
    tools: list[str] = Field(min_length=1, max_length=50)


class ToolGrantRead(BaseModel):
    id: str
    credential_id: str
    credential_name: str
    connection_id: str
    connection_alias: str
    tool_name: str
    created_at: datetime
    revoked_at: datetime | None = None
