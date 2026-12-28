"""Admin credential management and the laptop's completion-only protocol."""

import json
import secrets
import time
from datetime import datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from .access import (
    ReadScope,
    WorkspaceAccess,
    actor_ref,
    audit_access,
    require_scope,
    resolve_request_access,
)
from .database import get_db
from .laptop_bridge import (
    LEASE_SECONDS,
    ONLINE_TTL_SECONDS,
    POLL_SECONDS,
    PROTOCOL_PATH,
    LaptopBridgeJob,
    LaptopBridgeToken,
    hash_token,
    is_token_online,
    job_signals,
    workspace_signals,
)
from .local_agents import AGENTS
from .models import now_utc

router = APIRouter(prefix=PROTOCOL_PATH, tags=["Laptop bridge"])
_bearer = HTTPBearer(auto_error=False)

AGENT_ERRORS = frozenset(
    {
        "agent_failed",
        "agent_not_installed",
        "agent_not_runnable",
        "agent_not_signed_in",
        "agent_timeout",
        "agent_usage_limit",
        "invalid_agent_model",
        "no_text_in_reply",
        "prompt_too_long_for_agent",
        "unknown_agent",
        "unreadable_reply",
    }
)


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TokenCreate(_Body):
    name: Annotated[str, Field(min_length=1, max_length=80, pattern=r"\S")]


class TokenRead(BaseModel):
    id: str
    workspace_id: str
    name: str
    token_prefix: str
    created_at: datetime
    revoked_at: datetime | None
    last_seen_at: datetime | None
    agent_kinds: list[str]
    bridge_id: str | None
    online: bool


class TokenCreated(TokenRead):
    token: str


class Heartbeat(_Body):
    agent_kinds: list[str] | None = Field(default=None, max_length=len(AGENTS))

    @field_validator("agent_kinds")
    @classmethod
    def _valid_agents(cls, kinds: list[str] | None) -> list[str] | None:
        if kinds is not None and (len(set(kinds)) != len(kinds) or set(kinds) - AGENTS.keys()):
            raise ValueError("invalid_agent_kinds")
        return kinds


class Register(Heartbeat):
    agent_kinds: list[str] = Field(min_length=1, max_length=len(AGENTS))
    bridge_id: str = Field(min_length=1, max_length=64)


class Claim(_Body):
    wait_seconds: float = Field(default=0.0, allow_inf_nan=False)


class JobResult(_Body):
    fence_token: int = Field(ge=1)
    ok: bool
    text: str = Field(default="", max_length=1_000_000)
    input_tokens: int | None = Field(default=None, ge=0, le=2_147_483_647)
    output_tokens: int | None = Field(default=None, ge=0, le=2_147_483_647)
    error_code: str = Field(default="", max_length=80)


def _admin(
    db: Session = Depends(get_db),
    x_brain_token: str = Header(""),
    x_brain_session: str = Header(""),
    x_brain_workspace: str | None = Header(None),
) -> WorkspaceAccess:
    access = resolve_request_access(db, x_brain_token, x_brain_session, x_brain_workspace)
    require_scope(access, "admin")
    if not access.can_administer:
        raise HTTPException(403, "Only an owner or admin can manage laptop bridges")
    return access


def _read(token: LaptopBridgeToken) -> TokenRead:
    return TokenRead(
        id=token.id,
        workspace_id=token.workspace_id,
        name=token.name,
        token_prefix=token.token_prefix,
        created_at=token.created_at,
        revoked_at=token.revoked_at,
        last_seen_at=token.last_seen_at,
        agent_kinds=json.loads(token.agent_kinds),
        bridge_id=token.bridge_id,
        online=is_token_online(token),
    )


@router.post("/tokens", response_model=TokenCreated, status_code=201)
def create_token(
    body: TokenCreate,
    response: Response,
    access: WorkspaceAccess = Depends(_admin),
    db: Session = Depends(get_db),
) -> TokenCreated:
    if not ReadScope.of(access).may_read("private"):
        raise HTTPException(403, "bridge_requires_private_access")
    raw = secrets.token_urlsafe(32)
    token = LaptopBridgeToken(
        workspace_id=access.workspace_id,
        name=body.name.strip(),
        token_hash=hash_token(raw),
        token_prefix=raw[:8],
        created_by=actor_ref(access)[1],
    )
    db.add(token)
    db.flush()
    audit_access(db, access, "laptop_bridge.token_created", token.id)
    db.commit()
    response.headers["Cache-Control"] = "no-store"
    return TokenCreated(**_read(token).model_dump(), token=raw)


