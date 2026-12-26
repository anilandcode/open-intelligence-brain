"""External worker protocol: outside tools take steps of an orchestrated run.

Claude Code, Codex, Hermes or any other client that can run a step claims it,
keeps the claim alive with heartbeats, and reports a result. The orchestrator
stays the only writer of the run tree:

- A step is on offer only when the person who dispatched the run asked for it
  to be handed out, an admin allows that agent to leave the workspace's own
  worker, and everything the step depends on has finished.
- A worker sees a step only if its own credential may read everything the run
  may read, so taking work never widens what a credential can see.
- A claim is a lease fenced by a token only the worker holds. A result or a
  heartbeat with any other token is refused, so a worker whose lease was taken
  over cannot land a late result. Delivery is at least once: repeating a
  result with the same token returns the first outcome.
- Nothing a worker reports is trusted. Evidence is re-read from approved
  knowledge under the run's own scope, citations to anything else are
  dropped, and the built-in Verifier still checks every claim. The outcome is
  an unreviewed draft on the job, never knowledge, an approval or a provider
  write.
"""

from __future__ import annotations

import hashlib
import secrets
from datetime import datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session

from .access import ReadScope, WorkspaceAccess, read_actor, require_scope
from .agents_registry import (
    EVIDENCE_PER_QUESTION,
    EXTERNAL_AGENTS,
    _draft,
    _evidence,
    _readable,
    decompose,
)
from .jobs import ClientLabel, _scope, _visible_jobs
from .models import AgentRun, Job, RunAttempt, new_id, now_utc
from .orchestrator import OPEN, _authority, _load, settle_run, wake_root
from .services import audit, aware_utc, grounded_candidates

WORK_SCOPE = "work:execute"
DEFAULT_LEASE_SECONDS = 120
# Where a step can be once the lease holder itself has reported on it.
SETTLED = ("completed", "pending", "failed")
CANDIDATES_PER_QUESTION = EVIDENCE_PER_QUESTION * 2

WorkerId = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=48, pattern=r"^[\w.:@-]+$"),
]
LeaseToken = Annotated[str, StringConstraints(min_length=16, max_length=128)]
LeaseSeconds = Annotated[int, Field(ge=15, le=900)]

INSTRUCTIONS = {
    "researcher": (
        "Decide which approved items answer the question. Report findings as "
        "{question, knowledge_ids}; cite only ids you were given or can read in this "
        "workspace. Report no ids for a part nothing answers. Do not write knowledge."
    ),
    "summarizer": (
        "Write a short handoff draft from inputs.researcher.evidence. Report claims as "
        "{text, knowledge_ids}; every claim must cite the evidence items it rests on. "
        "The built-in Verifier checks each claim and drops what the evidence does not support."
    ),
}
RESULT_SHAPE = {
    "researcher": {"findings": [{"question": "string", "knowledge_ids": ["string"]}]},
    "summarizer": {
        "claims": [{"text": "string", "knowledge_ids": ["string"]}],
        "open_questions": ["string"],
    },
}


class WorkClaim(BaseModel):
    model_config = ConfigDict(extra="forbid")

    worker_id: WorkerId
    client: ClientLabel = "api"
    agents: list[Literal["researcher", "summarizer"]] | None = Field(default=None, max_length=2)
    job_id: str | None = Field(default=None, max_length=32)
    run_id: str | None = Field(default=None, max_length=32)
    lease_seconds: LeaseSeconds = DEFAULT_LEASE_SECONDS


