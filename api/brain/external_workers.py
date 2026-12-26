"""Scoped lease and result transport for workers outside the orchestrator."""

import json
from datetime import datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator
from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session

from .access import SENSITIVITY_RANK, ReadScope, WorkspaceAccess
from .agents_registry import (
    ALLOWED_TOOL_CLASSES,
    FORBIDDEN_TOOL_CLASSES,
    lowest_sensitivity,
    validate_tool_classes,
)
from .jobs import _scope
from .models import AgentRun, RunAttempt, new_id, now_utc
from .orchestrator import (
    LEASE_SECONDS,
    OPEN,
    TERMINAL,
    RunDetail,
    _abandon_attempts,
    _authority,
    _caller_ceiling,
    _detail,
    _load,
    _not_found,
    _publish,
    _visible,
)
from .services import audit, aware_utc

WorkerID = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)]
LeaseSeconds = Annotated[int, Field(ge=10, le=600)]


class WorkerClaim(BaseModel):
    model_config = ConfigDict(extra="forbid")

    worker_id: WorkerID
    run_id: str | None = Field(default=None, min_length=1, max_length=32)
    limit: int = Field(default=1, ge=1, le=20)
    lease_seconds: LeaseSeconds = LEASE_SECONDS
    tool_classes: list[str] = Field(default_factory=list)

    @field_validator("tool_classes")
    @classmethod
    def restricted_tools(cls, value: list[str]) -> list[str]:
        validate_tool_classes(value)
        return value


class WorkerFence(BaseModel):
    model_config = ConfigDict(extra="forbid")

    worker_id: WorkerID
    fence_token: int = Field(ge=1)


class WorkerHeartbeat(WorkerFence):
    lease_seconds: LeaseSeconds = LEASE_SECONDS


def _forbidden_step(value: Any) -> bool:
    if isinstance(value, dict):
        for key, entry in value.items():
            if key == "tool_class" and isinstance(entry, str) and entry in FORBIDDEN_TOOL_CLASSES:
                return True
            if (
                key == "tool_classes"
                and isinstance(entry, list)
                and any(isinstance(name, str) and name in FORBIDDEN_TOOL_CLASSES for name in entry)
            ):
                return True
            if _forbidden_step(entry):
                return True
    if isinstance(value, list):
        return any(_forbidden_step(item) for item in value)
    return False