@router.get("/tokens", response_model=list[TokenRead])
def list_tokens(
    access: WorkspaceAccess = Depends(_admin),
    db: Session = Depends(get_db),
) -> list[TokenRead]:
    query = ReadScope.of(access).apply(select(LaptopBridgeToken), LaptopBridgeToken)
    return [
        _read(token)
        for token in db.scalars(query.order_by(LaptopBridgeToken.created_at, LaptopBridgeToken.id))
    ]


@router.post("/tokens/{token_id}/revoke", response_model=TokenRead)
def revoke_token(
    token_id: str,
    access: WorkspaceAccess = Depends(_admin),
    db: Session = Depends(get_db),
) -> TokenRead:
    filters = (
        LaptopBridgeToken.workspace_id == access.workspace_id,
        LaptopBridgeToken.id == token_id,
    )
    token = db.scalar(
        update(LaptopBridgeToken)
        .where(*filters, LaptopBridgeToken.revoked_at.is_(None))
        .values(revoked_at=now_utc())
        .returning(LaptopBridgeToken)
    )
    if token is not None:
        audit_access(db, access, "laptop_bridge.token_revoked", token.id)
        db.commit()
        workspace_signals.notify(access.workspace_id)
        return _read(token)
    token = db.scalar(select(LaptopBridgeToken).where(*filters))
    if token is None:
        raise HTTPException(404, "laptop_bridge_token_not_found")
    return _read(token)


def _unauthorized() -> HTTPException:
    return HTTPException(401, "invalid_bridge_token", headers={"WWW-Authenticate": "Bearer"})


def _token_digest(
    bearer: HTTPAuthorizationCredentials | None = Depends(_bearer),
    x_brain_token: str = Header(""),
    x_brain_session: str = Header(""),
) -> str:
    if bearer is None or len(bearer.credentials) != 43 or x_brain_token or x_brain_session:
        raise _unauthorized()
    return hash_token(bearer.credentials)


def _credential_filter(digest: str):
    return LaptopBridgeToken.token_hash == digest, LaptopBridgeToken.revoked_at.is_(None)


def _touch(db: Session, digest: str, **changes) -> LaptopBridgeToken:
    token = db.scalar(
        update(LaptopBridgeToken)
        .where(*_credential_filter(digest))
        .values(last_seen_at=now_utc(), **changes)
        .returning(LaptopBridgeToken)
    )
    if token is None:
        raise _unauthorized()
    return token


@router.post("/register")
def register(
    body: Register,
    digest: str = Depends(_token_digest),
    db: Session = Depends(get_db),
) -> dict:
    token = _touch(db, digest, agent_kinds=json.dumps(body.agent_kinds), bridge_id=body.bridge_id)
    db.commit()
    workspace_signals.notify(token.workspace_id)
    return {
        "workspace_id": token.workspace_id,
        "token_id": token.id,
        "online_ttl_seconds": ONLINE_TTL_SECONDS,
    }


@router.post("/heartbeat")
def heartbeat(
    body: Heartbeat | None = None,
    digest: str = Depends(_token_digest),
    db: Session = Depends(get_db),
) -> dict:
    changes = (
        {"agent_kinds": json.dumps(body.agent_kinds)}
        if body is not None and body.agent_kinds is not None
        else {}
    )
    token = _touch(db, digest, **changes)
    db.commit()
    if changes:
        workspace_signals.notify(token.workspace_id)
    return {"ok": True, "online_ttl_seconds": ONLINE_TTL_SECONDS}


def _pending(token: LaptopBridgeToken, now: datetime):
    return (
        LaptopBridgeJob.workspace_id == token.workspace_id,
        LaptopBridgeJob.status == "pending",
        LaptopBridgeJob.deadline_at > now,
        LaptopBridgeJob.agent_kind.in_(json.loads(token.agent_kinds)),
    )


