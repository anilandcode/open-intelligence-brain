"""Workspace operations over durable turns and their optional research assignments."""

from datetime import UTC, date, datetime, timedelta
from typing import Literal
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import and_, case, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .access import ReadScope, WorkspaceAccess, actor_ref, require_scope
from .connections import StagedAction
from .harness import Turn, TurnStep, WorkerHeartbeat, WorkItem
from .models import Knowledge, SourceVersion, new_id
from .schemas import TurnDetail, TurnRead, TurnStepRead
from .services import audit, current_knowledge_filter
from .turns import active_tools, step_budget, turn_plan

Bucket = Literal["needs_me", "in_progress", "blocked", "verified", "history"]


class Assignment(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    goal: str = Field(min_length=3, max_length=1000)
    request_id: UUID
    due_date: date | None = None


class Run(BaseModel):
    turn: TurnRead
    bucket: Bucket
    goal: str | None
    owner: str | None
    due_date: date | None


class Operations(BaseModel):
    counts: dict[Bucket, int]
    runs: list[Run]
    worker_checked_at: datetime | None
    worker_online: bool
    can_execute: bool
    can_verify: bool
    pending_actions: int


class Evidence(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    version: int
    statement: str
    source_excerpt: str


class RunDetail(Run):
    turn: TurnDetail
    evidence: Evidence | None
    verified_by: str | None
    verified_at: datetime | None


def check_access(access: WorkspaceAccess, *, execute: bool = False) -> None:
    require_scope(access, "turns:read")
    if execute:
        require_scope(access, "turns:execute")
    if access.max_sensitivity is not None and "private" not in access.permitted:
        raise HTTPException(403, "This credential cannot read workspace turns")


def _actor(access: WorkspaceAccess) -> str:
    kind, label = actor_ref(access)
    return f"{kind} · {label or 'unknown'}"


def assign(db: Session, access: WorkspaceAccess, payload: Assignment) -> str:
    """Store the goal and its read-only turn together. Replays return the original."""
    check_access(access, execute=True)
    owner = _actor(access)
    turn = Turn(
        id=new_id("trn"),
        workspace_id=access.workspace_id,
        channel="Ask",
        action="answer",
        status="pending",
        reason="Research assigned from Ask",
        step_budget=step_budget("answer"),
    )
    db.add(turn)
    db.flush()
    item = WorkItem(
        turn_id=turn.id,
        workspace_id=access.workspace_id,
        owner=owner,
        request_id=str(payload.request_id),
        goal=payload.goal,
        due_date=payload.due_date,
    )
    db.add(item)
    audit(db, access.workspace_id, "work.assigned", "work_item", turn.id, actor=access)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        previous = db.scalar(
            select(WorkItem).where(
                WorkItem.workspace_id == access.workspace_id,
                WorkItem.request_id == str(payload.request_id),
            )
        )
        if not previous:
            raise
        if (previous.goal, previous.owner, previous.due_date) != (
            payload.goal,
            owner,
            payload.due_date,
        ):
            raise HTTPException(409, "Request already used for another assignment") from None
        return previous.turn_id
    return turn.id


def _current_evidence():
    latest = (
        select(SourceVersion.id)
        .where(SourceVersion.source_id == Knowledge.source_id)
        .order_by(SourceVersion.version.desc())
        .limit(1)
        .correlate(Knowledge)
        .scalar_subquery()
    )
    return and_(
        Knowledge.id == WorkItem.knowledge_id,
        Knowledge.version == WorkItem.knowledge_version,
        current_knowledge_filter(),
        WorkItem.source_version_id == latest,
    )


def _runs(access: WorkspaceAccess):
    # A shared workspace transcript can be read by members. Only resolve current,
    # member-readable evidence. A stale citation must never count as proof.
    scope = ReadScope(access.workspace_id, "member", access.max_sensitivity)
    bucket = case(
        (Turn.status == "awaiting_approval", "needs_me"),
        (Turn.status.in_(("pending", "running")), "in_progress"),
        (Turn.status == "failed", "blocked"),
        (Turn.status != "completed", "history"),
        (WorkItem.turn_id.is_(None), "history"),
        (Knowledge.id.is_(None), "blocked"),
        (WorkItem.verified_at.is_not(None), "verified"),
        else_="needs_me",
    ).label("bucket")
    return (
        select(Turn, WorkItem, bucket)
        .outerjoin(
            WorkItem, and_(WorkItem.turn_id == Turn.id, WorkItem.workspace_id == Turn.workspace_id)
        )
        .outerjoin(
            Knowledge,
            and_(
                _current_evidence(),
                Knowledge.workspace_id == Turn.workspace_id,
                Knowledge.source_id.in_(scope.source_ids()),
            ),
        )
        .where(Turn.workspace_id == access.workspace_id)
    )


def _run(turn: Turn, item: WorkItem | None, bucket: Bucket) -> Run:
    return Run(
        turn=TurnRead.model_validate(turn),
        bucket=bucket,
        goal=item.goal if item else None,
        owner=item.owner if item else None,
        due_date=item.due_date if item else None,
    )


def overview(
    db: Session, access: WorkspaceAccess, bucket: Bucket | None, limit: int, offset: int
) -> Operations:
    check_access(access)
    query = _runs(access)
    group = query.selected_columns.bucket
    counts = dict(db.execute(query.with_only_columns(group, func.count()).group_by(group)).all())
    if bucket:
        query = query.where(group == bucket)
    rows = db.execute(query.order_by(Turn.updated_at.desc(), Turn.id).offset(offset).limit(limit))
    heartbeat = db.get(WorkerHeartbeat, "turns")
    checked = heartbeat.checked_at if heartbeat else None
    if checked and checked.tzinfo is None:
        checked = checked.replace(tzinfo=UTC)
    pending = db.scalar(
        select(func.count())
        .select_from(StagedAction)
        .where(StagedAction.workspace_id == access.workspace_id, StagedAction.status == "PENDING")
    )
    return Operations(
        runs=[_run(*row) for row in rows],
        counts=counts,
        worker_checked_at=checked,
        worker_online=checked is not None and checked >= datetime.now(UTC) - timedelta(seconds=30),
        can_execute=access.has_scope("turns:execute"),
        can_verify=access.can_administer and access.has_scope("turns:execute"),
        pending_actions=pending or 0,
    )


def turn_detail(turn: Turn, access: WorkspaceAccess, transcript: list[TurnStep]) -> TurnDetail:
    detail = TurnDetail.model_validate(turn)
    steps = [TurnStepRead.model_validate(step) for step in transcript]
    # Older search summaries may contain a private snippet with no source ID
    # to check. Limit the shared view of those steps to their result counts.
    if "private" not in access.permitted or not access.has_scope("brain:read"):
        for step in steps:
            if step.tool == "search_knowledge":
                step.summary = step.summary.partition(" Top: ")[0]
    return detail.model_copy(
        update={
            "steps": steps,
            "plan": turn_plan(turn),
            "active_tools": list(active_tools(turn.action)),
        }
    )


def describe_run(db: Session, access: WorkspaceAccess, turn_id: str) -> RunDetail:
    check_access(access)
    # One statement gives the status, evidence and transcript the same snapshot,
    # even if the worker commits while the drawer is loading.
    rows = db.execute(
        _runs(access)
        .add_columns(Knowledge, TurnStep)
        .outerjoin(TurnStep, TurnStep.turn_id == Turn.id)
        .where(Turn.id == turn_id)
        .order_by(TurnStep.created_at, TurnStep.id)
    ).all()
    if not rows:
        raise HTTPException(404, "Not found")
    turn, item, bucket, knowledge, _ = rows[0]
    steps = [row.TurnStep for row in rows if row.TurnStep is not None]
    if not access.has_scope("brain:read"):
        knowledge = None
    return RunDetail(
        **_run(turn, item, bucket).model_dump(exclude={"turn"}),
        turn=turn_detail(turn, access, steps),
        evidence=Evidence.model_validate(knowledge) if knowledge else None,
        verified_by=item.verified_by if item else None,
        verified_at=item.verified_at if item else None,
    )


def verify(db: Session, access: WorkspaceAccess, turn_id: str) -> None:
    check_access(access, execute=True)
    if not access.can_administer:
        raise HTTPException(403, "Only a workspace owner or admin can verify results")
    # Require a worker-produced reference. A manually supplied step summary,
    # exhausted budget or resumed turn alone is never evidence.
    item = db.scalar(
        select(WorkItem)
        .where(
            WorkItem.workspace_id == access.workspace_id,
            WorkItem.turn_id == turn_id,
        )
        .with_for_update()
    )
    if not item:
        raise HTTPException(404, "Assignment not found")
    scope = ReadScope(access.workspace_id, "member", access.max_sensitivity)
    current = db.scalar(
        scope.apply(
            select(Knowledge)
            .join(WorkItem, _current_evidence())
            .join(Turn, Turn.id == WorkItem.turn_id)
            .where(
                WorkItem.turn_id == turn_id,
                Turn.status == "completed",
                Turn.stop_reason == "plan_complete",
            ),
            Knowledge,
        ).with_for_update()
    )
    if not current:
        raise HTTPException(409, "Current approved evidence is required")
    changed = db.execute(
        update(WorkItem)
        .where(
            WorkItem.turn_id == turn_id,
            WorkItem.workspace_id == access.workspace_id,
            WorkItem.verified_at.is_(None),
        )
        .values(verified_by=_actor(access), verified_at=datetime.now(UTC))
    )
    if changed.rowcount:
        audit(
            db,
            access.workspace_id,
            "work.verified",
            "work_item",
            turn_id,
            f"{current.id} v{current.version}",
            actor=access,
        )
    db.commit()
