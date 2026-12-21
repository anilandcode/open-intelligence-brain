"""Persistence for plugins: per-workspace state, the tool registry, connections,
encrypted credentials and sync jobs.

Connections, vault entries and sync jobs are keyed by workspace and user, so one
person's provider account is never used for another person's request.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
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


class VaultEntry(Base):
    """A connection's tokens, encrypted with the server's vault key.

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
    last_error: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)
