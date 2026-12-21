from __future__ import annotations

from uuid import uuid4

import pytest
from fastapi import HTTPException

from brain.access import WorkspaceAccess, ensure_default_workspace
from brain.config import get_settings
from brain.database import SessionLocal
from brain.plugins import tools


def _access(db, credential_id: str) -> WorkspaceAccess:
    return WorkspaceAccess(
        workspace=ensure_default_workspace(db),
        principal=f"key-{credential_id}",
        role="member",
        actor_kind="token",
        actor_id=f"actor-{credential_id}",
        credential_id=credential_id,
    )


def _record_call(db, access: WorkspaceAccess, *, risk: str, status: str) -> None:
    db.add(
        tools._call_row(
            access,
            plugin_id="google",
            tool_name="GOOGLE_GMAIL_SEARCH" if risk == "read" else "GOOGLE_GMAIL_CREATE_DRAFT",
            risk=risk,
            connection_id="con_test",
            args={"query": "planning"},
            status=status,
            duration_ms=0,
        )
    )
    db.commit()


def test_tool_read_limits_are_db_backed_and_separate_per_credential(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "tool_reads_per_minute", 1)
    first_id = uuid4().hex
    second_id = uuid4().hex
    with SessionLocal() as db:
        first = _access(db, first_id)
        _record_call(db, first, risk="read", status="ok")

    with SessionLocal() as db:
        first = _access(db, first_id)
        second = _access(db, second_id)
        with pytest.raises(HTTPException) as limited:
            tools.enforce_tool_rate_limit(db, first, "read")
        assert limited.value.status_code == 429
        assert limited.value.detail == "tool_rate_limited"
        assert 1 <= int(limited.value.headers["Retry-After"]) <= 60
        tools.enforce_tool_rate_limit(db, second, "read")


def test_tool_stage_limit_counts_staged_rows(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "tool_stages_per_hour", 1)
    credential_id = uuid4().hex
    with SessionLocal() as db:
        access = _access(db, credential_id)
        _record_call(db, access, risk="write", status="staged")

    with SessionLocal() as db:
        access = _access(db, credential_id)
        with pytest.raises(HTTPException) as limited:
            tools.enforce_tool_rate_limit(db, access, "stage")
        assert limited.value.status_code == 429
        assert limited.value.detail == "tool_rate_limited"
        assert 1 <= int(limited.value.headers["Retry-After"]) <= 3600
