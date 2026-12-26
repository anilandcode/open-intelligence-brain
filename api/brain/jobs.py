"""Workspace-scoped working state for handing a job from one client to another."""

import json
from datetime import datetime
from typing import Annotated, Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, JsonValue, StringConstraints, field_validator
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from .access import ReadScope, WorkspaceAccess, read_actor, require_scope
from .credentials import api_credential_is_active
from .models import Job, JobArtifact, JobCheckpoint, new_id, now_utc
from .profile import OwnerProfileRead, get_owner_profile
from .services import aware_utc

Sensitivity = Literal["public", "internal", "private"]
JobStatus = Literal["active", "paused", "completed", "canceled"]
ClientLabel = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=240)]
Goal = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4_000)]
Summary = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2_000)]
WorkingLine = Annotated[str, StringConstraints(min_length=1, max_length=2_000)]
ARTIFACT_LIMIT = 12


class JobCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: Title
    goal: Goal
    client: ClientLabel = "api"
    sensitivity: Sensitivity = "internal"
    capture_transcripts: bool = False


class ArtifactCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=40)]
    title: Title
    content: str = Field(default="", max_length=8_000)
    uri: str | None = Field(default=None, max_length=2_000)
    sensitivity: Sensitivity = "internal"


class CheckpointState(BaseModel):
    next_steps: list[WorkingLine] = Field(default_factory=list, max_length=12)
    decisions: list[WorkingLine] = Field(default_factory=list, max_length=12)
    open_questions: list[WorkingLine] = Field(default_factory=list, max_length=12)
    unreviewed_drafts: list[WorkingLine] = Field(default_factory=list, max_length=12)
    metadata: dict[str, JsonValue] = Field(default_factory=dict)

    @field_validator("metadata")
    @classmethod
    def bound_metadata(cls, value: dict[str, JsonValue]) -> dict[str, JsonValue]:
        if len(json.dumps(value, ensure_ascii=False)) > 8_000:
            raise ValueError("Checkpoint metadata must not exceed 8000 characters")
        return value


class CheckpointCreate(CheckpointState):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=1)
    client: ClientLabel = "api"
    summary: Summary
    status: JobStatus | None = None
    artifacts: list[ArtifactCreate] = Field(default_factory=list, max_length=ARTIFACT_LIMIT)


class JobRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    workspace_id: str
    title: str
    goal: str
    status: JobStatus
    sensitivity: Sensitivity
    capture_transcripts: bool
    version: int
    created_by_client: str
    created_by_actor: str
    last_client: str
    last_actor: str
    created_at: datetime
    updated_at: datetime

    @field_validator("created_at", "updated_at")
    @classmethod
    def normalize_timestamp(cls, value: datetime) -> datetime:
        return aware_utc(value)


class CheckpointRead(CheckpointState):
    id: str
    job_id: str
    version: int
    client: str
    actor: str
    summary: str
    created_at: datetime

    @field_validator("created_at")
    @classmethod
    def normalize_timestamp(cls, value: datetime) -> datetime:
        return aware_utc(value)


class ArtifactRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    job_id: str
    checkpoint_version: int | None
    kind: str
    title: str
    content: str
    uri: str | None
    sensitivity: Sensitivity
    client: str
    actor: str
    created_at: datetime

    @field_validator("created_at")
    @classmethod
    def normalize_timestamp(cls, value: datetime) -> datetime:
        return aware_utc(value)


class JobDetail(BaseModel):
    job: JobRead
    latest_checkpoint: CheckpointRead | None
    artifacts: list[ArtifactRead]


class ResumeOptions(BaseModel):
    limit: int = Field(default=8, ge=1, le=20)
    max_chars: int = Field(default=6_000, ge=500, le=12_000)
    client: ClientLabel = "api"


class JobResume(JobDetail):
    canonical_knowledge: list[dict[str, JsonValue]]
    owner_profile: OwnerProfileRead | None
    unreviewed_drafts: list[str]
    brief: str


class JobConflict(Exception):
    def __init__(self, current_version: int, latest_checkpoint: CheckpointRead | None):
        super().__init__("Job version conflict")
        self.current_version = current_version
        self.latest_checkpoint = latest_checkpoint

    def detail(self) -> dict:
        return {
            "message": str(self),
            "current_version": self.current_version,
            "latest_checkpoint": (
                self.latest_checkpoint.model_dump(mode="json") if self.latest_checkpoint else None
            ),
        }


def _not_found() -> HTTPException:
    return HTTPException(status_code=404, detail="Job not found")