class WorkHeartbeat(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lease_token: LeaseToken
    progress: str | None = Field(default=None, max_length=400)
    lease_seconds: LeaseSeconds = DEFAULT_LEASE_SECONDS


class WorkStep(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool: str = Field(min_length=1, max_length=60)
    summary: str = Field(default="", max_length=400)
    cost: int = Field(default=0, ge=0, le=200_000)


class Finding(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: str = Field(min_length=1, max_length=4_000)
    knowledge_ids: list[str] = Field(default_factory=list, max_length=20)


class Claim(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1, max_length=2_000)
    knowledge_ids: list[str] = Field(default_factory=list, max_length=20)


class WorkOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    findings: list[Finding] = Field(default_factory=list, max_length=8)
    claims: list[Claim] = Field(default_factory=list, max_length=24)
    open_questions: list[str] = Field(default_factory=list, max_length=12)


class WorkResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lease_token: LeaseToken
    status: Literal["completed", "failed"] = "completed"
    output: WorkOutput = Field(default_factory=WorkOutput)
    error: str = Field(default="", max_length=400)
    steps: list[WorkStep] = Field(default_factory=list, max_length=64)


class WorkRelease(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lease_token: LeaseToken
    reason: str = Field(default="", max_length=400)


class WorkRead(BaseModel):
    work_id: str
    run_id: str
    job_id: str
    agent: str
    question: str
    state: Literal["offered", "claimed"]
    assigned_client: str | None
    worker: str | None
    attempt_count: int
    max_attempts: int
    offered_at: datetime | None
    lease_expires_at: datetime | None
    heartbeat_at: datetime | None
    progress: str


class WorkItem(BaseModel):
    work_id: str
    run_id: str
    job_id: str
    job_title: str
    agent: str
    agent_version: int
    question: str
    attempt: int
    max_attempts: int
    lease_token: str
    lease_expires_at: datetime
    heartbeat_seconds: int
    deadline: datetime
    step_budget: int
    spend_budget: int
    max_sensitivity: str
    instructions: str
    result_shape: dict[str, Any]
    inputs: dict[str, Any]
    candidates: list[dict[str, Any]]


class ClaimResponse(BaseModel):
    work: WorkItem | None
    offered: int


class LeaseState(BaseModel):
    work_id: str
    status: str
    lease_expires_at: datetime | None
    deadline: datetime | None


class ResultResponse(BaseModel):
    work_id: str
    run_id: str
    status: str
    reason: str
    duplicate: bool
    dropped: list[str]


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _worker_label(worker_id: str) -> str:
    return f"ext:{worker_id}"


def _not_found() -> HTTPException:
    return HTTPException(status_code=404, detail="Work not found")


def _refuse(code: str, message: str) -> HTTPException:
    return HTTPException(status_code=409, detail={"code": code, "message": message})


def _worker_scope(db: Session, access: WorkspaceAccess) -> ReadScope:
    scope = _scope(db, access)
    require_scope(access, WORK_SCOPE)
    require_scope(access, "memory:read")
    if not scope.permitted:
        raise _not_found()
    return scope


def _deadline(db: Session, unit: AgentRun) -> datetime | None:
    root = db.get(AgentRun, unit.root_run_id)
    started = aware_utc(root.started_at) if root else None
    if root is None or started is None:
        return None
    return started + timedelta(seconds=root.time_budget_seconds)


def _may_take(db: Session, worker: ReadScope, unit: AgentRun) -> ReadScope | None:
    """The run's scope, if this worker may read everything the run may read."""
    authority = _authority(db, unit)
    if authority is None or not authority.permitted:
        return None
    if not set(authority.permitted) <= set(worker.permitted):
        return None
    job = db.scalar(_visible_jobs(select(Job.id).where(Job.id == unit.job_id), worker))
    return authority if job else None


def _offered(worker: ReadScope):
    return select(AgentRun).where(
        AgentRun.workspace_id == worker.workspace_id,
        AgentRun.executor == "external",
        AgentRun.agent_key.in_(EXTERNAL_AGENTS),
        AgentRun.max_sensitivity.in_(worker.permitted),
    )


def _work_read(unit: AgentRun) -> WorkRead:
    return WorkRead(
        work_id=unit.id,
        run_id=unit.root_run_id,
        job_id=unit.job_id,
        agent=unit.agent_key,
        question=unit.question,
        state="claimed" if unit.status == "running" else "offered",
        assigned_client=unit.assigned_client,
        worker=unit.leased_by,
        attempt_count=unit.attempt_count,
        max_attempts=unit.max_attempts,
        offered_at=unit.offered_at,
        lease_expires_at=unit.lease_expires_at,
        heartbeat_at=unit.heartbeat_at,
        progress=unit.progress,
    )


def list_work(db: Session, access: WorkspaceAccess, limit: int = 30) -> list[WorkRead]:
    """Steps on offer to, or held by, outside workers that this caller may take."""
    worker = _worker_scope(db, access)
    rows = db.scalars(
        _offered(worker)
        .where(AgentRun.status.in_(OPEN), AgentRun.offered_at.is_not(None))
        .order_by(AgentRun.offered_at, AgentRun.ordinal)
        .limit(limit)
        .execution_options(populate_existing=True)
    )
    return [_work_read(unit) for unit in rows if _may_take(db, worker, unit) is not None]


def _inputs(db: Session, unit: AgentRun) -> dict[str, Any]:
    done = db.scalars(
        select(AgentRun).where(
            AgentRun.parent_run_id == unit.root_run_id,
            AgentRun.status == "completed",
            AgentRun.id != unit.id,
        )
    )
    return {row.agent_key: _load(row.output_json) for row in done}


def _candidates(db: Session, authority: ReadScope, unit: AgentRun) -> list[dict[str, Any]]:
    """Approved items the run may read that could answer a research step."""
    if unit.agent_key != "researcher":
        return []
    found: dict[str, dict] = {}
    for part in decompose(unit.question):
        _, answering = grounded_candidates(db, authority, part)
        for item in answering[:CANDIDATES_PER_QUESTION]:
            row = found.get(item.id) or _evidence(db, authority, item)
            if row:
                found[item.id] = {**row, "question": part}
    return list(found.values())


def claim_work(db: Session, access: WorkspaceAccess, payload: WorkClaim) -> ClaimResponse:
    """Lease the oldest step on offer that this worker may take."""
    worker = _worker_scope(db, access)
    now = now_utc()
    statement = _offered(worker).where(
        AgentRun.status == "pending",
        AgentRun.offered_at.is_not(None),
        AgentRun.leased_by.is_(None),
        AgentRun.attempt_count < AgentRun.max_attempts,
        or_(AgentRun.assigned_client.is_(None), AgentRun.assigned_client == payload.client),
    )
    if payload.agents:
        statement = statement.where(AgentRun.agent_key.in_(payload.agents))
    if payload.job_id:
        statement = statement.where(AgentRun.job_id == payload.job_id)
    if payload.run_id:
        statement = statement.where(AgentRun.root_run_id == payload.run_id)
    rows = list(
        db.scalars(
            statement.order_by(AgentRun.offered_at, AgentRun.ordinal)
            .limit(20)
            .execution_options(populate_existing=True)
        )
    )
    label = _worker_label(payload.worker_id)
    for position, unit in enumerate(rows):
        authority = _may_take(db, worker, unit)
        deadline = _deadline(db, unit)
        if authority is None or deadline is None or deadline <= now:
            continue
        token = secrets.token_urlsafe(32)
        expires = min(now + timedelta(seconds=payload.lease_seconds), deadline)
        number = unit.attempt_count + 1
        won = db.execute(
            update(AgentRun)
            .where(
                AgentRun.id == unit.id,
                AgentRun.status == "pending",
                AgentRun.executor == "external",
                AgentRun.leased_by.is_(None),
                AgentRun.attempt_count == unit.attempt_count,
            )
            .values(
                status="running",
                leased_by=label,
                lease_expires_at=expires,
                lease_token_hash=_digest(token),
                heartbeat_at=now,
                progress="",
                attempt_count=number,
                started_at=unit.started_at or now,
                updated_at=now,
            )
            .execution_options(synchronize_session=False)
        )
        if not won.rowcount:
            # Another worker took it between the read and the write.
            db.rollback()
            continue
        db.add(
            RunAttempt(
                id=new_id("att"),
                run_id=unit.id,
                number=number,
                worker_id=label,
                detail=f"Claimed by {read_actor(access)} as {payload.client}.",
                started_at=now,
            )
        )
        audit(
            db,
            worker.workspace_id,
            "agent_work.claimed",
            "agent_run",
            unit.id,
            f"run={unit.root_run_id} agent={unit.agent_key} worker={label} "
            f"client={payload.client} attempt={number}",
            actor=access,
        )
        db.commit()
        root = db.get(AgentRun, unit.root_run_id)
        db.refresh(root)
        job = db.get(Job, unit.job_id)
        return ClaimResponse(
            offered=len(rows) - position - 1,
            work=WorkItem(
                work_id=unit.id,
                run_id=unit.root_run_id,
                job_id=unit.job_id,
                job_title=job.title,
                agent=unit.agent_key,
                agent_version=unit.agent_version,
                question=unit.question,
                attempt=number,
                max_attempts=unit.max_attempts,
                lease_token=token,
                lease_expires_at=expires,
                heartbeat_seconds=max(5, payload.lease_seconds // 3),
                deadline=deadline,
                step_budget=max(0, min(unit.step_budget, root.step_budget - root.steps_used)),
                spend_budget=max(0, root.spend_budget - root.spend_used),
                max_sensitivity=authority.max_sensitivity or unit.max_sensitivity,
                instructions=INSTRUCTIONS[unit.agent_key],
                result_shape=RESULT_SHAPE[unit.agent_key],
                inputs=_inputs(db, unit),
                candidates=_candidates(db, authority, unit),
            ),
        )
    db.rollback()
    return ClaimResponse(work=None, offered=0)


def _held(db: Session, access: WorkspaceAccess, work_id: str) -> AgentRun:
    """The step, if this caller could take work like it.

    Every other case is the same 404, so a work id tells a stranger nothing.
    """
    worker = _worker_scope(db, access)
    unit = db.scalar(
        _offered(worker).where(AgentRun.id == work_id).execution_options(populate_existing=True)
    )
    if unit is None:
        raise _not_found()
    return unit


def _why_not(unit: AgentRun, token: str) -> HTTPException:
    if unit.status == "cancelled":
        return _refuse("cancelled", "The run was cancelled; stop working on this step.")
    if unit.status in ("failed", "skipped"):
        return _refuse(
            "stopped", f"The run stopped ({unit.stop_reason}); stop working on this step."
        )
    if unit.lease_token_hash == _digest(token) and unit.status == "running":
        return _refuse("lease_expired", "This lease expired before it was renewed; claim again.")
    return _refuse(
        "lease_lost", "This lease is no longer yours; the step was offered to another worker."
    )


def _fence(db: Session, unit: AgentRun, token: str, **values: Any) -> bool:
    """Lock the step for this lease holder; false if the lease is not theirs."""
    now = now_utc()
    held = db.execute(
        update(AgentRun)
        .where(
            AgentRun.id == unit.id,
            AgentRun.status == "running",
            AgentRun.lease_token_hash == _digest(token),
            AgentRun.lease_expires_at > now,
        )
        .values(updated_at=now, **values)
        .execution_options(synchronize_session=False)
    )
    return bool(held.rowcount)


def heartbeat_work(
    db: Session, access: WorkspaceAccess, work_id: str, payload: WorkHeartbeat
) -> LeaseState:
    """Renew a lease. A refusal tells the worker to stop: the result would be discarded."""
    unit = _held(db, access, work_id)
    now = now_utc()
    deadline = _deadline(db, unit)
    if _authority(db, unit) is None:
        db.rollback()
        raise _refuse("access_revoked", "The access this run was dispatched with has ended.")
    expires = now + timedelta(seconds=payload.lease_seconds)
    if deadline is not None:
        expires = min(expires, deadline)
    values: dict[str, Any] = {"lease_expires_at": expires, "heartbeat_at": now}
    if payload.progress is not None:
        values["progress"] = payload.progress
    if not _fence(db, unit, payload.lease_token, **values):
        db.rollback()
        db.refresh(unit)
        raise _why_not(unit, payload.lease_token)
    db.commit()
    return LeaseState(
        work_id=unit.id, status="running", lease_expires_at=expires, deadline=deadline
    )


def _research_output(
    db: Session, authority: ReadScope, unit: AgentRun, output: WorkOutput, dropped: list[str]
) -> tuple[dict, int]:
    """Rebuild a research result from approved knowledge the run may read."""
    cited = [i for finding in output.findings for i in finding.knowledge_ids]
    readable = _readable(db, authority, list(dict.fromkeys(cited)))
    evidence: dict[str, dict] = {}
    for knowledge_id, item in readable.items():
        row = _evidence(db, authority, item) if item.status == "canonical" else None
        if row:
            evidence[knowledge_id] = row
    dropped.extend(i for i in dict.fromkeys(cited) if i not in evidence)
    reported = {finding.question: finding for finding in output.findings}
    findings = []
    for part in dict.fromkeys([*decompose(unit.question), *reported]):
        ids = [
            i for i in (reported[part].knowledge_ids if part in reported else []) if i in evidence
        ]
        ids = list(dict.fromkeys(ids))
        findings.append({"question": part, "knowledge_ids": ids, "abstained": not ids})
    used = {i for finding in findings for i in finding["knowledge_ids"]}
    rows = [row for i, row in evidence.items() if i in used]
    cost = len(unit.question) + sum(len(row["statement"]) for row in rows)
    return (
        {
            "question": unit.question,
            "sub_questions": findings,
            "evidence": rows,
            "abstained": not rows,
        },
        cost,
    )


def _summary_output(
    db: Session, unit: AgentRun, output: WorkOutput, dropped: list[str]
) -> tuple[dict, int]:
    """Keep only claims that cite evidence the Researcher step already found."""
    research = _inputs(db, unit).get("researcher") or {}
    evidence = {row["knowledge_id"]: row for row in research.get("evidence") or []}
    claims = []
    for claim in output.claims:
        ids = list(dict.fromkeys(claim.knowledge_ids))
        if not ids or any(i not in evidence for i in ids):
            dropped.append(f"claim: {claim.text[:80]}")
            continue
        claims.append({"text": claim.text, "knowledge_ids": ids})
    open_questions = [
        part["question"] for part in research.get("sub_questions", []) if part.get("abstained")
    ]
    open_questions = list(dict.fromkeys([*open_questions, *output.open_questions]))[:12]
    return (
        {
            "abstained": not claims,
            "claims": claims,
            "draft": _draft(claims) if claims else "No approved evidence answers this yet.",
            "open_questions": open_questions,
            "evidence": list(evidence.values()) if claims else [],
            "written_by": unit.leased_by if claims else "none",
        },
        sum(len(claim["text"]) for claim in claims),
    )


def _response(unit: AgentRun, duplicate: bool, dropped: list[str]) -> ResultResponse:
    return ResultResponse(
        work_id=unit.id,
        run_id=unit.root_run_id,
        status=unit.status,
        reason=unit.stop_reason,
        duplicate=duplicate,
        dropped=dropped,
    )


def _open_attempt(db: Session, unit: AgentRun) -> str | None:
    return db.scalar(
        select(RunAttempt.id).where(
            RunAttempt.run_id == unit.id, RunAttempt.number == unit.attempt_count
        )
    )


def submit_result(
    db: Session, access: WorkspaceAccess, work_id: str, payload: WorkResult
) -> ResultResponse:
    """Land a worker's result, once, if its lease still stands."""
    unit = _held(db, access, work_id)
    if not _fence(db, unit, payload.lease_token):
        db.rollback()
        db.refresh(unit)
        if unit.lease_token_hash == _digest(payload.lease_token) and unit.status in SETTLED:
            # The same delivery again: report what the first one did.
            return _response(unit, True, _load(unit.output_json).get("dropped", []))
        raise _why_not(unit, payload.lease_token)
    authority = _authority(db, unit)
    root = db.get(AgentRun, unit.root_run_id)
    db.refresh(root)
    attempt_id = _open_attempt(db, unit)
    label = unit.leased_by
    dropped: list[str] = []
    steps = [step.model_dump() for step in payload.steps] or [
        {"tool": "external_worker", "summary": f"{unit.agent_key} step by {label}", "cost": 0}
    ]
    status, reason, detail, output, cost = "failed", "", payload.error, None, 0
    if authority is None or not authority.permitted:
        reason = "access_revoked"
    elif payload.status == "failed":
        detail = payload.error or "The outside worker reported a failure."
        if unit.attempt_count >= unit.max_attempts:
            reason = "attempts_exhausted"
        else:
            status = "pending"
    else:
        if unit.agent_key == "researcher":
            output, cost = _research_output(db, authority, unit, payload.output, dropped)
        else:
            output, cost = _summary_output(db, unit, payload.output, dropped)
        output["worker"] = label
        output["dropped"] = dropped
        cost += sum(step["cost"] for step in steps)
        if len(steps) > min(unit.step_budget, root.step_budget - root.steps_used):
            reason, output = "step_budget_exhausted", None
        elif cost > root.spend_budget - root.spend_used:
            reason, output = "spend_budget_exhausted", None
        else:
            status, reason = "completed", "done"
    charge = status == "completed"
    settle_run(
        db,
        root.id,
        unit,
        attempt_id,
        status,
        reason,
        steps=steps,
        charged_steps=len(steps) if charge else 0,
        spend=cost if charge else 0,
        output=output,
        detail=detail,
    )
    wake_root(db, root.id)
    audit(
        db,
        unit.workspace_id,
        f"agent_work.{'completed' if charge else 'failed'}",
        "agent_run",
        unit.id,
        f"run={root.id} agent={unit.agent_key} worker={label} "
        f"reason={reason or 'retry'} dropped={len(dropped)}",
        actor=access,
    )
    db.commit()
    db.refresh(unit)
    return _response(unit, False, dropped)


def release_work(
    db: Session, access: WorkspaceAccess, work_id: str, payload: WorkRelease
) -> ResultResponse:
    """Give a step back without a result so another worker can take it now."""
    unit = _held(db, access, work_id)
    if not _fence(db, unit, payload.lease_token):
        db.rollback()
        db.refresh(unit)
        raise _why_not(unit, payload.lease_token)
    label = unit.leased_by
    out_of_attempts = unit.attempt_count >= unit.max_attempts
    settle_run(
        db,
        unit.root_run_id,
        unit,
        _open_attempt(db, unit),
        "failed" if out_of_attempts else "pending",
        "attempts_exhausted" if out_of_attempts else "",
        detail=f"Released by the worker. {payload.reason}".strip(),
    )
    db.execute(
        update(AgentRun)
        .where(AgentRun.id == unit.id)
        .values(lease_token_hash=None)
        .execution_options(synchronize_session=False)
    )
    wake_root(db, unit.root_run_id)
    audit(
        db,
        unit.workspace_id,
        "agent_work.released",
        "agent_run",
        unit.id,
        f"run={unit.root_run_id} agent={unit.agent_key} worker={label}",
        actor=access,
    )
    db.commit()
    db.refresh(unit)
    return _response(unit, False, [])


__all__ = [
    "ClaimResponse",
    "LeaseState",
    "ResultResponse",
    "WorkClaim",
    "WorkHeartbeat",
    "WorkItem",
    "WorkOutput",
    "WorkRead",
    "WorkRelease",
    "WorkResult",
    "WorkStep",
    "claim_work",
    "heartbeat_work",
    "list_work",
    "release_work",
    "submit_result",
]
