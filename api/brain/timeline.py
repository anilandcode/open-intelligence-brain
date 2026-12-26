"""Scoped episodic projections and explicitly captured job history."""

from datetime import UTC, datetime, timedelta
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import and_, func, literal, or_, select, union_all
from sqlalchemy.orm import Session

from .access import WorkspaceAccess, read_actor, require_scope
from .harness import Turn
from .jobs import ClientLabel, _read_job, _scope
from .models import (
    AuditEvent,
    EpisodicEvent,
    Job,
    JobCheckpoint,
    Knowledge,
    KnowledgeRevision,
    Source,
    SourceSpan,
    SourceVersion,
    new_id,
    now_utc,
)
from .plugins.models import ToolCall
from .schemas import SourceCreate

EventType = Literal[
    "job_created", "checkpoint", "handoff", "source", "transcript", "approval", "turn", "tool_call"
]
TimelineClock = Literal["occurred_at", "recorded_at"]


def utc(value: datetime) -> datetime:
    return value.astimezone(UTC) if value.tzinfo else value.replace(tzinfo=UTC)


class TimelineQuery(BaseModel):
    event_type: EventType | None = None
    since: datetime | None = None
    until: datetime | None = None
    clock: TimelineClock = "occurred_at"
    limit: int = Field(default=50, ge=1, le=200)

    @model_validator(mode="after")
    def ordered_times(self):
        if self.since and self.until and utc(self.since) >= utc(self.until):
            raise ValueError("since must precede until")
        return self


class TimelineEvent(BaseModel):
    id: str
    job_id: str | None
    event_type: EventType
    occurred_at: datetime
    recorded_at: datetime
    sensitivity: str
    actor: str
    client: str | None
    summary: str
    source_id: str | None
    source_version_id: str | None
    source_span_id: str | None
    source_excerpt: str | None
    span_start: int | None
    span_end: int | None
    knowledge_id: str | None
    revision_id: str | None

    @field_validator("occurred_at", "recorded_at")
    @classmethod
    def normalize_timestamp(cls, value: datetime) -> datetime:
        return utc(value)


def capture_event(
    db: Session,
    job: Job,
    access: WorkspaceAccess,
    *,
    event_type: EventType,
    client: str,
    summary: str,
    occurred_at: datetime | None = None,
    source: Source | None = None,
) -> None:
    now = now_utc()
    db.add(
        EpisodicEvent(
            id=new_id("ep"),
            workspace_id=job.workspace_id,
            job_id=job.id,
            event_type=event_type,
            sensitivity=source.sensitivity if source else job.sensitivity,
            actor=read_actor(access),
            client=client,
            summary=summary,
            occurred_at=utc(occurred_at) if occurred_at else now,
            recorded_at=now,
            source_id=source.id if source else None,
        )
    )


