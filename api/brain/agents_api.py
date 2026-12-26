"""REST transport for the agent registry and orchestrated runs."""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from sqlalchemy.orm import Session

from .access import WorkspaceAccess, resolve_request_access
from .agency_personas import (
    PersonaDetailRead,
    PersonaDivisionRead,
    PersonaSummaryRead,
    get_persona,
    list_divisions,
    list_personas,
)
from .database import get_db
from .external_workers import (
    WorkerClaim,
    WorkerHeartbeat,
    WorkerHeartbeatRead,
    WorkerLeaseRead,
    WorkerResult,
    claim,
    heartbeat,
)
from .external_workers import submit_result as submit_run_result
from .orchestrator import (
    AgentRead,
    AgentUpdate,
    DeliveryCreate,
    RunCreate,
    RunDetail,
    cancel_run,
    dispatch_run,
    inspect_run,
    list_agents,
    list_runs,
    stage_delivery,
    update_agent,
)
from .work import (
    ClaimResponse,
    LeaseState,
    ResultResponse,
    WorkClaim,
    WorkHeartbeat,
    WorkRead,
    WorkRelease,
    WorkResult,
    claim_work,
    heartbeat_work,
    list_work,
    release_work,
    submit_result,
)

router = APIRouter(prefix="/api/v1", tags=["Agents"])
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
            raise HTTPException(status_code=404, detail="Agent run not found") from exc
        raise


Caller = Annotated[WorkspaceAccess, Depends(_resolve_access)]


@router.get("/personas/divisions")
def persona_divisions(access: Caller) -> list[PersonaDivisionRead]:
    return list_divisions()


@router.get("/personas")
def personas(
    access: Caller,
    q: str | None = None,
    division: str | None = None,
    limit: Annotated[int, Query(ge=1, le=300)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[PersonaSummaryRead]:
    return list_personas(q, division, limit, offset)


@router.get("/personas/{slug}")
def persona_detail(
    slug: str, access: Caller, task: str | None = None, job_id: str | None = None
) -> PersonaDetailRead:
    return get_persona(slug, task, job_id)


@router.get("/agents")
def agents(db: Database, access: Caller) -> list[AgentRead]:
    return list_agents(db, access)


@router.patch("/agents/{key}")
def change_agent(key: str, payload: AgentUpdate, db: Database, access: Caller) -> AgentRead:
    return update_agent(db, access, key, payload)


@router.post("/agent-runs", status_code=201)
def dispatch(payload: RunCreate, db: Database, access: Caller) -> RunDetail:
    return dispatch_run(db, access, payload)


@router.post("/agent-runs/claim")
def worker_claim(payload: WorkerClaim, db: Database, access: Caller) -> list[WorkerLeaseRead]:
    return claim(db, access, payload)


@router.post("/agent-runs/{run_id}/heartbeat")
def worker_heartbeat(
    run_id: str, payload: WorkerHeartbeat, db: Database, access: Caller
) -> WorkerHeartbeatRead:
    return heartbeat(db, access, run_id, payload)


@router.post("/agent-runs/{run_id}/result")
def worker_result(run_id: str, payload: WorkerResult, db: Database, access: Caller) -> RunDetail:
    return submit_run_result(db, access, run_id, payload)


@router.get("/agent-runs")
def listing(
    db: Database,
    access: Caller,
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    job_id: str | None = None,
) -> list[RunDetail]:
    return list_runs(db, access, limit, job_id)


@router.get("/agent-runs/{run_id}")
def inspect(run_id: str, db: Database, access: Caller) -> RunDetail:
    return inspect_run(db, access, run_id)


@router.post("/agent-runs/{run_id}/cancel")
def cancel(run_id: str, db: Database, access: Caller) -> RunDetail:
    return cancel_run(db, access, run_id)


@router.post("/agent-runs/{run_id}/deliveries", status_code=201)
def deliver(run_id: str, payload: DeliveryCreate, db: Database, access: Caller) -> dict[str, Any]:
    return stage_delivery(db, access, run_id, payload)


@router.get("/agent-work")
def work_listing(
    db: Database, access: Caller, limit: Annotated[int, Query(ge=1, le=100)] = 30
) -> list[WorkRead]:
    return list_work(db, access, limit)


@router.post("/agent-work/claim")
def work_claim(payload: WorkClaim, db: Database, access: Caller) -> ClaimResponse:
    return claim_work(db, access, payload)


@router.post("/agent-work/{work_id}/heartbeat")
def work_heartbeat(
    work_id: str, payload: WorkHeartbeat, db: Database, access: Caller
) -> LeaseState:
    return heartbeat_work(db, access, work_id, payload)


@router.post("/agent-work/{work_id}/result")
def work_result(work_id: str, payload: WorkResult, db: Database, access: Caller) -> ResultResponse:
    return submit_result(db, access, work_id, payload)


@router.post("/agent-work/{work_id}/release")
def work_release(
    work_id: str, payload: WorkRelease, db: Database, access: Caller
) -> ResultResponse:
    return release_work(db, access, work_id, payload)
