"""Durable multi-agent runs over a shared job.

A dispatch stores a root run and one child per planned agent. Everything a
worker needs to continue is in those rows: a restart re-claims the root when
its lease lapses and resumes at the first unfinished child. Every write a
worker makes is fenced on still holding the root's lease, so a second delivery
or a cancelled run can never land a second result.

Agents read approved knowledge through a `ReadScope` narrowed to what the
caller, the job and the agent definition all allow. They cannot approve,
write canonical knowledge, or perform an external write.
"""

from __future__ import annotations

import json
import time
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .access import (
    SENSITIVITY_RANK,
    ReadScope,
    WorkspaceAccess,
    read_actor,
    require_scope,
    set_workspace_context,
)
from .agents_registry import (
    BUILTIN_AGENTS,
    EXTERNAL_AGENTS,
    FORBIDDEN_TOOL_CLASSES,
    ORCHESTRATOR,
    BudgetExhausted,
    BudgetLedger,
    RouteRefused,
    RunContext,
    decompose,
    ensure_builtin_agents,
    lowest_sensitivity,
    merge_research,
    route,
)
from .credentials import api_credential_is_active, credential_scopes
from .database import SessionLocal
from .jobs import _read_job, _scope
from .models import (
    AgentDefinition,
    AgentRun,
    ApiCredential,
    Job,
    JobArtifact,
    JobCheckpoint,
    RunAttempt,
    User,
    WorkspaceGrant,
    WorkspaceMember,
    new_id,
    now_utc,
)
from .services import audit, aware_utc

OPEN = ("pending", "running")
TERMINAL = ("completed", "failed", "cancelled", "skipped")
LEASE_SECONDS = 120
MAX_FANOUT = 8
# A root parked on an outside worker carries this in `leased_by`. It is
# re-checked this often so an expired lease or a passed deadline is noticed.
WAITING = "waiting:external"
WAIT_POLL_SECONDS = 15

ClientLabel = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]


class RunCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    job_id: str = Field(min_length=1, max_length=32)
    question: str | None = Field(default=None, max_length=4_000)
    agent: str = Field(default="auto", max_length=40)
    client: ClientLabel = "api"
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=80)
    step_budget: int = Field(default=24, ge=1, le=64)
    time_budget_seconds: int = Field(default=120, ge=1, le=3_600)
    spend_budget: int = Field(default=20_000, ge=1, le=200_000)
    fanout_budget: int = Field(default=3, ge=1, le=MAX_FANOUT)
    max_attempts: int = Field(default=3, ge=1, le=10)
    # Steps to hand to an outside worker instead of the built-in agent.
    external_agents: list[Literal["researcher", "summarizer"]] = Field(
        default_factory=list, max_length=2
    )
    # Only a worker identifying as this client may take them. None means any.
    external_client: ClientLabel | None = None
    # Run the step built in if no outside worker takes it within this long.
    external_claim_timeout_seconds: int | None = Field(default=None, ge=1, le=3_600)
    parallelism: int = Field(default=4, ge=1, le=MAX_FANOUT)


class AttemptRead(BaseModel):
    number: int
    worker_id: str
    status: str
    detail: str
    steps: list[dict[str, Any]]
    started_at: datetime
    finished_at: datetime | None


class RunRead(BaseModel):
    id: str
    job_id: str
    parent_run_id: str | None
    ordinal: int
    depth: int
    agent_key: str
    agent_version: int
    executor: str
    assigned_client: str | None
    leased_by: str | None
    lease_expires_at: datetime | None
    offered_at: datetime | None
    heartbeat_at: datetime | None
    progress: str
    parallelism: int
    status: str
    stop_reason: str
    question: str
    max_sensitivity: str
    requested_by: str
    client: str
    step_budget: int
    steps_used: int
    time_budget_seconds: int
    spend_budget: int
    spend_used: int
    fanout_budget: int
    max_attempts: int
    attempt_count: int
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


class RunDetail(RunRead):
    routing: dict[str, Any]
    output: dict[str, Any]
    attempts: list[AttemptRead]
    children: list[RunDetail]


class AgentRead(BaseModel):
    key: str
    version: int
    name: str
    description: str
    builtin: bool
    enabled: bool
    capabilities: list[str]
    tool_classes: list[str]
    forbidden_tool_classes: list[str]
    max_sensitivity: str
    step_budget: int
    requires: list[str]
    external_allowed: bool


class AgentUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool | None = None
    external_allowed: bool | None = None
    max_sensitivity: Literal["public", "internal", "private"] | None = None


class DeliveryCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool_name: str = Field(min_length=1, max_length=64)
    account_alias: str = Field(default="", max_length=63)
    connection_id: str | None = Field(default=None, max_length=64)
    payload: dict[str, Any] = Field(default_factory=dict)
    draft_field: str = Field(default="text", min_length=1, max_length=40)


def _not_found() -> HTTPException:
    return HTTPException(status_code=404, detail="Agent run not found")


def _load(value: str) -> Any:
    try:
        return json.loads(value or "{}")
    except ValueError:
        return {}


def _visible(statement, scope: ReadScope):
    """Runs the caller may see: same workspace, within their sensitivity."""
    return statement.where(
        AgentRun.workspace_id == scope.workspace_id,
        AgentRun.max_sensitivity.in_(scope.permitted),
    )


def _read(run: AgentRun) -> RunRead:
    return RunRead.model_validate(run, from_attributes=True)


def _detail(
    db: Session, run: AgentRun, tree: dict[str | None, list[AgentRun]] | None = None
) -> RunDetail:
    if tree is None:
        tree = {}
        for row in db.scalars(
            select(AgentRun)
            .where(AgentRun.root_run_id == (run.root_run_id or run.id), AgentRun.id != run.id)
            .order_by(AgentRun.ordinal)
            .execution_options(populate_existing=True)
        ):
            tree.setdefault(row.parent_run_id, []).append(row)
    attempts = db.scalars(
        select(RunAttempt).where(RunAttempt.run_id == run.id).order_by(RunAttempt.number)
    )
    return RunDetail(
        **_read(run).model_dump(),
        routing=_load(run.routing_json),
        output=_load(run.output_json),
        attempts=[
            AttemptRead(
                number=a.number,
                worker_id=a.worker_id,
                status=a.status,
                detail=a.detail,
                steps=_load(a.steps_json) or [],
                started_at=a.started_at,
                finished_at=a.finished_at,
            )
            for a in attempts
        ],
        children=[_detail(db, child, tree) for child in tree.get(run.id, [])],
    )


