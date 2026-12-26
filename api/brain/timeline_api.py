"""REST transport for episodic history."""

from typing import Annotated

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from .access import require_in_workspace, require_scope
from .jobs_api import Caller, Database
from .models import Source
from .services import redact_source
from .timeline import (
    JobSourceCapture,
    TimelineEvent,
    TimelineQuery,
    TranscriptCapture,
    capture_job_source,
    capture_transcript,
    query_timeline,
)

router = APIRouter(prefix="/api/v1", tags=["Timeline"])
Options = Annotated[TimelineQuery, Query()]


class CapturedSource(BaseModel):
    source_id: str


@router.get("/timeline")
def timeline(options: Options, db: Database, access: Caller) -> list[TimelineEvent]:
    return query_timeline(db, access, options)


@router.get("/jobs/{job_id}/timeline")
def job_timeline(
    job_id: str, options: Options, db: Database, access: Caller
) -> list[TimelineEvent]:
    return query_timeline(db, access, options, job_id)


@router.post("/jobs/{job_id}/sources", status_code=201)
def job_source(
    job_id: str, payload: JobSourceCapture, db: Database, access: Caller
) -> CapturedSource:
    return CapturedSource(source_id=capture_job_source(db, access, job_id, payload).id)


@router.post("/jobs/{job_id}/transcripts", status_code=201)
def job_transcript(
    job_id: str, payload: TranscriptCapture, db: Database, access: Caller
) -> CapturedSource:
    return CapturedSource(source_id=capture_transcript(db, access, job_id, payload).id)


@router.post("/sources/{source_id}/redact", status_code=204)
def redact(source_id: str, db: Database, access: Caller) -> None:
    require_scope(access, "sources:write")
    if not access.can_administer:
        raise HTTPException(status_code=403, detail="Only an owner or admin can redact sources")
    source = require_in_workspace(db, access, Source, source_id, include_unavailable=True)
    redact_source(db, source, access)
