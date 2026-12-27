"""Workspace-scoped queue for completion-only laptop agents."""

import json
import time
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from threading import Event, Lock
from weakref import WeakValueDictionary

from sqlalchemy import DateTime, ForeignKey, String, Text, select, update
from sqlalchemy.orm import Mapped, Session, mapped_column

from . import local_agents, model_router
from .access import set_workspace_context
from .config import get_settings
from .database import Base, SessionLocal
from .models import new_id, now_utc
from .plugins.models import ModelProvider

BRIDGE_KIND = "laptop_bridge"
PROTOCOL_PATH = "/api/v1/laptop-bridge"
ONLINE_TTL_SECONDS = 30.0
LEASE_SECONDS = 180
POLL_SECONDS = 0.25


class LaptopBridgeToken(Base):
    __tablename__ = "laptop_bridge_tokens"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: new_id("lbtok"))
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), index=True)
    name: Mapped[str] = mapped_column(String(80))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    token_prefix: Mapped[str] = mapped_column(String(16))
    created_by: Mapped[str] = mapped_column(String(128), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    agent_kinds: Mapped[str] = mapped_column(Text, default="[]")
    bridge_id: Mapped[str | None] = mapped_column(String(64))


class LaptopBridgeJob(Base):
    __tablename__ = "laptop_bridge_jobs"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: new_id("lbjob"))
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), index=True)
    provider_id: Mapped[str] = mapped_column(String(32))
    agent_kind: Mapped[str] = mapped_column(String(40))
    model: Mapped[str] = mapped_column(String(200))
    system_prompt: Mapped[str] = mapped_column(Text)
    user_prompt: Mapped[str] = mapped_column(Text)
    temperature: Mapped[float] = mapped_column(default=0.0)
    json_mode: Mapped[bool] = mapped_column(default=False)
    status: Mapped[str] = mapped_column(String(20), default="pending", index=True)
    claimed_by_token_id: Mapped[str | None] = mapped_column(String(32))
    fence_token: Mapped[int] = mapped_column(default=0)
    deadline_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    result_text: Mapped[str | None] = mapped_column(Text)
    input_tokens: Mapped[int | None]
    output_tokens: Mapped[int | None]
    error_code: Mapped[str | None] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class _Signals:
    def __init__(self) -> None:
        self._lock = Lock()
        self._events: WeakValueDictionary[str, Event] = WeakValueDictionary()

    def listen(self, key: str) -> Event:
        with self._lock:
            event = self._events.get(key)
            if event is None:
                event = Event()
                self._events[key] = event
            return event

    def notify(self, key: str) -> None:
        with self._lock:
            event = self._events.pop(key, None)
        if event is not None:
            event.set()


workspace_signals = _Signals()
job_signals = _Signals()


def hash_token(raw: str) -> str:
    return sha256(raw.encode()).hexdigest()


def is_token_online(token: LaptopBridgeToken, now: datetime | None = None) -> bool:
    seen = token.last_seen_at
    if token.revoked_at is not None or seen is None or not json.loads(token.agent_kinds):
        return False
    if seen.tzinfo is None:
        seen = seen.replace(tzinfo=UTC)
    now = now or now_utc()
    if now.tzinfo is None:
        now = now.replace(tzinfo=UTC)
    return seen > now - timedelta(seconds=ONLINE_TTL_SECONDS)


def parse_bridge_agent_kind(url: str) -> str:
    kind = url.removeprefix("bridge://")
    if url == kind or kind not in local_agents.AGENTS:
        raise ValueError("invalid_bridge_url")
    return kind


def check_bridge_url(url: str) -> str:
    url = url.strip()
    parse_bridge_agent_kind(url)
    return url