def _children(db: Session, root_id: str) -> list[AgentRun]:
    return list(
        db.scalars(
            select(AgentRun)
            .where(AgentRun.parent_run_id == root_id)
            .order_by(AgentRun.ordinal)
            .execution_options(populate_existing=True)
        )
    )


def _agent_read(row: AgentDefinition) -> AgentRead:
    builtin = BUILTIN_AGENTS.get(row.key)
    return AgentRead(
        key=row.key,
        version=row.version,
        name=row.name,
        description=row.description,
        builtin=row.builtin,
        enabled=row.enabled,
        capabilities=_load(row.capabilities_json) or [],
        tool_classes=_load(row.tool_classes_json) or [],
        forbidden_tool_classes=sorted(FORBIDDEN_TOOL_CLASSES),
        max_sensitivity=row.max_sensitivity,
        step_budget=row.step_budget,
        requires=list(builtin.requires) if builtin else [],
        external_allowed=bool(row.external_allowed) and row.key in EXTERNAL_AGENTS,
    )


def list_agents(db: Session, access: WorkspaceAccess) -> list[AgentRead]:
    scope = _scope(db, access)
    require_scope(access, "turns:read")
    rows = ensure_builtin_agents(db, scope.workspace_id)
    db.commit()
    return [_agent_read(rows[key]) for key in BUILTIN_AGENTS]


def update_agent(db: Session, access: WorkspaceAccess, key: str, payload: AgentUpdate) -> AgentRead:
    """Disable an agent or lower what it may read. Admins only."""
    scope = _scope(db, access)
    if not access.can_administer:
        raise HTTPException(status_code=403, detail="Only an admin can change an agent")
    rows = ensure_builtin_agents(db, scope.workspace_id)
    row = rows.get(key)
    if row is None:
        raise HTTPException(status_code=404, detail="Agent not found")
    if payload.enabled is not None:
        row.enabled = payload.enabled
    if payload.max_sensitivity is not None:
        row.max_sensitivity = payload.max_sensitivity
    if payload.external_allowed is not None:
        if payload.external_allowed and key not in EXTERNAL_AGENTS:
            raise HTTPException(
                status_code=422, detail=f"{row.name} always runs built in; it cannot be handed out"
            )
        row.external_allowed = payload.external_allowed
    row.updated_at = now_utc()
    audit(
        db,
        scope.workspace_id,
        "agent.updated",
        "agent_definition",
        row.id,
        f"{key} enabled={row.enabled} max_sensitivity={row.max_sensitivity}",
        actor=access,
    )
    db.commit()
    return _agent_read(row)


def _caller_ceiling(scope: ReadScope) -> str:
    return max(scope.permitted, key=lambda value: SENSITIVITY_RANK[value])


def dispatch_run(db: Session, access: WorkspaceAccess, payload: RunCreate) -> RunDetail:
    """Plan a run for a job and queue it. The same idempotency key returns the same run."""
    scope = _scope(db, access)
    job = _read_job(db, scope, payload.job_id)
    require_scope(access, "memory:read")
    require_scope(access, "turns:execute")
    if not scope.permitted:
        raise _not_found()
    question = (payload.question or job.goal).strip()
    if payload.idempotency_key:
        existing = db.scalar(
            select(AgentRun).where(
                AgentRun.workspace_id == scope.workspace_id,
                AgentRun.idempotency_key == payload.idempotency_key,
            )
        )
        if existing is not None:
            return _duplicate(db, scope, existing, job.id, question)
    definitions = ensure_builtin_agents(db, scope.workspace_id)
    try:
        chosen = route(
            payload.agent, question, {key: row.enabled for key, row in definitions.items()}
        )
    except RouteRefused as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    plan = list(chosen.plan)
    routing = chosen.record(payload.agent)
    if len(plan) > payload.fanout_budget:
        dropped = plan[payload.fanout_budget :]
        plan = plan[: payload.fanout_budget]
        routing["plan"] = plan
        routing["fallbacks"].append(
            f"fanout_budget: {', '.join(dropped)} not dispatched (limit {payload.fanout_budget})"
        )
    # A step leaves the built-in worker only when the caller asked and an admin
    # allows it; every refusal is recorded rather than silently ignored.
    external = []
    for key in dict.fromkeys(payload.external_agents):
        if key not in plan:
            routing["fallbacks"].append(f"{key}_external: not in the plan; nothing was handed out")
        elif not definitions[key].external_allowed:
            routing["fallbacks"].append(
                f"{key}_external_disabled: an admin keeps this agent built in"
            )
        else:
            external.append(key)
    if external:
        routing["external"] = {
            "agents": external,
            "client": payload.external_client,
            "claim_timeout_seconds": payload.external_claim_timeout_seconds,
        }
    # Each sub-question is an independent read, so it gets its own sub-run.
    parts = decompose(question) if "researcher" in plan else []
    if len(parts) > payload.fanout_budget:
        routing["fallbacks"].append(
            f"fanout_budget: {len(parts)} sub-questions researched in one run "
            f"(limit {payload.fanout_budget})"
        )
        parts = []
    if len(parts) > 1:
        routing["parallel"] = {"sub_runs": len(parts), "parallelism": payload.parallelism}
    else:
        parts = []
    # Authority is what the caller, the job and each agent all allow. None of
    # it comes from the request body or from anything a model wrote.
    ceiling = lowest_sensitivity(_caller_ceiling(scope), job.sensitivity)
    now = now_utc()
    shared: dict[str, Any] = {
        "workspace_id": scope.workspace_id,
        "job_id": job.id,
        "question": question,
        "role": access.role,
        "credential_id": access.credential_id,
        "user_id": access.actor_id if access.actor_kind == "user" else None,
        "dispatch_grant_id": access.grant_id,
        "requested_by": read_actor(access),
        "client": payload.client,
        "time_budget_seconds": payload.time_budget_seconds,
        "spend_budget": payload.spend_budget,
        "fanout_budget": payload.fanout_budget,
        "max_attempts": payload.max_attempts,
        "parallelism": payload.parallelism,
        "created_at": now,
        "updated_at": now,
    }
    root = AgentRun(
        id=new_id("run"),
        agent_key=ORCHESTRATOR,
        agent_version=1,
        idempotency_key=payload.idempotency_key,
        max_sensitivity=ceiling,
        step_budget=payload.step_budget,
        routing_json=json.dumps(routing),
        **shared,
    )
    root.root_run_id = root.id
    db.add(root)
    try:
        db.flush()
    except IntegrityError:
        # Two deliveries of the same request raced; the first one won.
        db.rollback()
        existing = db.scalar(
            select(AgentRun).where(
                AgentRun.workspace_id == scope.workspace_id,
                AgentRun.idempotency_key == payload.idempotency_key,
            )
        )
        if existing is None:
            raise
        return _duplicate(db, scope, existing, payload.job_id, question)
    for ordinal, key in enumerate(plan):
        definition = definitions[key]
        fanned = key == "researcher" and bool(parts)
        outside = {
            "executor": "external" if key in external else "builtin",
            "assigned_client": payload.external_client if key in external else None,
        }
        step = {
            "agent_key": key,
            "agent_version": definition.version,
            "max_sensitivity": lowest_sensitivity(ceiling, definition.max_sensitivity),
            "step_budget": definition.step_budget,
        }
        child = AgentRun(
            id=new_id("run"),
            parent_run_id=root.id,
            root_run_id=root.id,
            ordinal=ordinal,
            depth=1,
            **step,
            # A fanned-out step only merges its sub-runs; they carry the work.
            **({} if fanned else outside),
            **shared,
        )
        db.add(child)
        if fanned:
            db.flush()
            for index, part in enumerate(parts):
                db.add(
                    AgentRun(
                        id=new_id("run"),
                        parent_run_id=child.id,
                        root_run_id=root.id,
                        ordinal=index,
                        depth=2,
                        **step,
                        **outside,
                        **{**shared, "question": part},
                    )
                )
    audit(
        db,
        scope.workspace_id,
        "agent_run.dispatched",
        "agent_run",
        root.id,
        f"job={job.id} plan={','.join(plan)} rule={chosen.rule}",
        actor=access,
    )
    db.commit()
    return _detail(db, root)


