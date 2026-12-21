"""Request/response models for the connections and staged-action surfaces."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field


class ConnectionRead(BaseModel):
    connected_account_id: str
    toolkit_slug: str
    alias: str
    provider_account_id: str = ""
    display_name: str = ""
    status: str
    expires_at: datetime | None = None
    # Never a token: the bridge masks credentials and Open Brain does not ask.
    credential_state: str = "unknown"


class LinkStartRead(BaseModel):
    authorization_url: str
    session_uri: str


class AliasUpdate(BaseModel):
    alias: str = Field(min_length=1, max_length=63, pattern=r"^[a-z0-9][a-z0-9_-]{0,62}$")


class LinkStartRequest(BaseModel):
    toolkit_slug: str = Field(default="x", max_length=32)
    alias: str = Field(
        default="personal-x", min_length=1, max_length=63, pattern=r"^[a-z0-9][a-z0-9_-]{0,62}$"
    )


class AppCredentialsUpdate(BaseModel):
    toolkit_slug: str = Field(max_length=32, pattern=r"^(x|linkedin)$")
    client_id: str = Field(min_length=1, max_length=256)
    client_secret: str | None = Field(default=None, max_length=512)
    environment: str = Field(default="production", pattern=r"^(production|sandbox)$")
    scopes: str | None = Field(default=None, max_length=512)


class VerifyRequest(BaseModel):
    session_uri: str = Field(min_length=1)


class VerifyRead(BaseModel):
    connected_account_id: str
    status: str


class StagedActionCreate(BaseModel):
    tool_name: str = Field(min_length=1, max_length=64)
    account_alias: str = Field(default="", max_length=63)
    connection_id: str | None = Field(default=None, max_length=64)
    payload: dict = Field(default_factory=dict)


class StagedActionDecision(BaseModel):
    # When given, approval fails unless it matches the staged payload's digest.
    payload_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")


class StagedActionRead(BaseModel):
    id: str
    tool_name: str
    plugin_id: str = ""
    risk: str = ""
    payload_sha256: str = ""
    connection_id: str = ""
    account_alias: str
    payload: dict = Field(default_factory=dict)
    status: str
    result_urn: str = ""
    error: str = ""
    created_by_kind: str = "system"
    created_at: datetime
    decided_at: datetime | None = None