def _claim(db: Session, token: LaptopBridgeToken) -> dict | None:
    now = now_utc()
    pending = _pending(token, now)
    candidate = (
        select(LaptopBridgeJob.id)
        .where(*pending)
        .order_by(LaptopBridgeJob.created_at, LaptopBridgeJob.id)
        .limit(1)
        .scalar_subquery()
    )
    job = db.scalar(
        update(LaptopBridgeJob)
        .where(*pending, LaptopBridgeJob.id == candidate)
        .values(
            status="claimed",
            claimed_by_token_id=token.id,
            fence_token=LaptopBridgeJob.fence_token + 1,
            lease_expires_at=now + timedelta(seconds=LEASE_SECONDS),
        )
        .returning(LaptopBridgeJob)
    )
    if job is None:
        return None
    payload = {
        "id": job.id,
        "fence_token": job.fence_token,
        "agent_kind": job.agent_kind,
        "model": job.model,
        "system": job.system_prompt,
        "user": job.user_prompt,
        "temperature": job.temperature,
        "json_mode": job.json_mode,
    }
    job.system_prompt = job.user_prompt = ""
    return payload


@router.post("/jobs/claim")
def claim_job(
    body: Claim | None = None,
    digest: str = Depends(_token_digest),
    db: Session = Depends(get_db),
) -> dict:
    deadline = time.monotonic() + min(15.0, max(0.0, body.wait_seconds if body else 0.0))
    token = _touch(db, digest)
    workspace_id = token.workspace_id
    db.execute(
        update(LaptopBridgeJob)
        .where(
            LaptopBridgeJob.workspace_id == workspace_id,
            LaptopBridgeJob.status.in_(("pending", "claimed")),
            LaptopBridgeJob.deadline_at <= now_utc(),
        )
        .values(status="expired", system_prompt="", user_prompt="")
    )
    payload = _claim(db, token)
    db.commit()
    while payload is None and (remaining := deadline - time.monotonic()) > 0:
        event = workspace_signals.listen(workspace_id)
        token = db.scalar(select(LaptopBridgeToken).where(*_credential_filter(digest)))
        if token is None:
            raise _unauthorized()
        available = db.scalar(
            select(LaptopBridgeJob.id).where(*_pending(token, now_utc())).limit(1)
        )
        db.rollback()
        if available is not None:
            payload = _claim(db, _touch(db, digest))
            db.commit()
        elif not event.is_set():
            event.wait(min(POLL_SECONDS, remaining))
    return {"job": payload}


@router.post("/jobs/{job_id}/result")
def submit_result(
    job_id: str,
    body: JobResult,
    digest: str = Depends(_token_digest),
    db: Session = Depends(get_db),
) -> dict:
    token = _touch(db, digest)
    filters = (LaptopBridgeJob.workspace_id == token.workspace_id, LaptopBridgeJob.id == job_id)
    if db.scalar(select(LaptopBridgeJob.id).where(*filters)) is None:
        raise HTTPException(404, "laptop_bridge_job_not_found")
    now = now_utc()
    success = body.ok and bool(body.text.strip())
    error = body.error_code if body.error_code in AGENT_ERRORS else "bridge_agent_failed"
    updated = db.execute(
        update(LaptopBridgeJob)
        .where(
            *filters,
            LaptopBridgeJob.status == "claimed",
            LaptopBridgeJob.claimed_by_token_id == token.id,
            LaptopBridgeJob.fence_token == body.fence_token,
            LaptopBridgeJob.lease_expires_at > now,
            LaptopBridgeJob.deadline_at > now,
        )
        .values(
            status="completed" if success else "failed",
            result_text=body.text if success else None,
            input_tokens=body.input_tokens if success else None,
            output_tokens=body.output_tokens if success else None,
            error_code=None if success else error,
            completed_at=now,
        )
    )
    if not updated.rowcount:
        raise HTTPException(409, "stale_bridge_job")
    db.commit()
    job_signals.notify(job_id)
    return {"ok": True}