def _duplicate(
    db: Session, scope: ReadScope, existing: AgentRun, job_id: str, question: str
) -> RunDetail:
    if existing.job_id != job_id or existing.question != question:
        raise HTTPException(
            status_code=409, detail="This idempotency key was used for a different request"
        )
    if existing.max_sensitivity not in scope.permitted:
        raise _not_found()
    return _detail(db, existing)


def _read_root(db: Session, scope: ReadScope, run_id: str) -> AgentRun:
    run = db.scalar(
        _visible(select(AgentRun).where(AgentRun.id == run_id), scope).execution_options(
            populate_existing=True
        )
    )
    if run is None:
        raise _not_found()
    if run.parent_run_id:
        run = db.scalar(_visible(select(AgentRun).where(AgentRun.id == run.root_run_id), scope))
        if run is None:
            raise _not_found()
    return run


def inspect_run(db: Session, access: WorkspaceAccess, run_id: str) -> RunDetail:
    """The whole run tree for the root that `run_id` belongs to."""
    scope = _scope(db, access)
    root = _read_root(db, scope, run_id)
    require_scope(access, "turns:read")
    return _detail(db, root)


def list_runs(
    db: Session, access: WorkspaceAccess, limit: int = 30, job_id: str | None = None
) -> list[RunDetail]:
    scope = _scope(db, access)
    require_scope(access, "turns:read")
    statement = _visible(select(AgentRun).where(AgentRun.parent_run_id.is_(None)), scope)
    if job_id:
        statement = statement.where(AgentRun.job_id == job_id)
    roots = db.scalars(statement.order_by(AgentRun.created_at.desc(), AgentRun.id).limit(limit))
    return [_detail(db, root) for root in roots]


def cancel_run(db: Session, access: WorkspaceAccess, run_id: str) -> RunDetail:
    """Stop a run and every child that has not finished. Safe to repeat."""
    scope = _scope(db, access)
    root = _read_root(db, scope, run_id)
    require_scope(access, "turns:execute")
    now = now_utc()
    stopped = db.execute(
        update(AgentRun)
        .where(AgentRun.id == root.id, AgentRun.status.in_(OPEN))
        .values(
            status="cancelled",
            stop_reason="cancelled_by_user",
            leased_by=None,
            lease_principal=None,
            lease_max_sensitivity=None,
            lease_expires_at=None,
            progress="",
            finished_at=now,
            updated_at=now,
        )
        .execution_options(synchronize_session=False)
    )
    if stopped.rowcount:
        db.execute(
            update(AgentRun)
            .where(
                AgentRun.root_run_id == root.id, AgentRun.id != root.id, AgentRun.status.in_(OPEN)
            )
            .values(
                status="cancelled",
                stop_reason="cancelled_by_user",
                leased_by=None,
                lease_expires_at=None,
                progress="",
                finished_at=now,
                updated_at=now,
            )
            .execution_options(synchronize_session=False)
        )
        db.execute(
            update(RunAttempt)
            .where(
                RunAttempt.run_id.in_(select(AgentRun.id).where(AgentRun.root_run_id == root.id)),
                RunAttempt.status == "running",
            )
            .values(status="cancelled", detail="The run was cancelled.", finished_at=now)
            .execution_options(synchronize_session=False)
        )
        audit(db, scope.workspace_id, "agent_run.cancelled", "agent_run", root.id, actor=access)
    db.commit()
    db.expire_all()
    root = _read_root(db, scope, root.id)
    return _detail(db, root)


