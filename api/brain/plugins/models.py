"""Persistence for plugins: per-workspace state, the tool registry, connections,
encrypted credentials and sync jobs.

Connections, vault entries and sync jobs are keyed by workspace and user, so one
person's provider account is never used for another person's request.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from ..database import Base
from ..models import now_utc


class Plugin(Base):
    """A plugin's state in one workspace. No row means disabled."""

    __tablename__ = "plugins"
    __table_args__ = (UniqueConstraint("workspace_id", "plugin_id", name="uq_plugin_workspace"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), index=True)
    plugin_id: Mapped[str] = mapped_column(String(40))
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    # JSON list of enabled service ids. Each service is switched separately.
    services: Mapped[str] = mapped_column(Text, default="[]")
    updated_by_kind: Mapped[str] = mapped_column(String(16), default="system")
    updated_by_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)


class PluginTool(Base):
    """A registered tool, rebuilt from the manifests at startup.

    The risk class here is the only one the approval queue trusts; a caller
    staging an action never supplies it.
    """

    __tablename__ = "plugin_tools"

    name: Mapped[str] = mapped_column(String(64), primary_key=True)
    plugin_id: Mapped[str] = mapped_column(String(40), index=True)
    service: Mapped[str] = mapped_column(String(40))
    risk: Mapped[str] = mapped_column(String(20))
    handler: Mapped[str] = mapped_column(String(40))
    description: Mapped[str] = mapped_column(Text, default="")
    input_schema: Mapped[str] = mapped_column(Text, default="{}")
    plugin_version: Mapped[str] = mapped_column(String(20), default="")


class PluginConnection(Base):
    """One user's account with a plugin's provider, in one workspace."""

    __tablename__ = "connections"
    __table_args__ = (
        UniqueConstraint(
            "workspace_id", "user_id", "plugin_id", "alias", name="uq_connection_owner_alias"
        ),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), index=True)
    user_id: Mapped[str] = mapped_column(String(128), index=True)
    plugin_id: Mapped[str] = mapped_column(String(40), index=True)
    alias: Mapped[str] = mapped_column(String(63))
    status: Mapped[str] = mapped_column(String(16), default="active")
    scopes: Mapped[str] = mapped_column(Text, default="[]")
    account_label: Mapped[str] = mapped_column(String(200), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)


class PluginOAuthApp(Base):
    """A workspace's OAuth client credentials for a built-in plugin."""

    __tablename__ = "plugin_oauth_apps"
    __table_args__ = (
        UniqueConstraint("workspace_id", "plugin_id", name="uq_plugin_oauth_app_workspace"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), index=True)
    plugin_id: Mapped[str] = mapped_column(String(40))
    client_id: Mapped[str] = mapped_column(String(500))
    secret_ciphertext: Mapped[str | None] = mapped_column(Text, nullable=True)
    secret_nonce: Mapped[str | None] = mapped_column(Text, nullable=True)
    secret_wrapped_dek: Mapped[str | None] = mapped_column(Text, nullable=True)
    secret_kek_id: Mapped[str | None] = mapped_column(String(16), nullable=True)
    secret_format: Mapped[int | None] = mapped_column(Integer, nullable=True)
    updated_by_kind: Mapped[str] = mapped_column(String(16), default="system")
    updated_by_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)


class ModelProvider(Base):
    """A named model endpoint; enabled ones form the workspace's fallback chain."""

    __tablename__ = "model_providers"
    __table_args__ = (UniqueConstraint("workspace_id", "name", name="uq_model_provider_name"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), index=True)
    name: Mapped[str] = mapped_column(String(80))
    kind: Mapped[str] = mapped_column(String(32), default="openai_chat")
    base_url: Mapped[str] = mapped_column(String(500))
    model: Mapped[str] = mapped_column(String(200))
    timeout: Mapped[float] = mapped_column(Float, default=30.0)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    # Order in the chain, lowest first.
    position: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)


class ModelProviderKey(Base):
    """One API key in a provider's pool, sealed by the vault and never returned."""

    __tablename__ = "model_provider_keys"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), index=True)
    provider_id: Mapped[str] = mapped_column(ForeignKey("model_providers.id"), index=True)
    label: Mapped[str] = mapped_column(String(80), default="")
    position: Mapped[int] = mapped_column(Integer, default=0)
    secret_ciphertext: Mapped[str] = mapped_column(Text)
    secret_nonce: Mapped[str] = mapped_column(Text)
    secret_wrapped_dek: Mapped[str] = mapped_column(Text)
    secret_kek_id: Mapped[str] = mapped_column(String(16))
    secret_format: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)


