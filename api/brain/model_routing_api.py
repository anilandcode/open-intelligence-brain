"""Workspace-admin API for routing policy and draft completions."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, ConfigDict, FiniteFloat, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from .access import WorkspaceAccess, audit_access, require_scope, resolve_request_access
from .config import get_settings
from .database import get_db
from .model_router import ChatRequest
from .model_routing import (
    DEFAULT_MODE,
    RoutingMode,
    get_routing_policy,
    route_completion,
    set_routing_policy,
)
from .plugins.models import ModelProvider

router = APIRouter(prefix="/api/v1/model-routing", tags=["Model routing"])


class _RoutingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lead_provider_id: str | None = None
    worker_provider_id: str | None = None


class RoutingPolicyWrite(_RoutingRequest):
    mode: RoutingMode


class RoutingPolicyRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    mode: RoutingMode = DEFAULT_MODE
    lead_provider_id: str | None = None
    worker_provider_id: str | None = None
    updated_at: datetime | None = None

    @field_validator("updated_at")
    @classmethod
    def _as_utc(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)


class CompletionRequest(_RoutingRequest):
    system: str
    user: str
    temperature: FiniteFloat = 0.0
    json_mode: bool = False
    mode: RoutingMode | None = None


class _EndpointRead(BaseModel):
    endpoint_id: str | None
    endpoint_name: str
    model: str


class RoutingStepRead(_EndpointRead):
    role: Literal["direct", "plan", "work", "review"]


class RoutedCompletionRead(_EndpointRead):
    mode: RoutingMode
    text: str
    reviewed: bool
    steps: list[RoutingStepRead]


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
        raise HTTPException(403, "Only an owner or admin can use model routing")
    return access


def _validate_providers(db: Session, access: WorkspaceAccess, body: _RoutingRequest) -> None:
    provider_ids = {body.lead_provider_id, body.worker_provider_id} - {None}
    if not provider_ids:
        return
    found = set(
        db.scalars(
            select(ModelProvider.id).where(
                ModelProvider.workspace_id == access.workspace_id,
                ModelProvider.id.in_(provider_ids),
            )
        )
    )
    if found != provider_ids:
        raise HTTPException(404, "model_provider_not_found")


@router.get("")
def read_policy(
    access: WorkspaceAccess = Depends(_admin), db: Session = Depends(get_db)
) -> RoutingPolicyRead:
    policy = get_routing_policy(db, access.workspace_id)
    return RoutingPolicyRead() if policy is None else RoutingPolicyRead.model_validate(policy)


@router.put("")
def update_policy(
    body: RoutingPolicyWrite,
    access: WorkspaceAccess = Depends(_admin),
    db: Session = Depends(get_db),
) -> RoutingPolicyRead:
    _validate_providers(db, access, body)
    policy = set_routing_policy(
        db,
        access.workspace_id,
        mode=body.mode,
        lead_provider_id=body.lead_provider_id,
        worker_provider_id=body.worker_provider_id,
    )
    audit_access(db, access, "model_routing.updated", body.mode)
    db.commit()
    return RoutingPolicyRead.model_validate(policy)


@router.post("/complete")
def complete_request(
    body: CompletionRequest,
    access: WorkspaceAccess = Depends(_admin),
    db: Session = Depends(get_db),
) -> RoutedCompletionRead:
    """Complete caller-supplied text as a draft; a model review is not human approval."""
    if get_settings().strict_local:
        raise HTTPException(409, "strict_local")
    _validate_providers(db, access, body)
    result = route_completion(
        db,
        access.workspace_id,
        ChatRequest(body.system, body.user, body.temperature, body.json_mode),
        mode=body.mode,
        lead_provider_id=body.lead_provider_id,
        worker_provider_id=body.worker_provider_id,
    )
    if result is None:
        raise HTTPException(503, "no_usable_model_provider")
    completion = result.completion
    return RoutedCompletionRead(
        mode=result.mode,
        text=completion.text,
        endpoint_id=completion.endpoint_id,
        endpoint_name=completion.endpoint_name,
        model=completion.model,
        reviewed=result.reviewed,
        steps=[
            RoutingStepRead(
                role=step.role,
                endpoint_id=step.completion.endpoint_id,
                endpoint_name=step.completion.endpoint_name,
                model=step.completion.model,
            )
            for step in result.steps
        ],
    )
