"""REST transport for job handoff."""

from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from sqlalchemy.orm import Session

from .access import WorkspaceAccess, resolve_request_access
from .database import get_db
from .jobs import (
    CheckpointCreate,
    JobConflict,
    JobCreate,
    JobDetail,
    JobRead,
    JobResume,
    ResumeOptions,
    checkpoint_job,
    create_job,
    inspect_job,
    list_jobs,
    resume_job,
)

router = APIRouter(prefix="/api/v1/jobs", tags=["Jobs"])
Database = Annotated[Session, Depends(get_db)]


def _resolve_access(
    db: Database,
    x_brain_token: str = Header(default=""),
    x_brain_session: str = Header(default=""),
    x_brain_workspace: str | None = Header(default=None),
) -> WorkspaceAccess:
    try:
        return resolve_request_access(db, x_brain_token, x_brain_session, x_brain_workspace)
    except HTTPException as exc:
        if exc.status_code == 401:
            raise HTTPException(status_code=404, detail="Job not found") from exc
        raise


Caller = Annotated[WorkspaceAccess, Depends(_resolve_access)]


@router.post("", status_code=201)
def create(payload: JobCreate, db: Database, access: Caller) -> JobRead:
    return create_job(db, access, payload)


@router.get("")
def listing(
    db: Database, access: Caller, limit: Annotated[int, Query(ge=1, le=100)] = 30
) -> list[JobRead]:
    return list_jobs(db, access, limit)


@router.get("/{job_id}")
def inspect(job_id: str, db: Database, access: Caller) -> JobDetail:
    return inspect_job(db, access, job_id)


@router.get("/{job_id}/resume")
def resume_get(
    job_id: str, options: Annotated[ResumeOptions, Query()], db: Database, access: Caller
) -> JobResume:
    return resume_job(db, access, job_id, options)


@router.post("/{job_id}/resume")
def resume_post(
    job_id: str, db: Database, access: Caller, payload: ResumeOptions | None = None
) -> JobResume:
    return resume_job(db, access, job_id, payload or ResumeOptions())


@router.post("/{job_id}/checkpoint")
def checkpoint(job_id: str, payload: CheckpointCreate, db: Database, access: Caller) -> JobDetail:
    try:
        return checkpoint_job(db, access, job_id, payload)
    except JobConflict as exc:
        raise HTTPException(status_code=409, detail=exc.detail()) from exc
