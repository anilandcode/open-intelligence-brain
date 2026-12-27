"""Workspace provider usage reporting."""

from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, Header, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from .access import ReadScope, require_scope, resolve_request_access
from .database import get_db
from .model_metering import usage_by_provider
from .models import now_utc
from .plugins.models import ModelProvider

router = APIRouter(prefix="/api/v1/model-providers", tags=["Model providers"])


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


@router.get("/usage")
def provider_usage(
    since: datetime | None = None,
    until: datetime | None = None,
    provider_id: str | None = None,
    db: Session = Depends(get_db),
    x_brain_token: str = Header(""),
    x_brain_session: str = Header(""),
    x_brain_workspace: str | None = Header(None),
) -> dict:
    access = resolve_request_access(db, x_brain_token, x_brain_session, x_brain_workspace)
    require_scope(access, "admin")
    scope = ReadScope.of(access)
    if not access.can_administer or not scope.may_read("private"):
        raise HTTPException(403, "Provider usage includes all workspace sensitivities")

    end = _utc(until) if until is not None else now_utc()
    start = _utc(since) if since is not None else end - timedelta(days=30)
    if start > end:
        raise HTTPException(422, "since must not be after until")
    if (
        provider_id is not None
        and db.scalar(
            scope.apply(
                select(ModelProvider.id).where(ModelProvider.id == provider_id), ModelProvider
            )
        )
        is None
    ):
        raise HTTPException(404, "model_provider_not_found")

    return {
        "since": start.isoformat().replace("+00:00", "Z"),
        "until": end.isoformat().replace("+00:00", "Z"),
        **usage_by_provider(db, scope, start, end, provider_id),
    }