def stage_delivery(
    db: Session, access: WorkspaceAccess, run_id: str, payload: DeliveryCreate
) -> dict[str, Any]:
    """Queue a verified draft as an external write for a person to approve.

    This only ever creates a pending `StagedAction` through the same path a
    person's client uses. Nothing here, and no agent, can execute it.
    """
    from .connections_api import stage_action
    from .connections_schemas import StagedActionCreate

    scope = _scope(db, access)
    root = _read_root(db, scope, run_id)
    require_scope(access, "turns:read")
    output = _load(root.output_json)
    draft = output.get("verified_draft") or ""
    if (
        root.status != "completed"
        or root.result_idempotency_key is not None
        or output.get("verdict") not in ("pass", "partial")
        or not draft
    ):
        raise HTTPException(
            status_code=409, detail="Only a completed run with verified claims can be delivered"
        )
    staged = stage_action(
        StagedActionCreate(
            tool_name=payload.tool_name,
            account_alias=payload.account_alias,
            connection_id=payload.connection_id,
            payload={**payload.payload, payload.draft_field: draft},
        ),
        access,
        db,
    )
    result = staged.model_dump(mode="json")
    output.setdefault("staged_actions", []).append(
        {"id": result["id"], "tool_name": payload.tool_name, "status": result["status"]}
    )
    db.execute(
        update(AgentRun).where(AgentRun.id == root.id).values(output_json=json.dumps(output))
    )
    db.commit()
    return result


# ---------------------------------------------------------------------------
# Execution. Nothing below takes a caller: it acts on the authority stored on
# the run, re-checked against the credential or membership as it stands now.
# ---------------------------------------------------------------------------


class _Lost(Exception):
    """The worker no longer owns the run: cancelled, or another worker took it."""


@dataclass(frozen=True)
class _WorkerLease:
    worker_id: str
    fence_token: int


def _claim_local_runs(db: Session, worker_id: str, limit: int) -> list[tuple[str, _WorkerLease]]:
    """Lease root runs that are queued, or whose worker stopped renewing."""
    now = now_utc()
    candidates = db.scalars(
        select(AgentRun.id)
        .where(
            AgentRun.parent_run_id.is_(None),
            AgentRun.status.in_(OPEN),
            or_(AgentRun.lease_expires_at.is_(None), AgentRun.lease_expires_at < now),
        )
        .order_by(AgentRun.created_at)
        .limit(limit)
    ).all()
    claimed = []
    for run_id in candidates:
        token = db.scalar(
            update(AgentRun)
            .where(
                AgentRun.id == run_id,
                AgentRun.status.in_(OPEN),
                or_(AgentRun.lease_expires_at.is_(None), AgentRun.lease_expires_at < now),
            )
            .values(
                status="running",
                leased_by=worker_id,
                lease_fence_token=AgentRun.lease_fence_token + 1,
                lease_principal=None,
                lease_max_sensitivity=None,
                lease_expires_at=now + timedelta(seconds=LEASE_SECONDS),
                started_at=func.coalesce(AgentRun.started_at, now),
                updated_at=now,
            )
            .returning(AgentRun.lease_fence_token)
            .execution_options(synchronize_session=False)
        )
        if token is not None:
            _abandon_attempts(db, select(AgentRun.id).where(AgentRun.id == run_id), now)
            claimed.append((run_id, _WorkerLease(worker_id, token)))
    db.commit()
    return claimed


def claim_runs(db: Session, worker_id: str, limit: int = 5) -> list[str]:
    return [run_id for run_id, _ in _claim_local_runs(db, worker_id, limit)]


def _abandon_attempts(db: Session, run_ids, now: datetime) -> None:
    db.execute(
        update(RunAttempt)
        .where(RunAttempt.run_id.in_(run_ids), RunAttempt.status == "running")
        .values(
            status="abandoned",
            detail="The worker stopped before finishing; the run was redelivered.",
            finished_at=now,
        )
        .execution_options(synchronize_session=False)
    )


def _hold(db: Session, root_id: str, lease: _WorkerLease) -> None:
    """Renew the lease, or raise if this worker no longer owns the run.

    The update locks the root row until the surrounding transaction commits,
    so a cancel or a takeover cannot interleave with the write that follows.
    """
    now = now_utc()
    held = db.execute(
        update(AgentRun)
        .where(
            AgentRun.id == root_id,
            AgentRun.status == "running",
            AgentRun.leased_by == lease.worker_id,
            AgentRun.lease_principal.is_(None),
            AgentRun.lease_fence_token == lease.fence_token,
            AgentRun.lease_expires_at >= now,
        )
        .values(lease_expires_at=now + timedelta(seconds=LEASE_SECONDS), updated_at=now)
        .execution_options(synchronize_session=False)
    )
    if not held.rowcount:
        db.rollback()
        raise _Lost()


def _authority(db: Session, run: AgentRun) -> ReadScope | None:
    """The run's read scope today, or None if the caller's access has ended."""
    role = run.role
    ceiling = run.max_sensitivity
    operation_scopes = None
    if run.credential_id:
        credential = db.get(ApiCredential, run.credential_id, populate_existing=True)
        if (
            credential is None
            or credential.workspace_id != run.workspace_id
            or not api_credential_is_active(db, run.credential_id)
        ):
            return None
        operation_scopes = credential_scopes(db, credential.id)
        if credential.role == "member":
            role = "member"
        if credential.max_sensitivity is not None:
            ceiling = lowest_sensitivity(ceiling, credential.max_sensitivity)
    if run.user_id:
        current = db.scalar(
            select(WorkspaceMember.role)
            .join(User, User.id == WorkspaceMember.user_id)
            .where(
                WorkspaceMember.workspace_id == run.workspace_id,
                WorkspaceMember.user_id == run.user_id,
                User.is_active.is_(True),
            )
        )
        if current is None:
            return None
        if current == "member":
            role = "member"
    if run.dispatch_grant_id:
        grant = db.get(WorkspaceGrant, run.dispatch_grant_id, populate_existing=True)
        if (
            grant is None
            or grant.workspace_id != run.workspace_id
            or (grant.expires_at is not None and aware_utc(grant.expires_at) < now_utc())
        ):
            return None
        if grant.role == "member":
            role = "member"
    definition = db.scalar(
        select(AgentDefinition).where(
            AgentDefinition.workspace_id == run.workspace_id,
            AgentDefinition.key == run.agent_key,
            AgentDefinition.version == run.agent_version,
        )
    )
    if definition is not None:
        ceiling = lowest_sensitivity(ceiling, definition.max_sensitivity)
    scope = ReadScope(run.workspace_id, role, ceiling, operation_scopes=operation_scopes)
    try:
        for needed in ("turns:execute", "memory:read", "brain:read"):
            scope.require_scope(needed)
    except PermissionError:
        return None
    return scope


