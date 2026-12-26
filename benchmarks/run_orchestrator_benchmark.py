"""Held-out comparison: the agent pipeline against a single-agent baseline.

The baseline is the product's existing one-shot grounded answer
(`answer_question`): one retrieval over the whole request. The pipeline is a
dispatched Researcher -> Summarizer -> Verifier run executed by the worker
sweep. Both read the same approved knowledge through the same `ReadScope`,
offline, with no hosted model.

A task passes when every required fact is cited, no forbidden (expired or
stale) fact is cited, and a task with no evidence abstains.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from datetime import timedelta
from pathlib import Path
from typing import Any

if "BRAIN_DATABASE_URL" not in os.environ:
    _bench_dir = tempfile.mkdtemp(prefix="open_brain_orch_")
    os.environ["BRAIN_DATABASE_URL"] = f"sqlite:///{_bench_dir}/bench.db"
os.environ.setdefault("BRAIN_SEED_DEMO", "false")

from brain.access import ReadScope, WorkspaceAccess, ensure_default_workspace
from brain.database import SessionLocal
from brain.jobs import JobCreate, create_job
from brain.models import Knowledge, Proposal, Source, now_utc
from brain.orchestrator import RunCreate, dispatch_run, inspect_run, run_pending
from brain.schemas import SourceCreate
from brain.services import (
    add_source_version,
    answer_question,
    approve_proposal,
    create_source_with_proposals,
)
from sqlalchemy import select, update

TASKS = (
    Path(__file__).resolve().parents[1]
    / "api/brain/eval_sets/orchestrator_heldout.json"
)


def _seed(db, workspace_id: str, spec: dict[str, Any]) -> dict[str, str]:
    ids = {}
    for key, statement in spec["facts"].items():
        source = create_source_with_proposals(
            db,
            SourceCreate(
                title=key, kind="decision", sensitivity="internal", content=statement
            ),
            workspace_id,
            allow_auto_approval=False,
        )
        proposal = db.scalar(select(Proposal).where(Proposal.source_id == source.id))
        ids[key] = approve_proposal(db, proposal, None, None).id
    db.commit()
    for key in spec.get("expire", []):
        db.execute(
            update(Knowledge)
            .where(Knowledge.id == ids[key])
            .values(expires_at=now_utc() - timedelta(days=1))
        )
    for key, content in spec.get("revise", {}).items():
        source = db.get(
            Source,
            db.scalar(select(Knowledge.source_id).where(Knowledge.id == ids[key])),
        )
        add_source_version(db, source, content, "Revised after approval")
    db.commit()
    return ids


def _passed(task: dict, ids: dict[str, str], cited: set[str], abstained: bool) -> bool:
    if task.get("abstain"):
        return abstained and not cited
    required = {ids[key] for key in task["required"]}
    forbidden = {ids[key] for key in task.get("forbidden", [])}
    return required <= cited and not (forbidden & cited)


def run_benchmark() -> dict[str, Any]:
    spec = json.loads(TASKS.read_text())
    with SessionLocal() as db:
        workspace = ensure_default_workspace(db)
        db.commit()
        ids = _seed(db, workspace.id, spec)
        access = WorkspaceAccess(
            workspace=workspace, principal="benchmark", role="admin"
        )
        scope = ReadScope(workspace.id, "admin", "internal")
        rows = []
        for task in spec["tasks"]:
            answer = answer_question(db, scope, task["question"], write=False)
            baseline_cited = (
                {c.knowledge_id for c in answer.citations} if answer.grounded else set()
            )
            baseline = _passed(task, ids, baseline_cited, not answer.grounded)

            job = create_job(
                db, access, JobCreate(title="Held-out task", goal=task["question"])
            )
            run = dispatch_run(db, access, RunCreate(job_id=job.id))
            run_pending(db, "benchmark-worker")
            output = inspect_run(db, access, run.id).output
            cited = {
                i
                for claim in output["claims"]
                if claim["status"] == "verified"
                for i in claim["knowledge_ids"]
            }
            pipeline = _passed(task, ids, cited, output["verdict"] == "abstained")
            rows.append(
                {
                    "question": task["question"],
                    "baseline": baseline,
                    "pipeline": pipeline,
                }
            )
    total = len(rows)
    return {
        "tasks": total,
        "baseline_passed": sum(row["baseline"] for row in rows),
        "pipeline_passed": sum(row["pipeline"] for row in rows),
        "rows": rows,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", help="Write the full result to this path")
    args = parser.parse_args()
    from brain.database import Base, engine

    Base.metadata.create_all(engine)
    result = run_benchmark()
    print("ORCHESTRATOR HELD-OUT BENCHMARK")
    for row in result["rows"]:
        marks = " ".join(
            f"{name}={'pass' if row[name] else 'FAIL'}"
            for name in ("baseline", "pipeline")
        )
        print(f"  {marks}  {row['question'][:70]}")
    total = result["tasks"]
    print(f"Single-agent baseline: {result['baseline_passed']}/{total}")
    print(f"Agent pipeline:        {result['pipeline_passed']}/{total}")
    if args.json:
        Path(args.json).parent.mkdir(parents=True, exist_ok=True)
        Path(args.json).write_text(json.dumps(result, indent=2))
    return 0 if result["pipeline_passed"] > result["baseline_passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