class VaultEntry(Base):
    """A connection's tokens, encrypted with a random DEK wrapped by a vault KEK.

    The ciphertext is bound to its workspace, user and connection, so copying
    it onto another row does not decrypt. Nothing reads this table into a
    response.
    """

    __tablename__ = "vault_entries"

    connection_id: Mapped[str] = mapped_column(ForeignKey("connections.id"), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), index=True)
    user_id: Mapped[str] = mapped_column(String(128), index=True)
    ciphertext: Mapped[str] = mapped_column(Text)
    key_id: Mapped[str] = mapped_column(String(16))
    wrapped_dek: Mapped[str | None] = mapped_column(Text, nullable=True)
    kek_id: Mapped[str | None] = mapped_column(String(16), nullable=True)
    format: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Bumped on every write so two concurrent refreshes cannot both win.
    version: Mapped[int] = mapped_column(Integer, default=1)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)


class SyncJob(Base):
    """A recurring pull of one service through one connection."""

    __tablename__ = "sync_jobs"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), index=True)
    user_id: Mapped[str] = mapped_column(String(128), index=True)
    connection_id: Mapped[str] = mapped_column(ForeignKey("connections.id"), index=True)
    plugin_id: Mapped[str] = mapped_column(String(40))
    service: Mapped[str] = mapped_column(String(40))
    status: Mapped[str] = mapped_column(String(16), default="idle")
    cursor: Mapped[str] = mapped_column(Text, default="")
    sensitivity: Mapped[str] = mapped_column(String(40), default="private")
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    next_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    pause_reason: Mapped[str] = mapped_column(String(32), default="")
    last_error: Mapped[str] = mapped_column(Text, default="")
    interval_minutes: Mapped[int] = mapped_column(Integer, default=60)
    items_synced: Mapped[int] = mapped_column(Integer, default=0)
    # The worker holding the job while it runs; a stale claim is reclaimed.
    claimed_by: Mapped[str] = mapped_column(String(64), default="")
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)


class WatchChannel(Base):
    """A provider push channel that only schedules a normal governed sync."""

    __tablename__ = "watch_channels"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), index=True)
    user_id: Mapped[str] = mapped_column(String(128), index=True)
    connection_id: Mapped[str] = mapped_column(String(64), index=True)
    sync_job_id: Mapped[str] = mapped_column(String(32), index=True)
    service: Mapped[str] = mapped_column(String(40))
    channel_id: Mapped[str] = mapped_column(String(64), unique=True)
    token_hash: Mapped[str] = mapped_column(String(64), default="")
    resource_id: Mapped[str] = mapped_column(String(255), default="")
    page_token: Mapped[str] = mapped_column(Text, default="")
    watch_email: Mapped[str] = mapped_column(String(320), default="")
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(16), default="active")
    error: Mapped[str] = mapped_column(String(80), default="")
    last_notified_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)


class WebhookTrigger(Base):
    """An owner-managed webhook with an encrypted, one-time-shown secret."""

    __tablename__ = "webhook_triggers"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), index=True)
    user_id: Mapped[str] = mapped_column(String(128), index=True)
    name: Mapped[str] = mapped_column(String(80))
    channel: Mapped[str] = mapped_column(String(48))
    secret_ciphertext: Mapped[str] = mapped_column(Text)
    secret_nonce: Mapped[str] = mapped_column(String(32))
    secret_wrapped_dek: Mapped[str | None] = mapped_column(Text, nullable=True)
    secret_kek_id: Mapped[str | None] = mapped_column(String(16), nullable=True)
    secret_format: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    format: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(16), default="active")
    last_event_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)