def _scope(db: Session, access: WorkspaceAccess) -> ReadScope:
    if access.credential_id and not api_credential_is_active(db, access.credential_id):
        raise _not_found()
    return ReadScope.of(access)


def _visible_jobs(statement, scope: ReadScope):
    return statement.where(
        Job.workspace_id == scope.workspace_id, Job.sensitivity.in_(scope.permitted)
    )


def _read_job(db: Session, scope: ReadScope, job_id: str) -> Job:
    job = db.scalar(
        _visible_jobs(select(Job).where(Job.id == job_id), scope).execution_options(
            populate_existing=True
        )
    )
    if job is None:
        raise _not_found()
    return job


def _latest_checkpoint(db: Session, job: Job) -> CheckpointRead | None:
    checkpoint = db.scalar(
        select(JobCheckpoint).where(
            JobCheckpoint.job_id == job.id, JobCheckpoint.version == job.version
        )
    )
    if checkpoint is None:
        return None
    return CheckpointRead(
        id=checkpoint.id,
        job_id=checkpoint.job_id,
        version=checkpoint.version,
        client=checkpoint.client,
        actor=checkpoint.actor,
        summary=checkpoint.summary,
        created_at=checkpoint.created_at,
        **json.loads(checkpoint.state_json),
    )


def _detail(db: Session, scope: ReadScope, job: Job) -> JobDetail:
    artifacts = db.scalars(
        select(JobArtifact)
        .where(
            JobArtifact.job_id == job.id,
            JobArtifact.sensitivity.in_(scope.permitted),
            (JobArtifact.checkpoint_version <= job.version)
            | JobArtifact.checkpoint_version.is_(None),
        )
        .order_by(JobArtifact.created_at.desc(), JobArtifact.id.desc())
        .limit(ARTIFACT_LIMIT)
    )
    return JobDetail(
        job=JobRead.model_validate(job),
        latest_checkpoint=_latest_checkpoint(db, job),
        artifacts=[ArtifactRead.model_validate(artifact) for artifact in artifacts],
    )


def create_job(db: Session, access: WorkspaceAccess, payload: JobCreate) -> JobRead:
    scope = _scope(db, access)
    require_scope(access, "memory:write")
    if not scope.may_read(payload.sensitivity):
        raise _not_found()
    actor = read_actor(access)
    job = Job(
        id=new_id("job"),
        workspace_id=scope.workspace_id,
        title=payload.title,
        goal=payload.goal,
        sensitivity=payload.sensitivity,
        capture_transcripts=payload.capture_transcripts,
        created_by_client=payload.client,
        created_by_actor=actor,
        last_client=payload.client,
        last_actor=actor,
    )
    db.add(job)
    db.commit()
    return JobRead.model_validate(job)


def list_jobs(db: Session, access: WorkspaceAccess, limit: int) -> list[JobRead]:
    scope = _scope(db, access)
    require_scope(access, "memory:read")
    rows = db.scalars(
        _visible_jobs(select(Job), scope)
        .order_by(Job.updated_at.desc(), Job.id.desc())
        .limit(limit)
    )
    return [JobRead.model_validate(job) for job in rows]


def inspect_job(db: Session, access: WorkspaceAccess, job_id: str) -> JobDetail:
    scope = _scope(db, access)
    job = _read_job(db, scope, job_id)
    require_scope(access, "memory:read")
    return _detail(db, scope, job)


def checkpoint_job(
    db: Session, access: WorkspaceAccess, job_id: str, payload: CheckpointCreate
) -> JobDetail:
    scope = _scope(db, access)
    job = _read_job(db, scope, job_id)
    require_scope(access, "memory:read")
    require_scope(access, "memory:write")
    if job.version != payload.expected_version:
        raise JobConflict(job.version, _latest_checkpoint(db, job))
    if any(not scope.may_read(artifact.sensitivity) for artifact in payload.artifacts):
        raise _not_found()
    actor = read_actor(access)
    now = now_utc()
    version = payload.expected_version + 1
    updated = db.execute(
        _visible_jobs(update(Job), scope)
        .where(Job.id == job_id, Job.version == payload.expected_version)
        .values(
            version=version,
            status=payload.status if payload.status is not None else Job.status,
            last_client=payload.client,
            last_actor=actor,
            updated_at=now,
        )
        .execution_options(synchronize_session=False)
    )
    job = _read_job(db, scope, job_id)
    if not updated.rowcount:
        raise JobConflict(job.version, _latest_checkpoint(db, job))
    state = payload.model_dump(include=set(CheckpointState.model_fields), mode="json")
    db.add(
        JobCheckpoint(
            id=new_id("jcp"),
            job_id=job_id,
            version=version,
            client=payload.client,
            actor=actor,
            summary=payload.summary,
            state_json=json.dumps(state, ensure_ascii=False),
            created_at=now,
        )
    )
    db.add_all(
        JobArtifact(
            id=new_id("jart"),
            job_id=job_id,
            checkpoint_version=version,
            client=payload.client,
            actor=actor,
            created_at=now,
            **artifact.model_dump(),
        )
        for artifact in payload.artifacts
    )
    db.flush()
    result = _detail(db, scope, job)
    db.commit()
    return result


