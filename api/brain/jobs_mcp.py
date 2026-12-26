"""Register a shared handoff contract on the local and hosted MCP transports."""

import json
from collections.abc import Callable
from typing import Annotated

from fastapi import HTTPException
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field, JsonValue, ValidationError
from sqlalchemy.orm import Session

from .access import AccessDenied, WorkspaceAccess, set_workspace_context
from .database import SessionLocal
from .jobs import (
    ArtifactCreate,
    CheckpointCreate,
    ClientLabel,
    Goal,
    JobConflict,
    JobCreate,
    JobDetail,
    JobRead,
    JobResume,
    JobStatus,
    ResumeOptions,
    Sensitivity,
    Summary,
    Title,
    WorkingLine,
    checkpoint_job,
    create_job,
    inspect_job,
    list_jobs,
    resume_job,
)


def register_job_tools(server: MCPServer, resolve_caller: Callable[[Session], WorkspaceAccess]):
    read_only = ToolAnnotations(read_only_hint=True, open_world_hint=False)
    write = ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=False)

    def run(operation, *args):
        with SessionLocal() as db:
            try:
                access = resolve_caller(db)
                set_workspace_context(db, access.workspace_id)
                return operation(db, access, *args)
            except (PermissionError, AccessDenied) as exc:
                raise ToolError("Job not found") from exc
            except HTTPException as exc:
                raise ToolError(str(exc.detail)) from exc
            except JobConflict as exc:
                raise ToolError(json.dumps(exc.detail())) from exc

    @server.tool(title="Create a shared-context job", annotations=write)
    def job_create(
        title: Title,
        goal: Goal,
        client: ClientLabel = "mcp",
        sensitivity: Sensitivity = "internal",
    ) -> JobRead:
        """Save a goal for handoff. Jobs are working state, never approved knowledge."""
        return run(
            create_job, JobCreate(title=title, goal=goal, client=client, sensitivity=sensitivity)
        )

    @server.tool(title="List shared-context jobs", annotations=read_only)
    def job_list(limit: Annotated[int, Field(ge=1, le=100)] = 30) -> list[JobRead]:
        """List the most recently updated jobs you can read in your workspace."""
        return run(list_jobs, limit)

    @server.tool(title="Inspect a shared-context job", annotations=read_only)
    def job_inspect(job_id: str) -> JobDetail:
        """Read the job version, latest checkpoint, and visible artifacts."""
        return run(inspect_job, job_id)

    @server.tool(title="Resume a shared-context job", annotations=read_only)
    def job_resume(
        job_id: str,
        limit: Annotated[int, Field(ge=1, le=20)] = 8,
        max_chars: Annotated[int, Field(ge=500, le=12_000)] = 6_000,
    ) -> JobResume:
        """Resume by ID without restating the brief. Only the approved section is canonical."""
        return run(resume_job, job_id, ResumeOptions(limit=limit, max_chars=max_chars))

    @server.tool(title="Checkpoint a shared-context job", annotations=write)
    def job_checkpoint(
        job_id: str,
        expected_version: Annotated[int, Field(ge=1)],
        summary: Summary,
        client: ClientLabel = "mcp",
        status: JobStatus | None = None,
        next_steps: list[WorkingLine] | None = None,
        decisions: list[WorkingLine] | None = None,
        open_questions: list[WorkingLine] | None = None,
        unreviewed_drafts: list[WorkingLine] | None = None,
        metadata: dict[str, JsonValue] | None = None,
        artifacts: list[ArtifactCreate] | None = None,
    ) -> JobDetail:
        """Append unreviewed working state using the version you read. Conflicts include the latest checkpoint."""
        try:
            payload = CheckpointCreate(
                expected_version=expected_version,
                client=client,
                summary=summary,
                status=status,
                next_steps=next_steps or [],
                decisions=decisions or [],
                open_questions=open_questions or [],
                unreviewed_drafts=unreviewed_drafts or [],
                metadata=metadata or {},
                artifacts=artifacts or [],
            )
        except ValidationError as exc:
            fields = ", ".join(str(error["loc"][0]) for error in exc.errors())
            raise ToolError(f"Invalid checkpoint fields: {fields}") from exc
        return run(checkpoint_job, job_id, payload)