class WebhookDelivery(Base):
    """A webhook delivery accepted once for a trigger."""

    __tablename__ = "webhook_deliveries"
    __table_args__ = (UniqueConstraint("trigger_id", "delivery_id", name="uq_webhook_delivery"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    trigger_id: Mapped[str] = mapped_column(ForeignKey("webhook_triggers.id"), index=True)
    delivery_id: Mapped[str] = mapped_column(String(120))
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class SyncedItem(Base):
    """One provider item a sync job brought in, the source it became, and its change marker.

    `source_id` is not a foreign key, so a reviewer can still delete the source;
    the item then stays as a tombstone and is not brought back.
    """

    __tablename__ = "synced_items"
    __table_args__ = (UniqueConstraint("sync_job_id", "external_id", name="uq_synced_item"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    sync_job_id: Mapped[str] = mapped_column(ForeignKey("sync_jobs.id"), index=True)
    external_id: Mapped[str] = mapped_column(String(500))
    source_id: Mapped[str] = mapped_column(String(32), index=True)
    modified: Mapped[str] = mapped_column(String(64), default="")
    synced_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)


class ToolCall(Base):
    """A privacy-minimal record of one provider tool execution attempt."""

    __tablename__ = "tool_calls"
    __table_args__ = (
        Index("ix_tool_calls_workspace_user_created", "workspace_id", "user_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), index=True)
    user_id: Mapped[str] = mapped_column(String(128), index=True)
    actor_kind: Mapped[str] = mapped_column(String(16), default="system")
    actor_id: Mapped[str] = mapped_column(String(64), default="")
    plugin_id: Mapped[str] = mapped_column(String(40))
    tool_name: Mapped[str] = mapped_column(String(64))
    risk: Mapped[str] = mapped_column(String(20))
    connection_id: Mapped[str] = mapped_column(String(32))
    staged_action_id: Mapped[str] = mapped_column(String(64), default="")
    args_sha256: Mapped[str] = mapped_column(String(64))
    arg_names: Mapped[str] = mapped_column(Text, default="[]")
    screening_flags: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(16))
    http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    error: Mapped[str] = mapped_column(String(64), default="")
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)


class ToolGrant(Base):
    """One API credential's grant to one tool on one provider connection."""

    __tablename__ = "tool_grants"
    __table_args__ = (
        UniqueConstraint(
            "credential_id", "connection_id", "tool_name", name="uq_tool_grant_key_connection_tool"
        ),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), index=True)
    credential_id: Mapped[str] = mapped_column(String(32), index=True)
    connection_id: Mapped[str] = mapped_column(String(64), index=True)
    tool_name: Mapped[str] = mapped_column(String(64))
    granted_by: Mapped[str] = mapped_column(String(128))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ToolPolicy(Base):
    """A workspace rule governing one or more manifest-defined tools."""

    __tablename__ = "tool_policies"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), index=True)
    name: Mapped[str] = mapped_column(String(80))
    tool_pattern: Mapped[str] = mapped_column(String(100))
    effect: Mapped[str] = mapped_column(String(32))
    recipient_domains: Mapped[str | None] = mapped_column(Text, nullable=True)
    applies_to: Mapped[str] = mapped_column(String(16), default="all")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_by: Mapped[str] = mapped_column(String(128))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)


class OAuthState(Base):
    """A pending OAuth consent: who started it and the PKCE verifier. Single use.

    Keyed by the SHA-256 of the state value, so the table never holds a state a
    caller could replay.
    """

    __tablename__ = "oauth_states"

    state_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), index=True)
    user_id: Mapped[str] = mapped_column(String(128))
    plugin_id: Mapped[str] = mapped_column(String(40))
    alias: Mapped[str] = mapped_column(String(63))
    code_verifier: Mapped[str] = mapped_column(String(128))
    scopes: Mapped[str] = mapped_column(Text, default="[]")
    # SHA-256 of the nonce cookie set on the starting browser; the callback must match it.
    browser_binding_hash: Mapped[str] = mapped_column(String(64), default="")
    # CLI flows: loopback port, then the one-time confirmation and the held code.
    cli_port: Mapped[int] = mapped_column(Integer, default=0)
    confirmation_hash: Mapped[str] = mapped_column(String(64), default="")
    authorization_code: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class McpServer(Base):
    """A workspace-owned remote MCP server and its server-side OAuth metadata."""

    __tablename__ = "mcp_servers"
    __table_args__ = (
        UniqueConstraint("workspace_id", "slug", name="uq_mcp_server_workspace_slug"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), index=True)
    slug: Mapped[str] = mapped_column(String(31))
    name: Mapped[str] = mapped_column(String(80))
    url: Mapped[str] = mapped_column(String(500))
    host: Mapped[str] = mapped_column(String(253))
    auth_type: Mapped[str] = mapped_column(String(16))
    oauth_metadata: Mapped[str] = mapped_column(Text, default="{}")
    client_id: Mapped[str] = mapped_column(String(500), default="")
    declared_hosts: Mapped[str] = mapped_column(Text, default="[]")
    status: Mapped[str] = mapped_column(String(16), default="active")
    created_by: Mapped[str] = mapped_column(String(128))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)
    tools_refreshed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class McpServerTool(Base):
    """A reviewed snapshot of one tool advertised by a remote MCP server."""

    __tablename__ = "mcp_server_tools"
    __table_args__ = (
        UniqueConstraint("server_id", "remote_name", name="uq_mcp_tool_server_remote_name"),
        UniqueConstraint("workspace_id", "name", name="uq_mcp_tool_workspace_name"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    server_id: Mapped[str] = mapped_column(ForeignKey("mcp_servers.id"), index=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), index=True)
    remote_name: Mapped[str] = mapped_column(String(256))
    name: Mapped[str] = mapped_column(String(64))
    description: Mapped[str] = mapped_column(String(300))
    screening_flags: Mapped[str | None] = mapped_column(Text, nullable=True)
    input_schema: Mapped[str] = mapped_column(Text, default="{}")
    annotations: Mapped[str] = mapped_column(Text, default="{}")
    risk: Mapped[str] = mapped_column(String(20), default="write")
    risk_source: Mapped[str] = mapped_column(String(16), default="default")
    definition_sha256: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(20), default="pending_review")
