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
from datetime import datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .access import SENSITIVITY_RANK, ReadScope, WorkspaceAccess, read_actor, require_scope
from .agents_registry import (
    BUILTIN_AGENTS,
    FORBIDDEN_TOOL_CLASSES,
    ORCHESTRATOR,
    BudgetExhausted,
    RouteRefused,
    RunContext,
    ensure_builtin_agents,
    lowest_sensitivity,
    route,
)
from .credentials import api_credential_is_active
from .jobs import _read_job, _scope
from .models import (
    AgentDefinition,
    AgentRun,
    Job,
    JobArtifact,
    JobCheckpoint,
    RunAttempt,
    WorkspaceMember,
    new_id,
    now_utc,
)
from .services import audit, aware_utc

OPEN = ("pending", "running")
TERMINAL = ("completed", "failed", "cancelled", "skipped")
LEASE_SECONDS = 120
MAX_FANOUT = 8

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
    agent_key: str
    agent_version: int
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


class AgentUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool | None = None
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


def _detail(db: Session, run: AgentRun, children: list[AgentRun]) -> RunDetail:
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
        children=[_detail(db, child, []) for child in children],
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
        "requested_by": read_actor(access),
        "client": payload.client,
        "time_budget_seconds": payload.time_budget_seconds,
        "spend_budget": payload.spend_budget,
        "fanout_budget": payload.fanout_budget,
        "max_attempts": payload.max_attempts,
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
        db.add(
            AgentRun(
                id=new_id("run"),
                parent_run_id=root.id,
                root_run_id=root.id,
                ordinal=ordinal,
                depth=1,
                agent_key=key,
                agent_version=definition.version,
                max_sensitivity=lowest_sensitivity(ceiling, definition.max_sensitivity),
                step_budget=definition.step_budget,
                **shared,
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
    return _detail(db, root, _children(db, root.id))


def _duplicate(
    db: Session, scope: ReadScope, existing: AgentRun, job_id: str, question: str
) -> RunDetail:
    if existing.job_id != job_id or existing.question != question:
        raise HTTPException(
            status_code=409, detail="This idempotency key was used for a different request"
        )
    if existing.max_sensitivity not in scope.permitted:
        raise _not_found()
    return _detail(db, existing, _children(db, existing.id))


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
    return _detail(db, root, _children(db, root.id))


def list_runs(
    db: Session, access: WorkspaceAccess, limit: int = 30, job_id: str | None = None
) -> list[RunDetail]:
    scope = _scope(db, access)
    require_scope(access, "turns:read")
    statement = _visible(select(AgentRun).where(AgentRun.parent_run_id.is_(None)), scope)
    if job_id:
        statement = statement.where(AgentRun.job_id == job_id)
    roots = db.scalars(statement.order_by(AgentRun.created_at.desc(), AgentRun.id).limit(limit))
    return [_detail(db, root, _children(db, root.id)) for root in roots]


def cancel_run(db: Session, access: WorkspaceAccess, run_id: str) -> RunDetail:
    """Stop a run and every child that has not finished. Safe to repeat."""
    scope = _scope(db, access)
    root = _read_root(db, scope, run_id)
    require_scope(access, "turns:execute")
    now = now_utc()
    stopped = db.execute(
        update(AgentRun)
        .where(AgentRun.root_run_id == root.id, AgentRun.status.in_(OPEN))
        .values(
            status="cancelled",
            stop_reason="cancelled_by_user",
            leased_by=None,
            lease_expires_at=None,
            finished_at=now,
            updated_at=now,
        )
        .execution_options(synchronize_session=False)
    )
    if stopped.rowcount:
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
    return _detail(db, root, _children(db, root.id))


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
    if root.status != "completed" or output.get("verdict") not in ("pass", "partial") or not draft:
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


def claim_runs(db: Session, worker_id: str, limit: int = 5) -> list[str]:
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
        won = db.execute(
            update(AgentRun)
            .where(
                AgentRun.id == run_id,
                AgentRun.status.in_(OPEN),
                or_(AgentRun.lease_expires_at.is_(None), AgentRun.lease_expires_at < now),
            )
            .values(
                status="running",
                leased_by=worker_id,
                lease_expires_at=now + timedelta(seconds=LEASE_SECONDS),
                updated_at=now,
            )
            .execution_options(synchronize_session=False)
        )
        if won.rowcount:
            claimed.append(run_id)
    if claimed:
        db.execute(
            update(AgentRun)
            .where(AgentRun.id.in_(claimed), AgentRun.started_at.is_(None))
            .values(started_at=now)
            .execution_options(synchronize_session=False)
        )
    db.commit()
    return claimed


def _hold(db: Session, root_id: str, worker_id: str) -> None:
    """Renew the lease, or raise if this worker no longer owns the run.

    The update locks the root row until the surrounding transaction commits,
    so a cancel or a takeover cannot interleave with the write that follows.
    """
    now = now_utc()
    held = db.execute(
        update(AgentRun)
        .where(
            AgentRun.id == root_id, AgentRun.status == "running", AgentRun.leased_by == worker_id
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
    if run.credential_id and not api_credential_is_active(db, run.credential_id):
        return None
    if run.user_id:
        current = db.scalar(
            select(WorkspaceMember.role).where(
                WorkspaceMember.workspace_id == run.workspace_id,
                WorkspaceMember.user_id == run.user_id,
            )
        )
        if current is None:
            return None
        if current == "member":
            role = "member"
    definition = db.scalar(
        select(AgentDefinition).where(
            AgentDefinition.workspace_id == run.workspace_id,
            AgentDefinition.key == run.agent_key,
            AgentDefinition.version == run.agent_version,
        )
    )
    ceiling = run.max_sensitivity
    if definition is not None:
        ceiling = lowest_sensitivity(ceiling, definition.max_sensitivity)
    return ReadScope(run.workspace_id, role, ceiling)


def _finish_child(
    db: Session,
    root: AgentRun,
    child: AgentRun,
    attempt: RunAttempt | None,
    worker_id: str,
    status: str,
    reason: str,
    ctx: RunContext | None = None,
    output: dict | None = None,
    detail: str = "",
) -> None:
    _hold(db, root.id, worker_id)
    now = now_utc()
    steps = len(ctx.steps) if ctx else 0
    spend = ctx.spend if ctx else 0
    values: dict[str, Any] = {
        "status": status,
        "stop_reason": reason,
        "steps_used": AgentRun.steps_used + steps,
        "spend_used": AgentRun.spend_used + spend,
        "updated_at": now,
    }
    if status in TERMINAL:
        values["finished_at"] = now
    if output is not None:
        values["output_json"] = json.dumps(output, ensure_ascii=False)
    db.execute(
        update(AgentRun)
        .where(AgentRun.id == child.id, AgentRun.status.in_(OPEN))
        .values(**values)
        .execution_options(synchronize_session=False)
    )
    db.execute(
        update(AgentRun)
        .where(AgentRun.id == root.id)
        .values(steps_used=AgentRun.steps_used + steps, spend_used=AgentRun.spend_used + spend)
        .execution_options(synchronize_session=False)
    )
    if attempt is not None:
        db.execute(
            update(RunAttempt)
            .where(RunAttempt.id == attempt.id)
            .values(
                status="completed" if status == "completed" else "failed",
                detail=detail or reason,
                steps_json=json.dumps(ctx.steps if ctx else []),
                finished_at=now,
            )
        )
    db.commit()


def _begin_attempt(
    db: Session, root: AgentRun, child: AgentRun, worker_id: str
) -> RunAttempt | None:
    """Record this delivery. Returns None once the run is out of attempts."""
    _hold(db, root.id, worker_id)
    now = now_utc()
    # A delivery still marked running belongs to a worker that died mid-run.
    db.execute(
        update(RunAttempt)
        .where(RunAttempt.run_id == child.id, RunAttempt.status == "running")
        .values(
            status="abandoned",
            detail="The worker stopped before finishing; the run was redelivered.",
            finished_at=now,
        )
        .execution_options(synchronize_session=False)
    )
    number = child.attempt_count + 1
    if number > child.max_attempts:
        db.commit()
        return None
    attempt = RunAttempt(
        id=new_id("att"), run_id=child.id, number=number, worker_id=worker_id, started_at=now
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


def _publish(db: Session, root: AgentRun, output: dict) -> None:
    """Hand the result to the job as unreviewed working state, never as knowledge."""
    draft = output.get("verified_draft") or ""
    if not draft and output.get("verdict") == "unverified":
        draft = output.get("draft") or ""
    now = now_utc()
    db.execute(
        update(Job)
        .where(Job.id == root.job_id)
        .values(
            version=Job.version + 1,
            last_client=ORCHESTRATOR,
            last_actor=f"agent:{ORCHESTRATOR}",
            updated_at=now,
        )
        .execution_options(synchronize_session=False)
    )
    version = db.scalar(select(Job.version).where(Job.id == root.job_id))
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


def _finish_root(db: Session, root: AgentRun, worker_id: str, status: str, reason: str) -> None:
    _hold(db, root.id, worker_id)
    children = _children(db, root.id)
    now = now_utc()
    db.execute(
        update(AgentRun)
        .where(AgentRun.parent_run_id == root.id, AgentRun.status.in_(OPEN))
        .values(status="skipped", stop_reason=reason, finished_at=now, updated_at=now)
        .execution_options(synchronize_session=False)
    )
    children = _children(db, root.id)
    outputs = {c.agent_key: _load(c.output_json) for c in children if c.status == "completed"}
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
    _publish(db, root, output)
    audit(db, root.workspace_id, f"agent_run.{status}", "agent_run", root.id, reason)
    db.commit()


def _add_fallback(db: Session, root: AgentRun, text: str) -> None:
    routing = _load(root.routing_json)
    routing.setdefault("fallbacks", []).append(text)
    root.routing_json = json.dumps(routing)
    db.execute(
        update(AgentRun).where(AgentRun.id == root.id).values(routing_json=root.routing_json)
    )


def execute_run(db: Session, root_id: str, worker_id: str) -> str:
    """Advance a leased root run to a terminal state, or until the lease is lost."""
    try:
        return _execute(db, root_id, worker_id)
    except _Lost:
        return "lost"


def _execute(db: Session, root_id: str, worker_id: str) -> str:
    db.expire_all()
    root = db.get(AgentRun, root_id)
    if root is None or root.status != "running" or root.leased_by != worker_id:
        return "lost"
    started = aware_utc(root.started_at) or now_utc()
    deadline = started + timedelta(seconds=root.time_budget_seconds)

    def deadline_passed() -> bool:
        return now_utc() >= deadline

    outputs: dict[str, dict] = {}
    for child in _children(db, root.id):
        if child.status == "completed":
            # Finished before a restart: reuse the stored result, never redo it.
            outputs[child.agent_key] = _load(child.output_json)
            continue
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
            _add_fallback(db, root, f"{child.agent_key}_disabled: disabled after dispatch; skipped")
            _finish_child(db, root, child, None, worker_id, "skipped", "agent_disabled")
            if child.agent_key == "researcher":
                _finish_root(db, root, worker_id, "failed", "agent_disabled")
                return "failed"
            continue
        if any(need not in outputs for need in agent.requires):
            _add_fallback(db, root, f"{child.agent_key}_skipped: an agent it needs did not run")
            _finish_child(db, root, child, None, worker_id, "skipped", "missing_input")
            continue
        scope = _authority(db, child)
        if scope is None or not scope.permitted:
            _finish_child(db, root, child, None, worker_id, "failed", "access_revoked")
            _finish_root(db, root, worker_id, "failed", "access_revoked")
            return "failed"
        if deadline_passed():
            _finish_child(db, root, child, None, worker_id, "failed", "time_budget_exhausted")
            _finish_root(db, root, worker_id, "failed", "time_budget_exhausted")
            return "failed"
        attempt = _begin_attempt(db, root, child, worker_id)
        if attempt is None:
            _finish_child(db, root, child, None, worker_id, "failed", "attempts_exhausted")
            _finish_root(db, root, worker_id, "failed", "attempts_exhausted")
            return "failed"
        root = db.get(AgentRun, root_id)
        ctx = RunContext(
            step_budget=min(child.step_budget, root.step_budget - root.steps_used),
            spend_budget=root.spend_budget - root.spend_used,
            deadline_passed=deadline_passed,
        )
        try:
            output = agent.run(db, scope, child.question, dict(outputs), ctx)
        except BudgetExhausted as exc:
            db.rollback()
            reason = f"{exc.budget}_budget_exhausted"
            _finish_child(db, root, child, attempt, worker_id, "failed", reason, ctx)
            _finish_root(db, root, worker_id, "failed", reason)
            return "failed"
        except _Lost:
            raise
        except Exception as exc:  # noqa: BLE001 - one agent failing must not kill the worker
            db.rollback()
            detail = f"{type(exc).__name__}: {exc}"[:400]
            if attempt.number >= child.max_attempts:
                _finish_child(
                    db,
                    root,
                    child,
                    attempt,
                    worker_id,
                    "failed",
                    "attempts_exhausted",
                    ctx,
                    detail=detail,
                )
                _finish_root(db, root, worker_id, "failed", "attempts_exhausted")
                return "failed"
            # Leave the child queued and give the run back for redelivery.
            _finish_child(db, root, child, attempt, worker_id, "pending", "", ctx, detail=detail)
            db.execute(
                update(AgentRun)
                .where(AgentRun.id == root.id, AgentRun.leased_by == worker_id)
                .values(leased_by=None, lease_expires_at=None)
            )
            db.commit()
            return "retry"
        _finish_child(db, root, child, attempt, worker_id, "completed", "done", ctx, output)
        outputs[child.agent_key] = output
        db.expire_all()
        root = db.get(AgentRun, root_id)
    _finish_root(db, root, worker_id, "completed", "done")
    return "completed"


def run_pending(db: Session, worker_id: str, limit: int = 5) -> list[tuple[str, str]]:
    """One worker sweep over agent runs. Returns (run id, outcome) pairs."""
    results = []
    for run_id in claim_runs(db, worker_id, limit):
        results.append((run_id, execute_run(db, run_id, worker_id)))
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
