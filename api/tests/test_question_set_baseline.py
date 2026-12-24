"""The baseline question set loads cleanly and the numbers do not regress.

When a change improves the numbers, regenerate the report from api/:

    python -m brain.question_set baseline \
        --markdown ../docs/eval/baseline.md --json ../docs/eval/baseline.json
"""

import json
import socket
from pathlib import Path

import pytest
from sqlalchemy import select

from brain.access import ensure_default_workspace
from brain.config import get_settings
from brain.database import SessionLocal, engine
from brain.models import AuditEvent
from brain.question_set import KINDS, check_set, read_set, run_set

REPORT = Path(__file__).resolve().parents[2] / "docs" / "eval" / "baseline.json"


def test_baseline_set_is_well_formed():
    data = read_set("baseline")
    assert check_set(data) == []
    assert 100 <= len(data["questions"]) <= 200
    kinds = {item["kind"] for item in data["questions"]}
    assert kinds == set(KINDS)


def _run(client, headers):
    with SessionLocal() as db:
        workspace_id = ensure_default_workspace(db).id
        db.commit()
    return run_set(client, headers, workspace_id, "baseline")


def test_baseline_numbers_do_not_regress(client, headers):
    report = _run(client, headers)
    summary = report["summary"]
    assert summary["questions"] == len(read_set("baseline")["questions"])
    if engine.dialect.name != "sqlite":
        pytest.skip("The recorded baseline measures SQLite keyword retrieval")
    recorded = json.loads(REPORT.read_text(encoding="utf-8"))["summary"]
    assert summary["passed"] >= recorded["passed"]
    assert summary["recall_at_8"] >= recorded["recall_at_8"]
    assert summary["mrr"] >= recorded["mrr"]
    assert summary["false_answers"] <= recorded["false_answers"]


def test_baseline_never_calls_a_configured_hosted_service(client, headers, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "supermemory_api_key", "sm-test-key")
    monkeypatch.setattr(settings, "llm_api_key", "llm-test-key")
    monkeypatch.setattr(settings, "llm_extraction_enabled", True)
    attempts: list[object] = []

    def refuse(*args, **kwargs):
        attempts.append(args)
        raise OSError("the baseline must stay offline")

    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket.socket, "connect", refuse)
    report = _run(client, headers)
    assert attempts == []
    assert report["summary"]["questions"] == len(read_set("baseline")["questions"])
    assert settings.strict_local is False


def test_baseline_facts_are_approved_through_the_approval_endpoint(client, headers):
    _run(client, headers)
    with SessionLocal() as db:
        approvals = db.scalars(
            select(AuditEvent).where(AuditEvent.action == "knowledge.approved")
        ).all()
    assert len(approvals) == sum(len(doc["facts"]) for doc in read_set("baseline")["documents"])
    assert all(event.actor_kind != "system" for event in approvals)


def test_held_out_set_answers_what_it_knows_and_declines_the_rest(client, headers):
    """Questions the answer rules were not tuned on, near misses included."""
    assert check_set(read_set("studio")) == []
    with SessionLocal() as db:
        workspace_id = ensure_default_workspace(db).id
        db.commit()
    summary = run_set(client, headers, workspace_id, "studio")["summary"]
    if engine.dialect.name == "sqlite":
        assert summary["passed"] == summary["questions"]
    assert summary["false_answers"] == 0