def settle_run(
    db: Session,
    root_id: str,
    run: AgentRun,
    attempt_id: str | None,
    status: str,
    reason: str,
    *,
    steps: list[dict] | None = None,
    charged_steps: int = 0,
    spend: int = 0,
    output: dict | None = None,
    detail: str = "",
    started_at: datetime | None = None,
    finished_at: datetime | None = None,
) -> None:
    """Write one run's outcome and charge its budgets up the tree.

    The caller owns the fence (the root lease, or an outside worker's token)
    and the commit.
    """
    now = now_utc()
    values: dict[str, Any] = {
        "status": status,
        "stop_reason": reason,
        "steps_used": AgentRun.steps_used + charged_steps,
        "spend_used": AgentRun.spend_used + spend,
        "updated_at": now,
    }
    if status in TERMINAL:
        values["finished_at"] = finished_at or now
    if output is not None:
        values["output_json"] = json.dumps(output, ensure_ascii=False)
    if run.executor == "external":
        values.update(leased_by=None, lease_expires_at=None, progress="")
    db.execute(
        update(AgentRun)
        .where(AgentRun.id == run.id, AgentRun.status.in_(OPEN))
        .values(**values)
        .execution_options(synchronize_session=False)
    )
    charged = [root_id] + ([run.parent_run_id] if run.depth > 1 else [])
    db.execute(
        update(AgentRun)
        .where(AgentRun.id.in_(charged))
        .values(
            steps_used=AgentRun.steps_used + charged_steps, spend_used=AgentRun.spend_used + spend
        )
        .execution_options(synchronize_session=False)
    )
    if attempt_id is not None:
        closed: dict[str, Any] = {
            "status": "completed" if status == "completed" else "failed",
            "detail": detail or reason,
            "steps_json": json.dumps(steps or []),
            "finished_at": finished_at or now,
        }
        if started_at is not None:
            closed["started_at"] = started_at
        db.execute(update(RunAttempt).where(RunAttempt.id == attempt_id).values(**closed))


def wake_root(db: Session, root_id: str) -> None:
    """Let the built-in worker pick a parked run up on its next sweep."""
    db.execute(
        update(AgentRun)
        .where(AgentRun.id == root_id, AgentRun.status == "running", AgentRun.leased_by == WAITING)
        .values(leased_by=None, lease_expires_at=None)
        .execution_options(synchronize_session=False)
    )


def _finish_child(
    db: Session,
    root: AgentRun,
    child: AgentRun,
    attempt: RunAttempt | None,
    lease: _WorkerLease,
    status: str,
    reason: str,
    ctx: RunContext | None = None,
    output: dict | None = None,
    detail: str = "",
    *,
    steps: list[dict] | None = None,
    started_at: datetime | None = None,
    finished_at: datetime | None = None,
) -> None:
    _hold(db, root.id, lease)
    settle_run(
        db,
        root.id,
        child,
        attempt.id if attempt else None,
        status,
        reason,
        steps=steps if steps is not None else (ctx.steps if ctx else []),
        charged_steps=len(ctx.steps) if ctx else 0,
        spend=ctx.spend if ctx else 0,
        output=output,
        detail=detail,
        started_at=started_at,
        finished_at=finished_at,
    )
    db.commit()


def _begin_attempt(
    db: Session, root: AgentRun, child: AgentRun, lease: _WorkerLease
) -> RunAttempt | None:
    """Record this delivery. Returns None once the run is out of attempts."""
    _hold(db, root.id, lease)
    now = now_utc()
    # A delivery still marked running belongs to a worker that died mid-run.
    _abandon_attempts(db, select(AgentRun.id).where(AgentRun.id == child.id), now)
    number = child.attempt_count + 1
    if number > child.max_attempts:
        db.commit()
        return None
    attempt = RunAttempt(
        id=new_id("att"), run_id=child.id, number=number, worker_id=lease.worker_id, started_at=now
    )
    db.add(attempt)
    db.execute(
        update(AgentRun)
        .where(AgentRun.id == child.id)
        .values(
            status="running",
            attempt_count=number,
            started_at=child.started_at or now,
            updated_at=now,
        )
        .execution_options(synchronize_session=False)
    )
    db.commit()
    return attempt


def _publish(db: Session, root: AgentRun, output: dict, scope: ReadScope) -> None:
    """Hand the result to the job as unreviewed working state, never as knowledge."""
    scope.require_scope("memory:write")
    draft = output.get("verified_draft") or ""
    if not draft and output.get("verdict") == "unverified":
        draft = output.get("draft") or ""
    now = now_utc()
    visible_job = (
        Job.id == root.job_id,
        Job.workspace_id == scope.workspace_id,
        Job.sensitivity.in_(scope.permitted),
    )
    updated = db.execute(
        update(Job)
        .where(*visible_job)
        .values(
            version=Job.version + 1,
            last_client=ORCHESTRATOR,
            last_actor=f"agent:{ORCHESTRATOR}",
            updated_at=now,
        )
        .execution_options(synchronize_session=False)
    )
    if not updated.rowcount:
        raise PermissionError("Delegated scope cannot publish to this job")
    version = db.scalar(select(Job.version).where(*visible_job))
    verdict = output.get("verdict", "none")
    state = {
        "next_steps": [],
        "decisions": [],
        "open_questions": [str(q)[:2_000] for q in output.get("open_questions", [])][:12],
        "unreviewed_drafts": [line[:2_000] for line in draft.splitlines() if line][:12],
        "metadata": {"agent_run_id": root.id, "verdict": verdict},
    }
    db.add(
        JobCheckpoint(
            id=new_id("jcp"),
            job_id=root.job_id,
            version=version,
            client=ORCHESTRATOR,
            actor=f"agent:{ORCHESTRATOR}",
            summary=f"Agent run {root.id} finished: {root_summary(output)}",
            state_json=json.dumps(state, ensure_ascii=False),
            created_at=now,
        )
    )
    if draft:
        db.add(
            JobArtifact(
                id=new_id("jart"),
                job_id=root.job_id,
                checkpoint_version=version,
                kind="agent_draft",
                title=f"Unreviewed agent draft ({verdict})",
                content=draft[:8_000],
                sensitivity=root.max_sensitivity,
                client=ORCHESTRATOR,
                actor=f"agent:{ORCHESTRATOR}",
                created_at=now,
            )
        )


