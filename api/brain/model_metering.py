"""Workspace accounting for model adapter attempts, without request or reply content."""

from __future__ import annotations

import logging
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    case,
    event,
    func,
    select,
)
from sqlalchemy.orm import Mapped, Session, mapped_column

from .access import ReadScope, set_workspace_context
from .database import Base, SessionLocal
from .models import new_id, now_utc

if TYPE_CHECKING:
    from .model_router import Completion, Endpoint

log = logging.getLogger(__name__)

# Standard on-demand USD per million input/output tokens (no cache or batch discounts).
_PRICES = {
    "gpt-4o": (2.50, 10.00),
    "gpt-4o-mini": (0.15, 0.60),
    "gpt-4.1": (2.00, 8.00),
    "gpt-4.1-mini": (0.40, 1.60),
    "gpt-4.1-nano": (0.10, 0.40),
    "claude-3-5-haiku-20241022": (0.80, 4.00),
    "claude-sonnet-4-20250514": (3.00, 15.00),
    "claude-opus-4-20250514": (15.00, 75.00),
}
_PENDING = "brain.model_usage_events"


class ModelUsageEvent(Base):
    __tablename__ = "model_usage_events"
    __table_args__ = (
        Index("ix_model_usage_events_workspace_created", "workspace_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), index=True)
    provider_id: Mapped[str | None] = mapped_column(String(32), index=True)
    provider_name: Mapped[str] = mapped_column(String(80))
    provider_kind: Mapped[str] = mapped_column(String(32))
    model: Mapped[str] = mapped_column(String(200))
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    estimated_cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    fallback: Mapped[bool] = mapped_column(Boolean, default=False)
    ok: Mapped[bool] = mapped_column(Boolean, default=True)
    error_code: Mapped[str | None] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=now_utc, index=True
    )


def _tokens(value: int | None) -> int:
    return value if type(value) is int and 0 <= value <= 2**31 - 1 else 0


def _write(workspace_id: str, rows: list[ModelUsageEvent]) -> None:
    try:
        with SessionLocal() as db:
            set_workspace_context(db, workspace_id)
            db.add_all(rows)
            db.commit()
    except Exception as exc:
        log.warning("could not record model usage: %s", type(exc).__name__)


@event.listens_for(Session, "after_transaction_end")
def _write_pending(db: Session, transaction) -> None:
    if transaction.parent is None:
        for workspace_id, rows in db.info.pop(_PENDING, {}).items():
            _write(workspace_id, rows)


def record_attempt(
    endpoint: Endpoint, *, fallback: bool, result: Completion | None, error_code: str | None
) -> None:
    if endpoint.workspace_id is None:
        return

    from .model_router import is_zero_cost

    try:
        input_tokens = _tokens(result.input_tokens) if result is not None else 0
        output_tokens = _tokens(result.output_tokens) if result is not None else 0
        input_rate, output_rate = (
            (0.0, 0.0) if is_zero_cost(endpoint) else _PRICES.get(endpoint.model, (0.0, 0.0))
        )
        row = ModelUsageEvent(
            id=new_id("mu"),
            workspace_id=endpoint.workspace_id,
            provider_id=endpoint.id,
            provider_name=endpoint.name,
            provider_kind=endpoint.kind,
            model=endpoint.model,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            estimated_cost_usd=(input_tokens * input_rate + output_tokens * output_rate)
            / 1_000_000,
            fallback=fallback,
            ok=error_code is None,
            error_code=error_code[:80] if error_code is not None else None,
            created_at=now_utc(),
        )
        db = endpoint.registry_session() if endpoint.registry_session is not None else None
        # SQLite permits only one writer. Flush the batch after the caller releases its
        # transaction (even on rollback), rather than trying to write through that lock.
        if db is not None and db.in_transaction() and db.get_bind().dialect.name == "sqlite":
            db.info.setdefault(_PENDING, {}).setdefault(endpoint.workspace_id, []).append(row)
        else:
            _write(endpoint.workspace_id, [row])
    except Exception as exc:
        log.warning("could not prepare model usage: %s", type(exc).__name__)


def usage_by_provider(
    db: Session, scope: ReadScope, since: datetime, until: datetime, provider_id: str | None
) -> dict:
    from .model_router import is_zero_cost_kind

    row = ModelUsageEvent
    query = scope.apply(
        select(
            row.provider_id,
            row.provider_name,
            row.provider_kind,
            func.count().label("requests"),
            func.sum(case((row.ok, 1), else_=0)).label("successes"),
            func.sum(case((row.fallback, 1), else_=0)).label("fallbacks"),
            func.sum(row.input_tokens).label("input_tokens"),
            func.sum(row.output_tokens).label("output_tokens"),
            func.sum(row.estimated_cost_usd).label("estimated_cost_usd"),
        ).where(row.created_at >= since, row.created_at <= until),
        row,
    )
    if provider_id is not None:
        query = query.where(row.provider_id == provider_id)
    groups = db.execute(
        query.group_by(row.provider_id, row.provider_name, row.provider_kind).order_by(
            func.max(row.created_at).desc(), row.provider_name, row.provider_kind, row.provider_id
        )
    )
    totals = dict(
        requests=0,
        successes=0,
        failures=0,
        fallbacks=0,
        input_tokens=0,
        output_tokens=0,
        estimated_cost_usd=0.0,
    )
    providers = {}
    for group in groups:
        provider = providers.setdefault(
            group.provider_id,
            {
                "provider_id": group.provider_id,
                "provider_name": group.provider_name,
                "provider_kind": group.provider_kind,
                "zero_cost": is_zero_cost_kind(group.provider_kind),
                **dict.fromkeys(totals, 0),
            },
        )
        counts = group._mapping
        for metric in totals:
            value = group.requests - group.successes if metric == "failures" else counts[metric]
            provider[metric] += value
            totals[metric] += value
    return {"totals": totals, "providers": list(providers.values())}
