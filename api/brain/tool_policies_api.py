"""Admin API for workspace-scoped provider tool policies."""

from __future__ import annotations

import json

from fastapi import APIRouter, Depends, Header, HTTPException, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from .access import WorkspaceAccess, audit_access, require_scope, resolve_request_access
from .database import get_db
from .models import new_id
from .plugins.models import ToolPolicy
from .plugins_schemas import ToolPolicyCreate, ToolPolicyRead, ToolPolicyUpdate

router = APIRouter(prefix="/api/v1/tool-policies", tags=["Tool policies"])


def _resolve_access(
    db: Session = Depends(get_db),
    x_brain_token: str = Header(""),
    x_brain_session: str = Header(""),
    x_brain_workspace: str | None = Header(None),
) -> WorkspaceAccess:
    return resolve_request_access(db, x_brain_token, x_brain_session, x_brain_workspace)


def _require_person_admin(access: WorkspaceAccess) -> None:
    require_scope(access, "admin")
    if not access.can_administer:
        raise HTTPException(403, "Only an owner or admin can manage tool policies")
    if access.actor_kind != "user" or not access.actor_id:
        raise HTTPException(403, "only_a_person_can_manage_tool_policies")


def _read(row: ToolPolicy) -> ToolPolicyRead:
    return ToolPolicyRead(
        id=row.id,
        name=row.name,
        tool_pattern=row.tool_pattern,
        effect=row.effect,
        recipient_domains=(
            json.loads(row.recipient_domains) if row.recipient_domains is not None else None
        ),
        applies_to=row.applies_to,
        enabled=row.enabled,
        created_by=row.created_by,
        created_at=row.created_at,
    )


def _set_domains(row: ToolPolicy, domains: list[str] | None) -> None:
    row.recipient_domains = json.dumps(domains) if domains is not None else None


@router.get("", response_model=list[ToolPolicyRead])
def list_tool_policies(
    access: WorkspaceAccess = Depends(_resolve_access),
    db: Session = Depends(get_db),
) -> list[ToolPolicyRead]:
    _require_person_admin(access)
    rows = db.scalars(
        select(ToolPolicy)
        .where(ToolPolicy.workspace_id == access.workspace_id)
        .order_by(ToolPolicy.created_at, ToolPolicy.id)
    ).all()
    audit_access(db, access, "tool_policy.listed", f"{len(rows)} policies")
    db.commit()
    return [_read(row) for row in rows]


@router.post("", response_model=ToolPolicyRead, status_code=201)
def create_tool_policy(
    body: ToolPolicyCreate,
    access: WorkspaceAccess = Depends(_resolve_access),
    db: Session = Depends(get_db),
) -> ToolPolicyRead:
    _require_person_admin(access)
    row = ToolPolicy(
        id=new_id("tpl"),
        workspace_id=access.workspace_id,
        name=body.name.strip(),
        tool_pattern=body.tool_pattern,
        effect=body.effect,
        applies_to=body.applies_to,
        enabled=body.enabled,
        created_by=access.actor_id or "",
    )
    _set_domains(row, body.recipient_domains)
    db.add(row)
    audit_access(db, access, "tool_policy.created", f"{row.name}: {row.tool_pattern}")
    db.commit()
    db.refresh(row)
    return _read(row)


@router.patch("/{policy_id}", response_model=ToolPolicyRead)
def update_tool_policy(
    policy_id: str,
    body: ToolPolicyUpdate,
    access: WorkspaceAccess = Depends(_resolve_access),
    db: Session = Depends(get_db),
) -> ToolPolicyRead:
    _require_person_admin(access)
    row = db.scalar(
        select(ToolPolicy).where(
            ToolPolicy.id == policy_id,
            ToolPolicy.workspace_id == access.workspace_id,
        )
    )
    if row is None:
        raise HTTPException(404, "tool_policy_not_found")
    changes = body.model_dump(exclude_unset=True)
    for field in ("name", "tool_pattern", "effect", "applies_to", "enabled"):
        if field in changes and changes[field] is not None:
            value = changes[field]
            setattr(row, field, value.strip() if field == "name" else value)
    if "recipient_domains" in changes:
        _set_domains(row, changes["recipient_domains"])
    audit_access(db, access, "tool_policy.updated", f"{row.name}: {row.tool_pattern}")
    db.commit()
    db.refresh(row)
    return _read(row)


@router.delete("/{policy_id}", status_code=204)
def delete_tool_policy(
    policy_id: str,
    access: WorkspaceAccess = Depends(_resolve_access),
    db: Session = Depends(get_db),
) -> Response:
    _require_person_admin(access)
    row = db.scalar(
        select(ToolPolicy).where(
            ToolPolicy.id == policy_id,
            ToolPolicy.workspace_id == access.workspace_id,
        )
    )
    if row is None:
        raise HTTPException(404, "tool_policy_not_found")
    audit_access(db, access, "tool_policy.deleted", f"{row.name}: {row.tool_pattern}")
    db.delete(row)
    db.commit()
    return Response(status_code=204)