def root_summary(output: dict) -> str:
    if output.get("abstained"):
        return "no approved evidence answers this; nothing was drafted."
    claims = output.get("claims") or []
    verified = sum(1 for claim in claims if claim.get("status") == "verified")
    if output.get("verdict") in ("pass", "partial", "fail"):
        return f"{verified} of {len(claims)} claim(s) verified ({output['verdict']})."
    return f"{len(output.get('evidence') or [])} evidence item(s); not verified."


def _result(outputs: dict[str, dict], children: list[AgentRun]) -> dict:
    research = outputs.get("researcher") or {}
    summary = outputs.get("summarizer") or {}
    verdict = outputs.get("verifier") or {}
    claims = verdict.get("claims") or [
        {**claim, "status": "unverified"} for claim in summary.get("claims") or []
    ]
    return {
        "agents": [
            {"agent": c.agent_key, "status": c.status, "reason": c.stop_reason} for c in children
        ],
        "abstained": bool(research.get("abstained")) or not research,
        "verdict": verdict.get("verdict", "unverified" if summary.get("claims") else "none"),
        "claims": claims,
        "draft": summary.get("draft", ""),
        "verified_draft": verdict.get("verified_draft", ""),
        "evidence": verdict.get("evidence") if verdict else research.get("evidence") or [],
        "open_questions": summary.get("open_questions")
        or [p["question"] for p in research.get("sub_questions", []) if p.get("abstained")],
    }


def _finish_root(
    db: Session, root: AgentRun, lease: _WorkerLease, status: str, reason: str
) -> None:
    _hold(db, root.id, lease)
    now = now_utc()
    db.execute(
        update(AgentRun)
        .where(AgentRun.root_run_id == root.id, AgentRun.id != root.id, AgentRun.status.in_(OPEN))
        .values(
            status="skipped",
            stop_reason=reason,
            leased_by=None,
            lease_expires_at=None,
            progress="",
            finished_at=now,
            updated_at=now,
        )
        .execution_options(synchronize_session=False)
    )
    children = _children(db, root.id)
    scope = _authority(db, root)
    outputs = {
        c.agent_key: _load(c.output_json)
        for c in children
        if scope is not None and c.status == "completed"
    }
    output = _result(outputs, children)
    db.execute(
        update(AgentRun)
        .where(AgentRun.id == root.id)
        .values(
            status=status,
            stop_reason=reason,
            output_json=json.dumps(output, ensure_ascii=False),
            leased_by=None,
            lease_expires_at=None,
            finished_at=now,
            updated_at=now,
        )
        .execution_options(synchronize_session=False)
    )
    if scope is not None:
        try:
            _publish(db, root, output, scope)
        except PermissionError:
            pass
    audit(db, root.workspace_id, f"agent_run.{status}", "agent_run", root.id, reason)
    db.commit()


def _add_fallback(db: Session, root: AgentRun, lease: _WorkerLease, text: str) -> None:
    _hold(db, root.id, lease)
    routing = _load(root.routing_json)
    routing.setdefault("fallbacks", []).append(text)
    db.execute(
        update(AgentRun).where(AgentRun.id == root.id).values(routing_json=json.dumps(routing))
    )


def execute_run(db: Session, root_id: str, worker_id: str, fence_token: int | None = None) -> str:
    """Advance a leased root run to a terminal state, or until the lease is lost."""
    try:
        return _execute(db, root_id, worker_id, fence_token)
    except _Lost:
        return "lost"


def _subruns(db: Session, root_id: str) -> dict[str, list[AgentRun]]:
    """Sub-runs of each step of a run, by the step they belong to."""
    tree: dict[str, list[AgentRun]] = {}
    for row in db.scalars(
        select(AgentRun)
        .where(AgentRun.root_run_id == root_id, AgentRun.depth == 2)
        .order_by(AgentRun.ordinal)
        .execution_options(populate_existing=True)
    ):
        tree.setdefault(row.parent_run_id, []).append(row)
    return tree


def _offer(
    db: Session, root: AgentRun, unit: AgentRun, lease: _WorkerLease, claim_timeout: int | None
) -> str:
    """Keep one step on offer to outside workers.

    Returns "waiting" while a worker has it or may still take it, "builtin"
    once nobody took it in time, or "failed" when it is out of attempts.
    """
    _hold(db, root.id, lease)
    now = now_utc()
    if unit.status == "running":
        if (aware_utc(unit.lease_expires_at) or now) > now:
            db.commit()
            return "waiting"
        # The worker stopped renewing: take the step back and offer it again.
        taken = db.execute(
            update(AgentRun)
            .where(
                AgentRun.id == unit.id,
                AgentRun.status == "running",
                AgentRun.lease_token_hash == unit.lease_token_hash,
                AgentRun.lease_expires_at <= now,
            )
            .values(
                status="pending",
                leased_by=None,
                lease_expires_at=None,
                lease_token_hash=None,
                progress="",
                updated_at=now,
            )
            .execution_options(synchronize_session=False)
        )
        if not taken.rowcount:
            db.commit()
            return "waiting"
        db.execute(
            update(RunAttempt)
            .where(RunAttempt.run_id == unit.id, RunAttempt.status == "running")
            .values(
                status="abandoned",
                detail="The outside worker stopped renewing its lease; the step was offered again.",
                finished_at=now,
            )
            .execution_options(synchronize_session=False)
        )
        db.commit()
        db.refresh(unit)
        _hold(db, root.id, lease)
    if unit.attempt_count >= unit.max_attempts:
        db.commit()
        return "failed"
    offered = aware_utc(unit.offered_at)
    if offered is None:
        db.execute(
            update(AgentRun)
            .where(AgentRun.id == unit.id, AgentRun.offered_at.is_(None))
            .values(offered_at=now, updated_at=now)
            .execution_options(synchronize_session=False)
        )
        offered = now
    if claim_timeout is not None and offered + timedelta(seconds=claim_timeout) <= now:
        back = db.execute(
            update(AgentRun)
            .where(
                AgentRun.id == unit.id, AgentRun.status == "pending", AgentRun.leased_by.is_(None)
            )
            .values(executor="builtin", updated_at=now)
            .execution_options(synchronize_session=False)
        )
        if back.rowcount:
            _add_fallback(
                db,
                root,
                lease,
                f"{unit.agent_key}_external_unclaimed: no outside worker took it within "
                f"{claim_timeout}s; ran built in",
            )
            db.commit()
            db.refresh(unit)
            return "builtin"
    db.commit()
    return "waiting"