class WorkerResult(WorkerFence):
    idempotency_key: str = Field(min_length=1, max_length=80)
    status: Literal["completed", "failed"]
    stop_reason: str | None = Field(default=None, min_length=1, max_length=40)
    output: dict[str, Any]
    detail: str = ""
    steps: list[dict[str, Any]] = Field(default_factory=list)
    steps_used: int = Field(default=0, ge=0, le=2_147_483_647)
    spend_used: int = Field(default=0, ge=0, le=2_147_483_647)

    @field_validator("steps")
    @classmethod
    def restricted_steps(cls, steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
        json.dumps(steps, allow_nan=False)
        if _forbidden_step(steps):
            raise ValueError("A result step names a forbidden tool class")
        return steps

    @field_validator("output")
    @classmethod
    def publishable_output(cls, value: dict[str, Any]) -> dict[str, Any]:
        json.dumps(value, allow_nan=False)
        for key in ("draft", "verified_draft", "verdict"):
            if key in value and not isinstance(value[key], str):
                raise ValueError(f"output.{key} must be a string")
        if len(value.get("verdict", "")) > 200:
            raise ValueError("output.verdict must be at most 200 characters")
        for key in ("claims", "evidence", "open_questions"):
            if key in value and not isinstance(value[key], list):
                raise ValueError(f"output.{key} must be a list")
        if not all(isinstance(claim, dict) for claim in value.get("claims", [])):
            raise ValueError("output.claims must contain objects")
        return value


class WorkerLeaseRead(BaseModel):
    run_id: str
    job_id: str
    question: str
    agent_key: str
    fence_token: int
    lease_expires_at: datetime
    effective_max_sensitivity: str
    allowed_tool_classes: list[str]
    forbidden_tool_classes: list[str]
    run: RunDetail


class WorkerHeartbeatRead(BaseModel):
    run_id: str
    fence_token: int
    lease_expires_at: datetime
    status: Literal["running"] = "running"


def _principal(access: WorkspaceAccess) -> str:
    if access.credential_id:
        return f"key:{access.credential_id}"
    if access.grant_id:
        return f"grant:{access.grant_id}"
    return f"user:{access.actor_id}"


def _root_query(scope: ReadScope):
    return _visible(select(AgentRun).where(AgentRun.parent_run_id.is_(None)), scope)


def _root(db: Session, scope: ReadScope, run_id: str) -> AgentRun:
    root = db.scalar(
        _root_query(scope).where(AgentRun.id == run_id).execution_options(populate_existing=True)
    )
    if root is None:
        raise _not_found()
    return root


def _eligible(now: datetime):
    return (
        AgentRun.status.in_(OPEN),
        or_(AgentRun.lease_expires_at.is_(None), AgentRun.lease_expires_at < now),
    )


def _locked_lease(root: AgentRun, access: WorkspaceAccess, payload: WorkerFence, now: datetime):
    return (
        AgentRun.id == root.id,
        AgentRun.status == "running",
        AgentRun.leased_by == payload.worker_id,
        AgentRun.lease_principal == _principal(access),
        AgentRun.lease_fence_token == payload.fence_token,
        AgentRun.lease_expires_at >= now,
    )


def _lease_ceiling(scope: ReadScope, delegated: ReadScope) -> str:
    return lowest_sensitivity(_caller_ceiling(scope), _caller_ceiling(delegated))


def _require_operations(scope: ReadScope, *operations: str) -> None:
    try:
        for operation in operations:
            scope.require_scope(operation)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc


def _worker_detail(db: Session, root: AgentRun, scope: ReadScope, ceiling: str) -> RunDetail:
    tree: dict[str | None, list[AgentRun]] = {}
    for child in db.scalars(
        _visible(
            select(AgentRun).where(AgentRun.root_run_id == root.id, AgentRun.id != root.id),
            ReadScope(
                scope.workspace_id, scope.role, ceiling, operation_scopes=scope.operation_scopes
            ),
        )
        .order_by(AgentRun.ordinal)
        .execution_options(populate_existing=True)
    ):
        tree.setdefault(child.parent_run_id, []).append(child)
    return _detail(db, root, tree)


def _children_finished(db: Session, root_id: str, status: str, reason: str, now: datetime) -> None:
    db.execute(
        update(AgentRun)
        .where(AgentRun.root_run_id == root_id, AgentRun.id != root_id, AgentRun.status.in_(OPEN))
        .values(
            status=status,
            stop_reason=reason,
            leased_by=None,
            lease_expires_at=None,
            progress="",
            finished_at=now,
            updated_at=now,
        )
        .execution_options(synchronize_session=False)
    )


def _stop(
    db: Session, root: AgentRun, access: WorkspaceAccess, reason: str, now: datetime, *fence
) -> bool:
    stopped = db.execute(
        update(AgentRun)
        .where(AgentRun.id == root.id, AgentRun.status.in_(OPEN), *fence)
        .values(
            status="failed",
            stop_reason=reason,
            leased_by=None,
            lease_principal=None,
            lease_max_sensitivity=None,
            lease_expires_at=None,
            finished_at=now,
            updated_at=now,
        )
        .execution_options(synchronize_session=False)
    )
    if stopped.rowcount:
        _children_finished(db, root.id, "failed", reason, now)
        db.execute(
            update(RunAttempt)
            .where(
                RunAttempt.run_id.in_(select(AgentRun.id).where(AgentRun.root_run_id == root.id)),
                RunAttempt.status == "running",
            )
            .values(status="failed", detail=reason, finished_at=now)
            .execution_options(synchronize_session=False)
        )
        audit(db, root.workspace_id, "agent_run.failed", "agent_run", root.id, reason, actor=access)
    return bool(stopped.rowcount)


def claim(db: Session, access: WorkspaceAccess, payload: WorkerClaim) -> list[WorkerLeaseRead]:
    scope = _scope(db, access)
    requested = _root(db, scope, payload.run_id) if payload.run_id is not None else None
    _require_operations(scope, "turns:execute", "brain:read")
    if requested is not None:
        candidates = [requested]
    else:
        candidates = db.scalars(
            _root_query(scope)
            .where(*_eligible(now_utc()))
            .order_by(AgentRun.created_at, AgentRun.id)
        ).all()

    leases = []
    for root in candidates:
        if _load(root.routing_json).get("external"):
            continue
        now = now_utc()
        expires = aware_utc(root.lease_expires_at)
        eligible = root.status in OPEN and (expires is None or expires < now)
        if not eligible and requested is None:
            continue
        fence = (*_eligible(now), AgentRun.lease_fence_token == root.lease_fence_token)
        delegated = _authority(db, root)
        if delegated is None or not delegated.permitted:
            if requested is not None:
                _stop(db, root, access, "access_revoked", now)
                db.commit()
                raise HTTPException(status_code=403, detail="Delegated access was revoked")
            _stop(db, root, access, "access_revoked", now, *fence)
            continue
        if not eligible:
            continue
        ceiling = _lease_ceiling(scope, delegated)
        if root.attempt_count >= root.max_attempts:
            _stop(db, root, access, "attempts_exhausted", now, *fence)
            continue
        expiry = now + timedelta(seconds=payload.lease_seconds)
        claimed = db.execute(
            update(AgentRun)
            .where(AgentRun.id == root.id, *fence)
            .values(
                status="running",
                leased_by=payload.worker_id,
                lease_principal=_principal(access),
                lease_max_sensitivity=ceiling,
                lease_fence_token=AgentRun.lease_fence_token + 1,
                lease_expires_at=expiry,
                attempt_count=AgentRun.attempt_count + 1,
                started_at=func.coalesce(AgentRun.started_at, now),
                updated_at=now,
            )
            .execution_options(synchronize_session=False)
        )
        if not claimed.rowcount:
            continue
        _abandon_attempts(db, select(AgentRun.id).where(AgentRun.root_run_id == root.id), now)
        root = _root(db, scope, root.id)
        db.add(
            RunAttempt(
                id=new_id("att"),
                run_id=root.id,
                number=root.attempt_count,
                worker_id=payload.worker_id,
                started_at=now,
            )
        )
        leases.append(
            WorkerLeaseRead(
                run_id=root.id,
                job_id=root.job_id,
                question=root.question,
                agent_key=root.agent_key,
                fence_token=root.lease_fence_token,
                lease_expires_at=expiry,
                effective_max_sensitivity=ceiling,
                allowed_tool_classes=sorted(ALLOWED_TOOL_CLASSES),
                forbidden_tool_classes=sorted(FORBIDDEN_TOOL_CLASSES),
                run=_worker_detail(db, root, scope, ceiling),
            )
        )
        if len(leases) == payload.limit:
            break
    db.commit()
    return leases


def _current_authority(
    db: Session, root: AgentRun, scope: ReadScope, access: WorkspaceAccess, payload: WorkerFence
) -> tuple[ReadScope, str]:
    delegated = _authority(db, root)
    now = now_utc()
    if delegated is None or not delegated.permitted:
        _stop(db, root, access, "access_revoked", now)
        db.commit()
        raise HTTPException(status_code=403, detail="Delegated access was revoked")
    ceiling = _lease_ceiling(scope, delegated)
    if root.lease_max_sensitivity is None:
        return delegated, ceiling
    if SENSITIVITY_RANK[ceiling] < SENSITIVITY_RANK[root.lease_max_sensitivity]:
        stopped = _stop(
            db, root, access, "access_revoked", now, *_locked_lease(root, access, payload, now)
        )
        if stopped:
            db.commit()
            raise HTTPException(status_code=403, detail="Delegated sensitivity was reduced")
        if (
            root.status in TERMINAL
            and isinstance(payload, WorkerResult)
            and _duplicate_result(db, root, access, payload)
        ):
            raise HTTPException(status_code=403, detail="Delegated sensitivity was reduced")
        raise _stale()
    return delegated, root.lease_max_sensitivity


def _stale() -> HTTPException:
    return HTTPException(status_code=409, detail="Worker lease is no longer held")


def heartbeat(
    db: Session, access: WorkspaceAccess, run_id: str, payload: WorkerHeartbeat
) -> WorkerHeartbeatRead:
    scope = _scope(db, access)
    root = _root(db, scope, run_id)
    _require_operations(scope, "turns:execute", "brain:read")
    _current_authority(db, root, scope, access, payload)
    now = now_utc()
    expiry = now + timedelta(seconds=payload.lease_seconds)
    renewed = db.execute(
        update(AgentRun)
        .where(*_locked_lease(root, access, payload, now))
        .values(lease_expires_at=expiry, updated_at=now)
        .execution_options(synchronize_session=False)
    )
    if not renewed.rowcount:
        raise _stale()
    db.commit()
    return WorkerHeartbeatRead(
        run_id=run_id, fence_token=payload.fence_token, lease_expires_at=expiry
    )


def _duplicate_result(db: Session, root: AgentRun, access: WorkspaceAccess, payload: WorkerResult):
    return (
        root.status in TERMINAL
        and root.result_idempotency_key == payload.idempotency_key
        and root.lease_principal == _principal(access)
        and root.lease_fence_token == payload.fence_token
        and db.scalar(
            select(RunAttempt.worker_id).where(
                RunAttempt.run_id == root.id, RunAttempt.number == root.attempt_count
            )
        )
        == payload.worker_id
    )


def submit_result(
    db: Session, access: WorkspaceAccess, run_id: str, payload: WorkerResult
) -> RunDetail:
    scope = _scope(db, access)
    root = _root(db, scope, run_id)
    _require_operations(scope, "turns:execute", "brain:read", "memory:write")
    delegated, ceiling = _current_authority(db, root, scope, access, payload)
    _require_operations(delegated, "memory:write")
    if _duplicate_result(db, root, access, payload):
        return _worker_detail(db, root, scope, ceiling)
    now = now_utc()
    reason = payload.stop_reason or ("done" if payload.status == "completed" else "worker_failed")
    submitted = db.execute(
        update(AgentRun)
        .where(*_locked_lease(root, access, payload, now))
        .values(
            status=payload.status,
            stop_reason=reason,
            output_json=json.dumps(payload.output),
            steps_used=payload.steps_used,
            spend_used=payload.spend_used,
            result_idempotency_key=payload.idempotency_key,
            leased_by=None,
            lease_expires_at=None,
            finished_at=now,
            updated_at=now,
        )
        .execution_options(synchronize_session=False)
    )
    if not submitted.rowcount:
        root = _root(db, scope, run_id)
        delegated, ceiling = _current_authority(db, root, scope, access, payload)
        _require_operations(delegated, "memory:write")
        if _duplicate_result(db, root, access, payload):
            return _worker_detail(db, root, scope, ceiling)
        raise _stale()
    _children_finished(db, run_id, "skipped", reason, now)
    db.execute(
        update(RunAttempt)
        .where(
            RunAttempt.run_id == run_id,
            RunAttempt.number == root.attempt_count,
            RunAttempt.status == "running",
        )
        .values(
            status=payload.status,
            detail=payload.detail or reason,
            steps_json=json.dumps(payload.steps),
            finished_at=now,
        )
        .execution_options(synchronize_session=False)
    )
    try:
        _publish(db, root, {**payload.output, "verdict": "unverified"}, delegated)
    except PermissionError as exc:
        db.rollback()
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    audit(
        db,
        root.workspace_id,
        f"agent_run.{payload.status}",
        "agent_run",
        run_id,
        reason,
        actor=access,
    )
    result = _worker_detail(db, _root(db, scope, run_id), scope, ceiling)
    db.commit()
    return result
