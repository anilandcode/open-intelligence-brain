"""Benchmark warm job resume on disposable SQLite or PostgreSQL.

Run from the repo root with .venv/bin/python benchmarks/run_job_resume_benchmark.py.
For PostgreSQL, pass an admin connection to a local test server with CREATE DATABASE
privileges. The benchmark creates and drops a separate database; it never seeds the
database named in the supplied URL.
"""

import argparse
import cProfile
import json
import math
import os
import pstats
import sys
import tempfile
import time
import uuid
from contextlib import contextmanager
from importlib import import_module
from pathlib import Path
from statistics import mean, median

from sqlalchemy import create_engine, event, select, text
from sqlalchemy.engine import make_url


@contextmanager
def disposable_database(database_url):
    if not database_url:
        with tempfile.TemporaryDirectory(prefix="brain_job_resume_") as directory:
            yield f"sqlite:///{Path(directory) / 'benchmark.db'}"
        return

    url = make_url(database_url)
    if url.get_backend_name() != "postgresql":
        raise ValueError("--database-url must be a PostgreSQL URL")
    if url.drivername == "postgresql":
        url = url.set(drivername="postgresql+psycopg")
    name = f"brain_job_resume_{uuid.uuid4().hex}"
    admin = create_engine(url, isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as conn:
            conn.execute(text(f'CREATE DATABASE "{name}"'))
        try:
            yield url.set(database=name).render_as_string(hide_password=False)
        finally:
            with admin.connect() as conn:
                conn.execute(text(f'DROP DATABASE "{name}"'))
    finally:
        admin.dispose()


def seed(db, access):
    from brain.jobs import (
        ArtifactCreate,
        CheckpointCreate,
        JobCreate,
        checkpoint_job,
        create_job,
    )
    from brain.models import KnowledgeRevision, Proposal, new_id
    from brain.profile import rebuild_owner_profile
    from brain.retrieval import ensure_fts
    from brain.schemas import SourceCreate
    from brain.services import approve_proposal, create_source_with_proposals

    if not ensure_fts(db):
        raise RuntimeError("Benchmark requires a working full-text index")
    requirements = (
        "Signed deployment manifests are required before production promotion.",
        "Firewalls reject inbound connections from unregistered networks.",
        "Release coordinators notify customer support before announcing maintenance.",
        "The payment reconciler compares settlement totals against bank exports.",
        "Database snapshots remain encrypted in a separate recovery region.",
        "On-call engineers verify rollback alarms during the staging rehearsal.",
        "The legal team audits the licensing inventory for bundled dependencies.",
        "Browsers with expired certificates cannot access the operator console.",
        "Accessibility checks cover keyboard navigation and contrast ratios.",
        "Regional gateways replicate routing tables after the health check.",
        "The warehouse uploads inventory before the nightly scheduling window.",
        "Manufacturing supervisors inspect tooling after each temperature excursion.",
        "Procurement verifies vendor insurance during contract renewal.",
        "Accountants retain expense receipts under the records retention policy.",
        "Reception logs visitors before handing out temporary badges.",
        "Team leads review mentorship assignments at the quarterly planning meeting.",
        "Quality inspectors test packaging seals before materials enter storage.",
        "Research technicians calibrate microscopes against the reference slide.",
        "The help desk prioritizes locked accounts over cosmetic interface issues.",
        "Building services inspects emergency exits in every occupied corridor.",
        "The archive maintains printed copies of the approved training handbook.",
        "Shipping labels identify destinations using the standardized postal codes.",
        "Field crews inventory replacement cables before traveling to remote sites.",
        "The library orders replacement keyboards through the equipment portal.",
    )
    for index, requirement in enumerate(requirements):
        topic = "Zirconia" if index < 10 else "Tungsten"
        statement = f"For {topic}, {requirement[0].lower()}{requirement[1:]}"
        source = create_source_with_proposals(
            db,
            SourceCreate(
                title=f"Release channel {index} runbook",
                content=statement,
                kind="decision",
                sensitivity="internal",
            ),
            access.workspace_id,
            actor=access,
            allow_auto_approval=False,
            index_externally=False,
        )
        proposal = db.scalars(
            select(Proposal).where(Proposal.source_id == source.id)
        ).one()
        item = approve_proposal(db, proposal, statement, None, access, as_new=True)
        initial = db.scalars(
            select(KnowledgeRevision).where(KnowledgeRevision.knowledge_id == item.id)
        ).one()
        for version in range(2, 7):
            db.add(
                KnowledgeRevision(
                    id=new_id("rev"),
                    knowledge_id=item.id,
                    revision=version,
                    statement=item.statement,
                    rationale=f"Deployment procedure confirmed in review {version}.",
                    source_id=source.id,
                    source_version_id=initial.source_version_id,
                    source_span_id=initial.source_span_id,
                    source_excerpt=initial.source_excerpt,
                )
            )
        item.version = 6
        db.commit()
    rebuild_owner_profile(db, access.workspace_id)

    jobs = {}
    for scenario, goal in (
        ("multi_source_hit", "zirconia"),
        ("no_match_abstention", "molybdenumlattice"),
    ):
        job = create_job(
            db, access, JobCreate(title=f"{goal.title()} rollout", goal=goal)
        )
        for version in (1, 2):
            checkpoint_job(
                db,
                access,
                job.id,
                CheckpointCreate(
                    expected_version=version,
                    summary="Deployment readiness review.",
                    next_steps=["Verify manifest signatures."],
                    unreviewed_drafts=["Confirm rollback checkpoints."],
                    artifacts=[
                        ArtifactCreate(
                            kind="note",
                            title=f"Runbook review {version}",
                            content="Synthetic note.",
                        ),
                    ],
                ),
            )
        jobs[scenario] = job.id
    return jobs


def validate(scenario, pack):
    if (
        pack.latest_checkpoint is None
        or len(pack.artifacts) != 2
        or not pack.owner_profile
    ):
        raise RuntimeError(f"{scenario}: missing checkpoint, artifacts, or profile")
    if scenario == "multi_source_hit":
        hits = pack.canonical_knowledge
        if len({hit["source_id"] for hit in hits}) != 10 or not all(
            hit["revision_count"] == 6 and hit["source_span_id"] for hit in hits
        ):
            raise RuntimeError(
                "Expected ten independently sourced and cited six-revision hits"
            )
    elif (
        pack.canonical_knowledge
        or "Nothing approved matches this task. Do not invent positions."
        not in pack.brief
    ):
        raise RuntimeError("Expected explicit abstention")


def run_benchmark(database_url, iterations, warmup, profile=False):
    os.environ["BRAIN_DATABASE_URL"] = database_url
    from brain.access import (
        WorkspaceAccess,
        ensure_default_workspace,
        set_workspace_context,
    )
    from brain.database import Base, SessionLocal, engine
    from brain.embeddings import set_embedder
    from brain.jobs import ResumeOptions, resume_job
    from brain.llm import set_chat_model

    set_embedder(None)
    set_chat_model(None)
    statement_count = 0

    def count_statement(conn, cursor, statement, parameters, context, executemany):
        nonlocal statement_count
        statement_count += 1

    try:
        import_module("brain.main")
        Base.metadata.create_all(engine)
        with SessionLocal() as db:
            workspace = ensure_default_workspace(db)
            db.commit()
            access = WorkspaceAccess(
                workspace=workspace, principal="resume-benchmark", role="owner"
            )
            jobs = seed(db, access)
        event.listen(engine, "before_cursor_execute", count_statement)
        options = ResumeOptions(limit=10)

        def resume(job_id):
            with SessionLocal() as db:
                set_workspace_context(db, access.workspace_id)
                return resume_job(db, access, job_id, options)

        results = {}
        for scenario, job_id in jobs.items():
            validate(scenario, resume(job_id))
            for _ in range(warmup):
                resume(job_id)
            samples, counts = [], []
            for _ in range(iterations):
                statement_count = 0
                started = time.perf_counter_ns()
                pack = resume(job_id)
                samples.append((time.perf_counter_ns() - started) / 1e6)
                counts.append(statement_count)
                validate(scenario, pack)
            results[scenario] = {
                "p50_ms": round(median(samples), 3),
                "p95_ms": round(sorted(samples)[math.ceil(0.95 * iterations) - 1], 3),
                "mean_ms": round(mean(samples), 3),
                "sql_per_call": {
                    "min": min(counts),
                    "max": max(counts),
                    "mean": mean(counts),
                },
            }
            if profile:
                profiler = cProfile.Profile()
                profiler.enable()
                for _ in range(iterations):
                    resume(job_id)
                profiler.disable()
                print(scenario, file=sys.stderr)
                pstats.Stats(profiler, stream=sys.stderr).sort_stats(
                    "cumulative"
                ).print_stats(
                    r"(jobs|mcp_server|services|profile|usage|timeline|retrieval)\.py:",
                    30,
                )
        return {
            "backend": engine.dialect.name,
            "iterations": iterations,
            "warmup": warmup,
            **results,
        }
    finally:
        engine.dispose()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database-url")
    parser.add_argument("--iterations", type=int, default=50)
    parser.add_argument("--warmup", type=int, default=5)
    parser.add_argument("--json", action="store_true", help="Write JSON to stdout.")
    parser.add_argument(
        "--profile",
        action="store_true",
        help="Write separate cProfile results to stderr.",
    )
    args = parser.parse_args()
    if args.iterations < 1 or args.warmup < 0:
        parser.error("--iterations must be positive and --warmup nonnegative")
    with disposable_database(args.database_url) as url:
        results = run_benchmark(url, args.iterations, args.warmup, args.profile)
    if args.json:
        print(json.dumps(results, indent=2))
    else:
        print(
            f"{results['backend']}: {args.iterations} iterations, {args.warmup} warmups"
        )
        for scenario in ("multi_source_hit", "no_match_abstention"):
            row = results[scenario]
            sql = row["sql_per_call"]
            print(
                f"{scenario}: p50={row['p50_ms']:.3f} ms p95={row['p95_ms']:.3f} ms "
                f"mean={row['mean_ms']:.3f} ms; "
                f"SQL/call min={sql['min']} max={sql['max']} mean={sql['mean']:.2f}"
            )


if __name__ == "__main__":
    main()