def _park(db: Session, root: AgentRun, lease: _WorkerLease, deadline: datetime) -> None:
    """Give the run back while an outside worker holds a step.

    It is picked up again when the worker reports, or after a short wait so an
    expired lease, an unclaimed offer or a passed deadline is noticed.
    """
    _hold(db, root.id, lease)
    again = min(now_utc() + timedelta(seconds=WAIT_POLL_SECONDS), deadline)
    db.execute(
        update(AgentRun)
        .where(AgentRun.id == root.id)
        .values(leased_by=WAITING, lease_expires_at=again)
        .execution_options(synchronize_session=False)
    )
    db.commit()


def _run_unit(
    db: Session | None, agent, scope: ReadScope, unit: AgentRun, outputs: dict, ctx: RunContext
) -> dict:
    """Run one built-in step and report what happened instead of raising."""
    started = now_utc()
    result: dict[str, Any] = {"ctx": ctx, "started_at": started, "output": None, "error": None}
    try:
        if db is not None:
            result["output"] = agent.run(db, scope, unit.question, dict(outputs), ctx)
        else:
            # A sub-run executing beside others reads on its own connection.
            with SessionLocal() as session:
                set_workspace_context(session, unit.workspace_id)
                result["output"] = agent.run(session, scope, unit.question, dict(outputs), ctx)
    except (BudgetExhausted, _Lost) as exc:
        result["error"] = exc
    except Exception as exc:  # noqa: BLE001 - one agent failing must not kill the worker
        result["error"] = exc
    result["finished_at"] = now_utc()
    return result


def _merge_attempt(
    db: Session, child: AgentRun, parts: list[AgentRun], worker_id: str
) -> RunAttempt:
    """The record of a fanned-out step: it spans its sub-runs and only merges them."""
    attempt = RunAttempt(
        id=new_id("att"),
        run_id=child.id,
        number=child.attempt_count + 1,
        worker_id=worker_id,
        started_at=min((p.started_at for p in parts if p.started_at), default=now_utc()),
    )
    db.add(attempt)
    db.execute(
        update(AgentRun)
        .where(AgentRun.id == child.id)
        .values(attempt_count=attempt.number, started_at=attempt.started_at)
        .execution_options(synchronize_session=False)
    )
    db.flush()
    return attempt


def _run_local(
    db: Session,
    root: AgentRun,
    units: list[AgentRun],
    agent,
    scope: ReadScope,
    outputs: dict,
    lease: _WorkerLease,
    deadline_passed,
) -> tuple[str, str]:
    """Run built-in steps, side by side when there is more than one.

    Steps given here are independent reads: none needs another's result.
    Returns the outcome and, when a step failed for good, why.
    """
    attempts: dict[str, RunAttempt] = {}
    for unit in units:
        attempt = _begin_attempt(db, root, unit, lease)
        if attempt is None:
            _finish_child(db, root, unit, None, lease, "failed", "attempts_exhausted")
            return "failed", "attempts_exhausted"
        attempts[unit.id] = attempt
    db.expire_all()
    root = db.get(AgentRun, root.id)
    steps_left = root.step_budget - root.steps_used
    spend_left = root.spend_budget - root.spend_used
    side_by_side = len(units) > 1 and root.parallelism > 1
    ledger = BudgetLedger(steps_left, spend_left) if len(units) > 1 else None
    contexts = [
        RunContext(
            step_budget=min(unit.step_budget, steps_left),
            spend_budget=spend_left,
            deadline_passed=deadline_passed,
            ledger=ledger,
        )
        for unit in units
    ]
    if side_by_side:
        with ThreadPoolExecutor(
            max_workers=min(root.parallelism, len(units)), thread_name_prefix="subrun"
        ) as pool:
            futures = [
                pool.submit(_run_unit, None, agent, scope, unit, outputs, ctx)
                for unit, ctx in zip(units, contexts, strict=True)
            ]
            waiting = set(futures)
            while waiting:
                _, waiting = wait(waiting, timeout=LEASE_SECONDS / 4)
                if waiting:
                    _hold(db, root.id, lease)
                    db.commit()
        results = [future.result() for future in futures]
    else:
        results = [
            _run_unit(db, agent, scope, unit, outputs, ctx)
            for unit, ctx in zip(units, contexts, strict=True)
        ]
    if any(isinstance(result["error"], _Lost) for result in results):
        raise _Lost()
    if any(result["error"] is not None for result in results):
        db.rollback()
    # Land every finished step first, so a failure beside it never redoes it.
    for unit, result in zip(units, results, strict=True):
        if result["error"] is None:
            _finish_child(
                db,
                root,
                unit,
                attempts[unit.id],
                lease,
                "completed",
                "done",
                result["ctx"],
                result["output"],
                started_at=result["started_at"] if side_by_side else None,
                finished_at=result["finished_at"] if side_by_side else None,
            )
    outcome = "done"
    for unit, result in zip(units, results, strict=True):
        error = result["error"]
        if error is None:
            continue
        attempt = attempts[unit.id]
        if isinstance(error, BudgetExhausted):
            reason = f"{error.budget}_budget_exhausted"
            _finish_child(db, root, unit, attempt, lease, "failed", reason, result["ctx"])
            return "failed", reason
        detail = f"{type(error).__name__}: {error}"[:400]
        if attempt.number >= unit.max_attempts:
            _finish_child(
                db,
                root,
                unit,
                attempt,
                lease,
                "failed",
                "attempts_exhausted",
                result["ctx"],
                detail=detail,
            )
            return "failed", "attempts_exhausted"
        # Leave the step queued; the run is given back for redelivery below.
        _finish_child(db, root, unit, attempt, lease, "pending", "", result["ctx"], detail=detail)
        outcome = "retry"
    if outcome == "retry":
        _hold(db, root.id, lease)
        db.execute(
            update(AgentRun)
            .where(AgentRun.id == root.id)
            .values(leased_by=None, lease_expires_at=None)
        )
        db.commit()
    return outcome, ""