def _online(db: Session, workspace_id: str, kind: str, now: datetime) -> bool:
    advertised = db.scalars(
        select(LaptopBridgeToken.agent_kinds).where(
            LaptopBridgeToken.workspace_id == workspace_id,
            LaptopBridgeToken.revoked_at.is_(None),
            LaptopBridgeToken.last_seen_at > now - timedelta(seconds=ONLINE_TTL_SECONDS),
        )
    )
    return any(kind in json.loads(kinds) for kinds in advertised)


def bridge_available(endpoint: model_router.Endpoint) -> bool:
    if endpoint.workspace_id is None or get_settings().strict_local:
        return False
    try:
        agent_kind = parse_bridge_agent_kind(endpoint.base_url)
    except ValueError:
        return False
    with SessionLocal() as db:
        return _online(db, endpoint.workspace_id, agent_kind, now_utc())


def laptop_bridge_adapter(
    endpoint: model_router.Endpoint, api_key: str, request: model_router.ChatRequest
) -> model_router.Completion:
    if get_settings().strict_local:
        raise model_router.EndpointError("strict_local")
    try:
        agent_kind = parse_bridge_agent_kind(endpoint.base_url)
    except ValueError as exc:
        raise model_router.EndpointError("invalid_bridge_url") from exc
    if endpoint.id is None or endpoint.workspace_id is None:
        raise model_router.EndpointError("bridge_provider_not_found")
    workspace_id = endpoint.workspace_id
    with SessionLocal() as db:
        set_workspace_context(db, workspace_id)
        provider = db.scalar(
            select(ModelProvider).where(
                ModelProvider.id == endpoint.id,
                ModelProvider.workspace_id == workspace_id,
                ModelProvider.kind == BRIDGE_KIND,
                ModelProvider.base_url == endpoint.base_url,
                ModelProvider.model == endpoint.model,
                ModelProvider.enabled.is_(True),
            )
        )
        if provider is None:
            raise model_router.EndpointError("bridge_provider_not_found")
        now = now_utc()
        if not _online(db, workspace_id, agent_kind, now):
            raise model_router.EndpointError("bridge_offline")
        deadline = time.monotonic() + endpoint.timeout
        job = LaptopBridgeJob(
            workspace_id=workspace_id,
            provider_id=endpoint.id,
            agent_kind=agent_kind,
            model=endpoint.model,
            system_prompt=request.system,
            user_prompt=request.user,
            temperature=request.temperature,
            json_mode=request.json_mode,
            deadline_at=now + timedelta(seconds=endpoint.timeout),
        )
        db.add(job)
        db.commit()
        job_id = job.id

    workspace_signals.notify(workspace_id)
    job_filter = (LaptopBridgeJob.workspace_id == workspace_id, LaptopBridgeJob.id == job_id)
    while True:
        event = job_signals.listen(job_id)
        with SessionLocal() as db:
            job = db.scalar(select(LaptopBridgeJob).where(*job_filter))
            if job is None:
                raise model_router.EndpointError("bridge_job_not_found")
            if job.status == "completed":
                result = model_router.Completion(
                    text=job.result_text or "",
                    endpoint_id=endpoint.id,
                    endpoint_name=endpoint.name,
                    model=endpoint.model,
                    input_tokens=job.input_tokens,
                    output_tokens=job.output_tokens,
                )
                job.result_text = None
                db.commit()
                return result
            if job.status == "failed":
                raise model_router.EndpointError(job.error_code or "bridge_agent_failed")
            if job.status == "expired":
                raise model_router.EndpointError("bridge_timeout")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                db.rollback()
                expired = db.execute(
                    update(LaptopBridgeJob)
                    .where(*job_filter, LaptopBridgeJob.status.in_(("pending", "claimed")))
                    .values(status="expired", system_prompt="", user_prompt="")
                )
                db.commit()
                if expired.rowcount:
                    raise model_router.EndpointError("bridge_timeout")
                continue
        event.wait(min(remaining, POLL_SECONDS))


model_router.ADAPTERS[BRIDGE_KIND] = laptop_bridge_adapter
model_router.BRIDGE_KINDS.add(BRIDGE_KIND)
