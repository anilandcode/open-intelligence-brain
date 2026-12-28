"""Owner and admin API for the workspace's model providers and fallback chain.

API keys go in, are sealed by the vault, and never come back out. A local
agent kind (`codex_cli`, `claude_code`) has no URL: it runs the vendor's own
program on this machine, so it is refused on a hosted Brain.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import laptop_bridge, local_agents, model_router
from .access import WorkspaceAccess, audit_access, require_scope, resolve_request_access
from .database import get_db
from .models import new_id, now_utc
from .plugins import vault
from .plugins.models import ModelProvider, ModelProviderKey

router = APIRouter(prefix="/api/v1/model-providers", tags=["Model providers"])


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


ProviderKind = Literal[
    "openai_chat",
    "openai_responses",
    "anthropic_messages",
    "antigravity_cli",
    "codex_cli",
    "claude_code",
    "laptop_bridge",
]


class KeyCreate(_Body):
    api_key: SecretStr = Field(min_length=1, max_length=4_000)
    label: str = Field(default="", max_length=80)


class ProviderCreate(_Body):
    name: str = Field(min_length=1, max_length=80)
    kind: ProviderKind = "openai_chat"
    # Not used by local agent kinds.
    base_url: str = Field(default="", max_length=500)
    model: str = Field(min_length=1, max_length=200)
    timeout: float | None = Field(default=None, gt=0, le=600)
    enabled: bool = True
    api_keys: list[SecretStr] = Field(default_factory=list, max_length=20)


class ProviderUpdate(_Body):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    kind: ProviderKind | None = None
    base_url: str | None = Field(default=None, min_length=1, max_length=500)
    model: str | None = Field(default=None, min_length=1, max_length=200)
    timeout: float | None = Field(default=None, gt=0, le=600)
    enabled: bool | None = None


class ChainOrder(_Body):
    provider_ids: list[str]


class KeyRead(BaseModel):
    id: str
    label: str
    cooldown_seconds: int
    created_at: datetime


class ProviderRead(BaseModel):
    id: str
    name: str
    kind: str
    base_url: str
    model: str
    timeout: float
    enabled: bool
    position: int
    zero_cost: bool
    cooldown_seconds: int
    keys: list[KeyRead]


class Attempt(BaseModel):
    key_id: str | None
    ok: bool
    error: str = ""


class ProviderTest(BaseModel):
    ok: bool
    attempts: list[Attempt]


class LocalAgentRead(BaseModel):
    kind: str
    label: str
    installed: bool
    path: str | None
    version: str | None
    signed_in: bool | None
    models: list[str]
    quota: dict | None


def _resolve_access(
    db: Session = Depends(get_db),
    x_brain_token: str = Header(""),
    x_brain_session: str = Header(""),
    x_brain_workspace: str | None = Header(None),
) -> WorkspaceAccess:
    return resolve_request_access(db, x_brain_token, x_brain_session, x_brain_workspace)


def _admin(access: WorkspaceAccess = Depends(_resolve_access)) -> WorkspaceAccess:
    require_scope(access, "admin")
    if not access.can_administer:
        raise HTTPException(403, "Only an owner or admin can manage model providers")
    return access


def _read(db: Session, row: ModelProvider) -> ProviderRead:
    return ProviderRead(
        id=row.id,
        name=row.name,
        kind=row.kind,
        base_url=row.base_url,
        model=row.model,
        timeout=row.timeout,
        enabled=row.enabled,
        position=row.position,
        zero_cost=model_router.is_zero_cost_kind(row.kind),
        cooldown_seconds=model_router.cooldown_seconds(row.id),
        keys=[
            KeyRead(
                id=key.id,
                label=key.label,
                cooldown_seconds=model_router.cooldown_seconds(key.id),
                created_at=key.created_at,
            )
            for key in model_router.provider_keys(db, row)
        ],
    )


def _provider(db: Session, access: WorkspaceAccess, provider_id: str) -> ModelProvider:
    row = db.get(ModelProvider, provider_id)
    if row is None or row.workspace_id != access.workspace_id:
        raise HTTPException(404, "model_provider_not_found")
    return row


def _base_url(url: str) -> str:
    try:
        return model_router.check_base_url(url)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None


def _agent_model(model: str) -> str:
    try:
        return local_agents.check_model(model)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None


def _bridge_url(url: str) -> str:
    try:
        return laptop_bridge.check_bridge_url(url)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None


def _require_local_brain() -> None:
    if model_router.hosted():
        raise HTTPException(409, "local_agents_need_a_local_brain")


def _require_free_name(
    db: Session, access: WorkspaceAccess, name: str, *, own_id: str = ""
) -> None:
    taken = db.scalar(
        select(ModelProvider.id).where(
            ModelProvider.workspace_id == access.workspace_id,
            ModelProvider.name == name,
            ModelProvider.id != own_id,
        )
    )
    if taken:
        raise HTTPException(409, "model_provider_name_taken")


def _add_key(db: Session, row: ModelProvider, secret: str, label: str = "") -> None:
    if model_router.is_bridge_kind(row.kind):
        raise HTTPException(422, "bridge_does_not_use_api_keys")
    if not secret.strip():
        raise HTTPException(422, "empty_api_key")
    key_id = new_id("mkey")
    try:
        ciphertext, nonce, wrapped_dek, kek_id, secret_format = vault.seal_secret(
            secret.strip(), record_id=key_id, workspace_id=row.workspace_id
        )
    except vault.VaultUnavailable as exc:
        raise HTTPException(409, "vault_not_configured") from exc
    last = max((key.position for key in model_router.provider_keys(db, row)), default=-1)
    db.add(
        ModelProviderKey(
            id=key_id,
            workspace_id=row.workspace_id,
            provider_id=row.id,
            label=label,
            position=last + 1,
            secret_ciphertext=ciphertext,
            secret_nonce=nonce,
            secret_wrapped_dek=wrapped_dek,
            secret_kek_id=kek_id,
            secret_format=secret_format,
        )
    )
    db.flush()


@router.get("", response_model=list[ProviderRead])
def list_model_providers(
    access: WorkspaceAccess = Depends(_admin),
    db: Session = Depends(get_db),
) -> list[ProviderRead]:
    """Every provider, in fallback order."""
    return [_read(db, row) for row in model_router.workspace_providers(db, access.workspace_id)]


@router.post("", response_model=ProviderRead, status_code=201)
def create_model_provider(
    body: ProviderCreate,
    access: WorkspaceAccess = Depends(_admin),
    db: Session = Depends(get_db),
) -> ProviderRead:
    agent = model_router.is_local_agent(body.kind)
    if agent:
        _require_local_brain()
        base_url = f"agent://{body.kind}"
        model = _agent_model(body.model)
    elif model_router.is_bridge_kind(body.kind):
        base_url = _bridge_url(body.base_url)
        model = _agent_model(body.model)
    else:
        if not body.base_url:
            raise HTTPException(422, "base_url_required")
        base_url = _base_url(body.base_url)
        model = body.model
        if not body.api_keys and not model_router.is_loopback_url(base_url):
            raise HTTPException(422, "api_key_required")
    _require_free_name(db, access, body.name)
    existing = model_router.workspace_providers(db, access.workspace_id)
    # An agent spends the user's own plan, so it goes ahead of paid keys.
    insert_at = len(existing)
    zero_cost = model_router.is_zero_cost_kind(body.kind)
    if zero_cost:
        insert_at = next(
            (i for i, item in enumerate(existing) if not model_router.is_zero_cost_kind(item.kind)),
            len(existing),
        )
    row = ModelProvider(
        id=new_id("mprov"),
        workspace_id=access.workspace_id,
        name=body.name,
        kind=body.kind,
        base_url=base_url,
        model=model,
        timeout=body.timeout
        or (local_agents.DEFAULT_TIMEOUT if zero_cost else model_router.DEFAULT_TIMEOUT),
        enabled=body.enabled,
    )
    for position, item in enumerate([*existing[:insert_at], row, *existing[insert_at:]]):
        if item.position != position:
            item.position = position
            item.updated_at = now_utc()
    db.add(row)
    db.flush()
    for secret in body.api_keys:
        _add_key(db, row, secret.get_secret_value())
    audit_access(db, access, "model_provider.created", f"{row.name} at {base_url}")
    db.commit()
    return _read(db, row)


@router.get("/local-agents", response_model=list[LocalAgentRead])
def list_local_agents(access: WorkspaceAccess = Depends(_admin)) -> list[LocalAgentRead]:
    """The coding agents installed on this machine; runs no prompt."""
    _require_local_brain()
    return [LocalAgentRead(**vars(local_agents.agent_status(kind))) for kind in local_agents.AGENTS]


@router.put("/order", response_model=list[ProviderRead])
def order_model_providers(
    body: ChainOrder,
    access: WorkspaceAccess = Depends(_admin),
    db: Session = Depends(get_db),
) -> list[ProviderRead]:
    rows = {row.id: row for row in model_router.workspace_providers(db, access.workspace_id)}
    if sorted(body.provider_ids) != sorted(rows):
        raise HTTPException(422, "order_must_list_every_provider_once")
    for position, provider_id in enumerate(body.provider_ids):
        rows[provider_id].position = position
        rows[provider_id].updated_at = now_utc()
    audit_access(
        db,
        access,
        "model_provider.reordered",
        " > ".join(rows[provider_id].name for provider_id in body.provider_ids),
    )
    db.commit()
    return list_model_providers(access, db)


@router.patch("/{provider_id}", response_model=ProviderRead)
def update_model_provider(
    provider_id: str,
    body: ProviderUpdate,
    access: WorkspaceAccess = Depends(_admin),
    db: Session = Depends(get_db),
) -> ProviderRead:
    row = _provider(db, access, provider_id)
    changes = body.model_dump(exclude_none=True)
    bridge = model_router.is_bridge_kind(changes.get("kind", row.kind))
    if bridge != model_router.is_bridge_kind(row.kind):
        raise HTTPException(422, "kind_change_between_bridge_and_other")
    agent = model_router.is_local_agent(changes.get("kind", row.kind))
    if agent != model_router.is_local_agent(row.kind):
        raise HTTPException(422, "kind_change_between_agent_and_url")
    if agent:
        if "base_url" in changes:
            raise HTTPException(422, "local_agent_has_no_base_url")
        if "kind" in changes:
            _require_local_brain()
            if changes["kind"] != row.kind and model_router.provider_keys(db, row):
                raise HTTPException(409, "remove_keys_before_changing_kind")
            changes["base_url"] = f"agent://{changes['kind']}"
        if "model" in changes:
            changes["model"] = _agent_model(changes["model"])
    elif bridge:
        if "base_url" in changes:
            changes["base_url"] = _bridge_url(changes["base_url"])
        if "model" in changes:
            changes["model"] = _agent_model(changes["model"])
    elif "base_url" in changes:
        changes["base_url"] = _base_url(changes["base_url"])
        if changes["base_url"] != row.base_url:
            # A stored key must never be sent somewhere it was not entered for.
            if model_router.provider_keys(db, row):
                raise HTTPException(409, "remove_keys_before_changing_base_url")
    if "name" in changes:
        _require_free_name(db, access, changes["name"], own_id=row.id)
    for name, value in changes.items():
        setattr(row, name, value)
    row.updated_at = now_utc()
    model_router.wake(row.id)
    audit_access(db, access, "model_provider.updated", f"{row.name}: {', '.join(changes)}")
    db.commit()
    return _read(db, row)


@router.delete("/{provider_id}", status_code=204)
def delete_model_provider(
    provider_id: str,
    access: WorkspaceAccess = Depends(_admin),
    db: Session = Depends(get_db),
) -> Response:
    row = _provider(db, access, provider_id)
    for key in model_router.provider_keys(db, row):
        db.delete(key)
    db.flush()
    db.delete(row)
    audit_access(db, access, "model_provider.deleted", row.name)
    db.commit()
    return Response(status_code=204)


@router.post("/{provider_id}/keys", response_model=ProviderRead, status_code=201)
def add_model_provider_key(
    provider_id: str,
    body: KeyCreate,
    access: WorkspaceAccess = Depends(_admin),
    db: Session = Depends(get_db),
) -> ProviderRead:
    row = _provider(db, access, provider_id)
    _add_key(db, row, body.api_key.get_secret_value(), body.label)
    audit_access(db, access, "model_provider.key_added", row.name)
    db.commit()
    return _read(db, row)


@router.delete("/{provider_id}/keys/{key_id}", status_code=204)
def delete_model_provider_key(
    provider_id: str,
    key_id: str,
    access: WorkspaceAccess = Depends(_admin),
    db: Session = Depends(get_db),
) -> Response:
    row = _provider(db, access, provider_id)
    key = db.get(ModelProviderKey, key_id)
    if key is None or key.provider_id != row.id:
        raise HTTPException(404, "model_provider_key_not_found")
    db.delete(key)
    audit_access(db, access, "model_provider.key_removed", row.name)
    db.commit()
    return Response(status_code=204)


@router.post("/{provider_id}/test", response_model=ProviderTest)
def test_model_provider(
    provider_id: str,
    access: WorkspaceAccess = Depends(_admin),
    db: Session = Depends(get_db),
) -> ProviderTest:
    """Send each key a fixed one-line prompt; no workspace text leaves."""
    if model_router.get_settings().strict_local:
        raise HTTPException(409, "strict_local")
    row = _provider(db, access, provider_id)
    endpoint = model_router.provider_endpoint(db, row)
    if endpoint is None:
        raise HTTPException(409, "no_usable_api_key")
    adapter = model_router.ADAPTERS[endpoint.kind]
    attempts: list[Attempt] = []
    for key in endpoint.keys or (model_router.ApiKey(None, ""),):
        try:
            adapter(endpoint, key.value, model_router.ChatRequest("Reply with JSON.", '{"ok":1}'))
        except model_router.EndpointError as exc:
            attempts.append(Attempt(key_id=key.id, ok=False, error=exc.code))
        else:
            model_router.wake(endpoint.id, key.id)
            attempts.append(Attempt(key_id=key.id, ok=True))
    audit_access(db, access, "model_provider.tested", row.name)
    db.commit()
    return ProviderTest(ok=any(item.ok for item in attempts), attempts=attempts)
