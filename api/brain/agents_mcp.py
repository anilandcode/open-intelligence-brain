"""Register the agent orchestration contract on the local and hosted MCP transports."""

from collections.abc import Callable
from typing import Annotated

from fastapi import HTTPException
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from .access import AccessDenied, WorkspaceAccess, set_workspace_context
from .agency_personas import PersonaDetailRead, PersonaSummaryRead, get_persona, list_personas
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
from .work import (
    ClaimResponse,
    LeaseState,
    ResultResponse,
    WorkClaim,
    WorkHeartbeat,
    WorkOutput,
    WorkRead,
    WorkRelease,
    WorkResult,
    WorkStep,
    claim_work,
    heartbeat_work,
    list_work,
    release_work,
    submit_result,
)


class AgentList(BaseModel):
    agents: list[AgentRead]


class AgentRunList(BaseModel):
    runs: list[RunDetail]


class PersonaList(BaseModel):
    personas: list[PersonaSummaryRead]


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
                detail = exc.detail
                if isinstance(detail, dict):
                    detail = f"{detail.get('code')}: {detail.get('message')}"
                raise ToolError(str(detail)) from exc

    @server.tool(title="List built-in agents", annotations=read_only)
    def agent_list() -> AgentList:
        """List the agents a run can use and what each is allowed to do."""
        return AgentList(agents=run(list_agents))

    @server.tool(title="List specialist personas", annotations=read_only)
    def persona_list(
        query: str | None = None,
        division: str | None = None,
        limit: Annotated[int, Field(ge=1, le=100)] = 30,
    ) -> PersonaList:
        """Browse specialist prompt templates without running an agent."""
        return PersonaList(personas=run(lambda _db, _access: list_personas(query, division, limit)))

    @server.tool(title="Get a specialist persona", annotations=read_only)
    def persona_get(
        slug: str,
        task: Annotated[str | None, Field(max_length=4_000)] = None,
        job_id: str | None = None,
    ) -> PersonaDetailRead:
        """Read a persona prompt with Open Brain guidance and an optional handoff."""
        return run(lambda _db, _access: get_persona(slug, task, job_id))

    @server.tool(title="Dispatch agents on a job", annotations=write)
    def agent_run_dispatch(
        job_id: str,
        question: Annotated[str | None, Field(max_length=4_000)] = None,
        agent: str = "auto",
        idempotency_key: Annotated[str | None, Field(max_length=80)] = None,
        client: str = "mcp",
        external_agents: Annotated[list[str] | None, Field(max_length=2)] = None,
        external_client: Annotated[str | None, Field(max_length=80)] = None,
        external_claim_timeout_seconds: Annotated[int | None, Field(ge=1, le=3_600)] = None,
        time_budget_seconds: Annotated[int, Field(ge=1, le=3_600)] = 120,
    ) -> RunDetail:
        """Queue Researcher, Summarizer and Verifier on a job you can read.

        The result is an unreviewed draft on the job, never approved knowledge.
        Repeating a call with the same idempotency_key returns the same run.
        List "researcher" or "summarizer" in external_agents to offer that step
        to an outside worker (agent_work_claim); the Verifier always runs built in.
        """
        return run(
            dispatch_run,
            RunCreate(
                job_id=job_id,
                question=question,
                agent=agent,
                idempotency_key=idempotency_key,
                client=client,
                external_agents=external_agents or [],
                external_client=external_client,
                external_claim_timeout_seconds=external_claim_timeout_seconds,
                time_budget_seconds=time_budget_seconds,
            ),
        )

    @server.tool(title="List agent runs", annotations=read_only)
    def agent_run_list(
        limit: Annotated[int, Field(ge=1, le=100)] = 20, job_id: str | None = None
    ) -> AgentRunList:
        """List recent agent runs you can read, newest first."""
        return AgentRunList(runs=run(list_runs, limit, job_id))

    @server.tool(title="Inspect an agent run", annotations=read_only)
    def agent_run_inspect(run_id: str) -> RunDetail:
        """Read a run tree: routing decision, each agent's attempts, and the result."""
        return run(inspect_run, run_id)

    @server.tool(title="Cancel an agent run", annotations=write)
    def agent_run_cancel(run_id: str) -> RunDetail:
        """Stop a run and every agent in it that has not finished."""
        return run(cancel_run, run_id)

    @server.tool(title="List work on offer", annotations=read_only)
    def agent_work_list(limit: Annotated[int, Field(ge=1, le=100)] = 20) -> list[WorkRead]:
        """List run steps offered to, or held by, outside workers that you may take."""
        return run(list_work, limit)

    @server.tool(title="Claim a step of an agent run", annotations=write)
    def agent_work_claim(
        worker_id: Annotated[str, Field(min_length=1, max_length=48)],
        client: str = "mcp",
        agents: Annotated[list[str] | None, Field(max_length=2)] = None,
        job_id: str | None = None,
        run_id: str | None = None,
        lease_seconds: Annotated[int, Field(ge=15, le=900)] = 120,
    ) -> ClaimResponse:
        """Take the oldest step on offer. Returns work=null when there is none.

        The work carries a lease_token: send it with every heartbeat and with
        the result. Heartbeat before lease_expires_at or the step is offered
        to another worker and your result is refused.
        """
        return run(
            claim_work,
            WorkClaim(
                worker_id=worker_id,
                client=client,
                agents=agents,
                job_id=job_id,
                run_id=run_id,
                lease_seconds=lease_seconds,
            ),
        )

    @server.tool(title="Renew a claimed step", annotations=write)
    def agent_work_heartbeat(
        work_id: str,
        lease_token: str,
        progress: Annotated[str | None, Field(max_length=400)] = None,
        lease_seconds: Annotated[int, Field(ge=15, le=900)] = 120,
    ) -> LeaseState:
        """Renew your lease and report progress. An error means stop: the run was
        cancelled or stopped, or the lease is no longer yours."""
        return run(
            heartbeat_work,
            work_id,
            WorkHeartbeat(lease_token=lease_token, progress=progress, lease_seconds=lease_seconds),
        )

    @server.tool(title="Report a claimed step's result", annotations=write)
    def agent_work_result(
        work_id: str,
        lease_token: str,
        status: str = "completed",
        output: WorkOutput | None = None,
        error: Annotated[str, Field(max_length=400)] = "",
        steps: Annotated[list[WorkStep] | None, Field(max_length=64)] = None,
    ) -> ResultResponse:
        """Report findings (researcher) or cited claims (summarizer) for a step.

        Citations the run may not read are dropped, the Verifier checks every
        claim, and the outcome is an unreviewed draft. Repeating the call with
        the same lease_token returns the first outcome.
        """
        return run(
            submit_result,
            work_id,
            WorkResult(
                lease_token=lease_token,
                status=status,
                output=output or WorkOutput(),
                error=error,
                steps=steps or [],
            ),
        )

    @server.tool(title="Give a claimed step back", annotations=write)
    def agent_work_release(
        work_id: str, lease_token: str, reason: Annotated[str, Field(max_length=400)] = ""
    ) -> ResultResponse:
        """Give a step back without a result so another worker can take it."""
        return run(release_work, work_id, WorkRelease(lease_token=lease_token, reason=reason))
