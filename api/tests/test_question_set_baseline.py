"""The baseline question set loads cleanly and the numbers do not regress.

When a change improves the numbers, regenerate the report from api/:

    python -m brain.question_set baseline \
        --markdown ../docs/eval/baseline.md --json ../docs/eval/baseline.json
"""

import json
from pathlib import Path

import pytest

from brain.access import ensure_default_workspace
from brain.database import SessionLocal, engine
from brain.question_set import KINDS, check_set, read_set, run_set

REPORT = Path(__file__).resolve().parents[2] / "docs" / "eval" / "baseline.json"


def test_baseline_set_is_well_formed():
    data = read_set("baseline")
    assert check_set(data) == []
    assert 100 <= len(data["questions"]) <= 200
    kinds = {item["kind"] for item in data["questions"]}
    assert kinds == set(KINDS)


def test_baseline_numbers_do_not_regress(client):
    with SessionLocal() as db:
        workspace = ensure_default_workspace(db)
        db.commit()
        report = run_set(db, workspace.id, "baseline")
    summary = report["summary"]
    assert summary["questions"] == len(read_set("baseline")["questions"])
    if engine.dialect.name != "sqlite":
        pytest.skip("The recorded baseline measures SQLite keyword retrieval")
    recorded = json.loads(REPORT.read_text(encoding="utf-8"))["summary"]
    assert summary["passed"] >= recorded["passed"]
    assert summary["recall_at_8"] >= recorded["recall_at_8"]
    assert summary["mrr"] >= recorded["mrr"]
    assert summary["false_answers"] <= recorded["false_answers"]