def _single_line(value: str) -> str:
    return " ".join(value.split())


def _working_state(detail: JobDetail) -> str:
    checkpoint = detail.latest_checkpoint
    if checkpoint is None:
        return "No checkpoint yet."
    lines = [f"Checkpoint v{checkpoint.version}: {_single_line(checkpoint.summary)}"]
    for label, entries in (
        ("Next steps", checkpoint.next_steps),
        ("Open questions", checkpoint.open_questions),
        ("Decisions", checkpoint.decisions),
    ):
        lines.extend(f"{label}: {_single_line(entry)}" for entry in entries)
    return "\n".join(lines)


def _brief(
    detail: JobDetail, approved: str, profile: OwnerProfileRead | None, max_chars: int
) -> str:
    checkpoint = detail.latest_checkpoint
    owner_lines = (
        [f"- [{entry.knowledge_id}] {entry.text}" for entry in (*profile.static, *profile.dynamic)]
        if profile
        else []
    )
    artifacts = [
        f"- [{artifact.id}] {_single_line(artifact.title)}" for artifact in detail.artifacts
    ]
    sections = [
        (
            "## Job goal",
            f"Title: {_single_line(detail.job.title)}\nGoal: {_single_line(detail.job.goal)}",
        ),
        ("## Working state (unreviewed)", _working_state(detail)),
        ("## Approved canonical knowledge", approved or "No approved context available."),
        ("## Owner profile (approved)", "\n".join(owner_lines) or "No readable profile items."),
        ("## Artifacts (unreviewed)", "\n".join(artifacts) or "No readable artifacts."),
        (
            "## Unreviewed drafts",
            "\n".join(f"- {_single_line(draft)}" for draft in checkpoint.unreviewed_drafts)
            if checkpoint and checkpoint.unreviewed_drafts
            else "None.",
        ),
    ]
    evidence_budget = max_chars - sum(len(heading) + 3 for heading, _ in sections)
    # Limit each section so a long goal, source or draft cannot hide the other headings.
    chunks = []
    for (heading, body), share in zip(sections, (20, 25, 25, 10, 10, 10), strict=True):
        cap = evidence_budget * share // 100
        clipped = body if len(body) <= cap else body[: cap - 1] + "…"
        chunks.append(f"{heading}\n{clipped}")
    return "\n\n".join(chunks)


def resume_job(
    db: Session, access: WorkspaceAccess, job_id: str, options: ResumeOptions
) -> JobResume:
    from .mcp_server import context_pack_scoped
    from .timeline import capture_event

    scope = _scope(db, access)
    job = _read_job(db, scope, job_id)
    require_scope(access, "memory:read")
    detail = _detail(db, scope, job)
    context = None
    profile = None
    if access.has_scope("brain:read"):
        # Context-pack telemetry writes in its own session. Release any
        # authentication write (last_used_at) before it acquires a write lock.
        db.commit()
        context = context_pack_scoped(
            _single_line(detail.job.goal)[:1_000],
            options.limit,
            options.max_chars,
            scope,
            actor=read_actor(access),
        )
        profile = get_owner_profile(db, scope, limit=min(options.limit, 4))
    checkpoint = detail.latest_checkpoint
    capture_event(
        db, job, access, event_type="handoff", client=options.client, summary="Resumed job"
    )
    db.commit()
    return JobResume(
        **dict(detail),
        canonical_knowledge=[item.model_dump(mode="json") for item in context.items]
        if context
        else [],
        owner_profile=profile if profile and profile.total_items else None,
        unreviewed_drafts=checkpoint.unreviewed_drafts if checkpoint else [],
        brief=_brief(
            detail, context.brief.split("\n", 3)[-1] if context else "", profile, options.max_chars
        ),
    )
