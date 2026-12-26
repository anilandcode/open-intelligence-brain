"""Register the agent orchestration contract on the local and hosted MCP transports."""

from collections.abc import Callable
from typing import Annotated

from fastapi import HTTPException
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field
from sqlalchemy.orm import Session

from .access import AccessDenied, WorkspaceAccess, set_workspace_context
from .database import SessionLocal
from .orchestrator import (
    AgentRead,
    RunCreate,
    RunDetail,
    cancel_run,
    dispatch_run,
    inspect_run,
    list_agents,
    list_runs,
)


def register_agent_tools(server: MCPServer, resolve_caller: Callable[[Session], WorkspaceAccess]):
    read_only = ToolAnnotations(read_only_hint=True, open_world_hint=False)
    write = ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=False)

    def run(operation, *args):
        with SessionLocal() as db:
            try:
                access = resolve_caller(db)
                set_workspace_context(db, access.workspace_id)
                return operation(db, access, *args)
            except (PermissionError, AccessDenied) as exc:
                raise ToolError("Agent run not found") from exc
            except HTTPException as exc:
                raise ToolError(str(exc.detail)) from exc

    @server.tool(title="List built-in agents", annotations=read_only)
    def agent_list() -> list[AgentRead]:
        """List the agents a run can use and what each is allowed to do."""
        return run(list_agents)

    @server.tool(title="Dispatch agents on a job", annotations=write)
    def agent_run_dispatch(
        job_id: str,
        question: Annotated[str | None, Field(max_length=4_000)] = None,
        agent: str = "auto",
        idempotency_key: Annotated[str | None, Field(max_length=80)] = None,
        client: str = "mcp",
    ) -> RunDetail:
        """Queue Researcher, Summarizer and Verifier on a job you can read.

        The result is an unreviewed draft on the job, never approved knowledge.
        Repeating a call with the same idempotency_key returns the same run.
        """
        return run(
            dispatch_run,
            RunCreate(
                job_id=job_id,
                question=question,
                agent=agent,
                idempotency_key=idempotency_key,
                client=client,
            ),
        )

    @server.tool(title="List agent runs", annotations=read_only)
    def agent_run_list(
        limit: Annotated[int, Field(ge=1, le=100)] = 20, job_id: str | None = None
    ) -> list[RunDetail]:
        """List recent agent runs you can read, newest first."""
        return run(list_runs, limit, job_id)

    @server.tool(title="Inspect an agent run", annotations=read_only)
    def agent_run_inspect(run_id: str) -> RunDetail:
        """Read a run tree: routing decision, each agent's attempts, and the result."""
        return run(inspect_run, run_id)

    @server.tool(title="Cancel an agent run", annotations=write)
    def agent_run_cancel(run_id: str) -> RunDetail:
        """Stop a run and every agent in it that has not finished."""
        return run(cancel_run, run_id)