def query_timeline(
    db: Session, access: WorkspaceAccess, query: TimelineQuery, job_id: str | None = None
) -> list[TimelineEvent]:
    scope = _scope(db, access)
    if job_id is not None:
        _read_job(db, scope, job_id)
    require_scope(access, "memory:read")
    jobs = select(Job.id).where(
        Job.workspace_id == scope.workspace_id, Job.sensitivity.in_(scope.permitted)
    )
    sources = scope.source_ids()
    event = EpisodicEvent

    def project(
        id,
        kind,
        happened,
        sensitivity,
        summary,
        *,
        job=None,
        recorded=None,
        actor=None,
        client=None,
        source=None,
        knowledge=None,
        revision=None,
    ):
        return select(
            id.label("id"),
            literal(kind).label("event_type"),
            happened.label("occurred_at"),
            (happened if recorded is None else recorded).label("recorded_at"),
            sensitivity.label("sensitivity"),
            summary.label("summary"),
            (literal("system") if actor is None else actor).label("actor"),
            (literal(None) if client is None else client).label("client"),
            (literal(None) if job is None else job).label("job_id"),
            (literal(None) if source is None else source).label("source_id"),
            (literal(None) if knowledge is None else knowledge).label("knowledge_id"),
            (literal(None) if revision is None else revision).label("revision_id"),
        )

    def audit_actor(resource_type, resource_id, actions, at, parent):
        return (
            select(AuditEvent.actor_id)
            .where(
                AuditEvent.workspace_id == scope.workspace_id,
                AuditEvent.resource_type == resource_type,
                AuditEvent.resource_id == resource_id,
                AuditEvent.action.in_(actions),
                AuditEvent.created_at >= at,
            )
            .order_by(AuditEvent.created_at, AuditEvent.id)
            .limit(1)
            .correlate(parent)
            .scalar_subquery()
        )

    checkpoint = JobCheckpoint
    revision = KnowledgeRevision
    linked = event.__table__.alias("linked_source")
    projected = union_all(
        select(
            event.id,
            event.event_type,
            event.occurred_at,
            event.recorded_at,
            event.sensitivity,
            event.summary,
            event.actor,
            event.client,
            event.job_id,
            event.source_id,
            event.knowledge_id,
            event.revision_id,
        ).where(event.workspace_id == scope.workspace_id, event.redacted_at.is_(None)),
        project(
            Job.id,
            "job_created",
            Job.created_at,
            Job.sensitivity,
            Job.title,
            job=Job.id,
            client=Job.created_by_client,
            actor=Job.created_by_actor,
        ).where(Job.id.in_(jobs)),
        project(
            checkpoint.id,
            "checkpoint",
            checkpoint.created_at,
            Job.sensitivity,
            checkpoint.summary,
            job=Job.id,
            client=checkpoint.client,
            actor=checkpoint.actor,
        )
        .join(Job, Job.id == checkpoint.job_id)
        .where(Job.id.in_(jobs)),
        project(
            Source.id,
            "source",
            Source.created_at,
            Source.sensitivity,
            Source.title,
            source=Source.id,
            actor=func.coalesce(
                audit_actor("source", Source.id, ("source.ingested",), Source.created_at, Source),
                "system",
            ),
        ).where(
            Source.id.in_(sources),
            ~select(event.id).where(event.source_id == Source.id).exists(),
        ),
        project(
            revision.id,
            "approval",
            revision.approved_at,
            Source.sensitivity,
            revision.statement,
            source=Source.id,
            knowledge=Knowledge.id,
            revision=revision.id,
            job=linked.c.job_id,
            client=linked.c.client,
            actor=func.coalesce(
                audit_actor(
                    "knowledge",
                    revision.knowledge_id,
                    ("knowledge.approved", "knowledge.updated"),
                    revision.approved_at,
                    revision,
                ),
                "system",
            ),
        )
        .select_from(revision)
        .join(Knowledge, Knowledge.id == revision.knowledge_id)
        .join(Source, Source.id == revision.source_id)
        .outerjoin(
            linked,
            and_(linked.c.source_id == Source.id, linked.c.workspace_id == scope.workspace_id),
        )
        .where(
            Knowledge.workspace_id == scope.workspace_id,
            Knowledge.source_id.in_(sources),
            Source.id.in_(sources),
        ),
        project(
            Turn.id,
            "turn",
            Turn.created_at,
            literal("private"),
            literal("Agent turn started"),
        ).where(Turn.workspace_id == scope.workspace_id),
        project(
            ToolCall.id,
            "tool_call",
            ToolCall.created_at,
            literal("private"),
            literal("Provider tool called"),
            actor=func.coalesce(func.nullif(ToolCall.actor_id, ""), "system"),
        ).where(ToolCall.workspace_id == scope.workspace_id),
    ).subquery()
    clock = getattr(projected.c, query.clock)
    stmt = (
        select(
            *projected.c,
            func.coalesce(revision.source_version_id, SourceVersion.id).label("source_version_id"),
            revision.source_span_id,
            func.coalesce(SourceSpan.text, revision.source_excerpt).label("source_excerpt"),
            SourceSpan.start_offset.label("span_start"),
            SourceSpan.end_offset.label("span_end"),
        )
        .outerjoin(revision, revision.id == projected.c.revision_id)
        .outerjoin(
            SourceVersion,
            and_(
                SourceVersion.source_id == projected.c.source_id,
                SourceVersion.version == 1,
                projected.c.event_type.in_(("source", "transcript")),
            ),
        )
        .outerjoin(SourceSpan, SourceSpan.id == revision.source_span_id)
        .where(
            projected.c.sensitivity.in_(scope.permitted),
            or_(projected.c.job_id.is_(None), projected.c.job_id.in_(jobs)),
            or_(projected.c.source_id.is_(None), projected.c.source_id.in_(sources)),
        )
    )
    if not access.has_scope("sources:read"):
        stmt = stmt.where(projected.c.event_type.not_in(("source", "transcript")))
    if not access.has_scope("brain:read"):
        stmt = stmt.where(projected.c.event_type != "approval")
    if not access.has_scope("admin"):
        stmt = stmt.where(projected.c.event_type.not_in(("turn", "tool_call")))
    if job_id is not None:
        stmt = stmt.where(projected.c.job_id == job_id)
    if query.event_type is not None:
        stmt = stmt.where(projected.c.event_type == query.event_type)
    if query.since is not None:
        stmt = stmt.where(clock >= utc(query.since))
    if query.until is not None:
        stmt = stmt.where(clock < utc(query.until))
    rows = db.execute(stmt.order_by(clock.desc(), projected.c.id.desc()).limit(query.limit))
    return [TimelineEvent.model_validate(row) for row in reversed(rows.mappings().all())]


class JobSourceCapture(SourceCreate):
    model_config = ConfigDict(extra="forbid")

    sensitivity: Literal["public", "internal", "private"] = "private"
    client: ClientLabel = "api"
    occurred_at: datetime | None = None


class TranscriptCapture(JobSourceCapture):
    kind: Literal["transcript"] = "transcript"
    retention_days: int = Field(default=30, ge=1, le=365)


def capture_job_source(
    db: Session, access: WorkspaceAccess, job_id: str, payload: JobSourceCapture
) -> Source:
    from .services import create_source_with_proposals

    scope = _scope(db, access)
    job = _read_job(db, scope, job_id)
    require_scope(access, "memory:write")
    require_scope(access, "sources:write")
    if payload.kind == "transcript" and not isinstance(payload, TranscriptCapture):
        raise HTTPException(status_code=422, detail="Use the transcript capture endpoint")
    transcript = isinstance(payload, TranscriptCapture)
    if transcript and not job.capture_transcripts:
        raise HTTPException(
            status_code=409, detail="Transcript capture is not enabled for this job"
        )
    if not scope.may_read(payload.sensitivity):
        raise HTTPException(status_code=404, detail="Job not found")
    return create_source_with_proposals(
        db,
        SourceCreate(
            title=payload.title,
            content=payload.content,
            kind=payload.kind,
            sensitivity=payload.sensitivity,
        ),
        scope.workspace_id,
        actor=access,
        allow_auto_approval=False,
        index_externally=False,
        expires_at=now_utc() + timedelta(days=payload.retention_days) if transcript else None,
        job=job,
        client=payload.client,
        occurred_at=payload.occurred_at,
    )


def capture_transcript(
    db: Session, access: WorkspaceAccess, job_id: str, payload: TranscriptCapture
) -> Source:
    return capture_job_source(db, access, job_id, payload)