def _execute(db: Session, root_id: str, worker_id: str, fence_token: int | None) -> str:
    db.expire_all()
    root = db.get(AgentRun, root_id)
    if (
        root is None
        or root.status != "running"
        or root.leased_by != worker_id
        or root.lease_principal is not None
        or (fence_token is not None and root.lease_fence_token != fence_token)
    ):
        return "lost"
    lease = _WorkerLease(worker_id, root.lease_fence_token)
    if _authority(db, root) is None:
        _finish_root(db, root, lease, "failed", "access_revoked")
        return "failed"
    if root.attempt_count >= root.max_attempts:
        _finish_root(db, root, lease, "failed", "attempts_exhausted")
        return "failed"
    started = aware_utc(root.started_at) or now_utc()
    deadline = started + timedelta(seconds=root.time_budget_seconds)
    claim_timeout = (_load(root.routing_json).get("external") or {}).get("claim_timeout_seconds")

    def deadline_passed() -> bool:
        return now_utc() >= deadline

    def fail(reason: str) -> str:
        _finish_root(db, root, lease, "failed", reason)
        return "failed"

    subruns = _subruns(db, root.id)
    outputs: dict[str, dict] = {}
    for child in _children(db, root.id):
        if child.status == "completed":
            # Finished before a restart: reuse the stored result, never redo it.
            outputs[child.agent_key] = _load(child.output_json)
            continue
        if child.status == "failed":
            # An outside worker's step ended between sweeps.
            return fail(child.stop_reason or "agent_failed")
        if child.status in TERMINAL:
            continue
        agent = BUILTIN_AGENTS.get(child.agent_key)
        definition = db.scalar(
            select(AgentDefinition).where(
                AgentDefinition.workspace_id == root.workspace_id,
                AgentDefinition.key == child.agent_key,
                AgentDefinition.version == child.agent_version,
            )
        )
        if agent is None or definition is None or not definition.enabled:
            _add_fallback(
                db, root, lease, f"{child.agent_key}_disabled: disabled after dispatch; skipped"
            )
            _finish_child(db, root, child, None, lease, "skipped", "agent_disabled")
            if child.agent_key == "researcher":
                return fail("agent_disabled")
            continue
        if any(need not in outputs for need in agent.requires):
            _add_fallback(
                db, root, lease, f"{child.agent_key}_skipped: an agent it needs did not run"
            )
            _finish_child(db, root, child, None, lease, "skipped", "missing_input")
            continue
        scope = _authority(db, child)
        if scope is None or not scope.permitted:
            _finish_child(db, root, child, None, lease, "failed", "access_revoked")
            return fail("access_revoked")
        if deadline_passed():
            _finish_child(db, root, child, None, lease, "failed", "time_budget_exhausted")
            return fail("time_budget_exhausted")
        parts = subruns.get(child.id)
        units = parts or [child]
        failed = next((unit for unit in units if unit.status in TERMINAL[1:]), None)
        if failed is not None:
            reason = failed.stop_reason or "agent_failed"
            _finish_child(db, root, child, None, lease, "failed", reason)
            return fail(reason)
        local, outside = [], False
        for unit in units:
            if unit.status not in OPEN:
                continue
            if unit.executor == "external" and not definition.external_allowed:
                _add_fallback(
                    db,
                    root,
                    lease,
                    f"{unit.agent_key}_external_disabled: an admin keeps it built in",
                )
                unit.executor = "builtin"
                db.commit()
            if unit.executor != "external":
                local.append(unit)
                continue
            state = _offer(db, root, unit, lease, claim_timeout)
            if state == "failed":
                _finish_child(db, root, unit, None, lease, "failed", "attempts_exhausted")
                if parts:
                    _finish_child(db, root, child, None, lease, "failed", "attempts_exhausted")
                return fail("attempts_exhausted")
            if state == "builtin":
                local.append(unit)
            else:
                outside = True
        if local:
            outcome, reason = _run_local(
                db, root, local, agent, scope, outputs, lease, deadline_passed
            )
            if outcome == "failed":
                if parts:
                    _finish_child(db, root, child, None, lease, "failed", reason)
                return fail(reason)
            if outcome != "done":
                return outcome
        if outside:
            _park(db, root, lease, deadline)
            return "waiting"
        db.expire_all()
        root = db.get(AgentRun, root_id)
        if parts:
            finished = _subruns(db, root.id)[child.id]
            output = merge_research(child.question, [_load(u.output_json) for u in finished])
            merged = {
                "tool": "merge_sub_runs",
                "summary": f"Merged {len(finished)} sub-runs: "
                f"{len(output['evidence'])} evidence item(s).",
                "cost": 0,
            }
            _hold(db, root.id, lease)
            attempt = _merge_attempt(db, child, finished, lease.worker_id)
            _finish_child(
                db,
                root,
                child,
                attempt,
                lease,
                "completed",
                "done",
                output=output,
                steps=[merged],
            )
        else:
            db.refresh(child)
            output = _load(child.output_json)
        outputs[child.agent_key] = output
        db.expire_all()
        root = db.get(AgentRun, root_id)
    _finish_root(db, root, lease, "completed", "done")
    return "completed"


def run_pending(db: Session, worker_id: str, limit: int = 5) -> list[tuple[str, str]]:
    """One worker sweep over agent runs. Returns (run id, outcome) pairs."""
    results = []
    for run_id, lease in _claim_local_runs(db, worker_id, limit):
        results.append((run_id, execute_run(db, run_id, lease.worker_id, lease.fence_token)))
    return results


def wait_for_run(
    db: Session, access: WorkspaceAccess, run_id: str, timeout: float = 0.0
) -> RunDetail:
    """Inspect a run, polling briefly for it to finish when asked to."""
    deadline = time.monotonic() + max(0.0, min(timeout, 30.0))
    while True:
        detail = inspect_run(db, access, run_id)
        if detail.status in TERMINAL or time.monotonic() >= deadline:
            return detail
        db.rollback()
        time.sleep(0.25)
