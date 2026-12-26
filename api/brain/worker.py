"""Background worker for durable turn processing.

The harness layer owns turn state as rows. This worker picks up pending turns
and advances them automatically — searching knowledge, recording steps, and
completing or suspending as needed.

The worker is deliberately simple:
- One process, one database connection, poll every N seconds.
- Each turn gets a lease so two workers don't double-process.
- Each short, read-only plan commits together with its transcript.
- The worker never approves proposals — that gate stays human-only.

Run with: python -m brain.worker
"""

from __future__ import annotations

import logging
import signal
import time
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from .access import ReadScope
from .database import SessionLocal
from .harness import BrainEvent, Turn, WorkerHeartbeat, WorkItem
from .models import Knowledge, new_id
from .services import (
    audit,
    current_knowledge_filter,
    grounded_candidates,
    knowledge_is_stale,
    latest_source_version,
    search_knowledge,
)
from .turns import _append_step, turn_plan

logger = logging.getLogger("brain.worker")

# Polling interval in seconds. The worker sleeps this long between sweeps.
POLL_INTERVAL = 5

# Lease duration in seconds. A turn locked longer than this is considered
# abandoned and can be reclaimed by the next sweep.
LEASE_DURATION = 300  # 5 minutes


def _now_utc() -> datetime:
    return datetime.now(UTC)


def _claim_pending_turns(db: Session, worker_id: str) -> list[Turn]:
    """Atomically lease a bounded batch. A competing poll must recheck eligibility."""
    now = _now_utc()
    available = (
        Turn.status == "pending",
        Turn.leased_by.is_(None) | (Turn.lease_expires_at < now),
    )
    candidates = select(Turn.id).where(*available).order_by(Turn.created_at, Turn.id).limit(10)
    claimed = db.scalars(
        update(Turn)
        .where(Turn.id.in_(candidates), *available)
        .values(leased_by=worker_id, lease_expires_at=now + timedelta(seconds=LEASE_DURATION))
        .returning(Turn)
        .execution_options(synchronize_session=False, populate_existing=True)
    ).all()
    # All workers poll the same queue. Report liveness even during idle sweeps.
    insert = sqlite_insert if db.get_bind().dialect.name == "sqlite" else pg_insert
    db.execute(
        insert(WorkerHeartbeat)
        .values(queue="turns", checked_at=now)
        .on_conflict_do_update(index_elements=["queue"], set_={"checked_at": now})
    )
    db.commit()
    return list(claimed)


def _research(db: Session, item: WorkItem) -> str:
    """Reuse Ask's grounding threshold. Persist references, never private excerpts."""
    scope = ReadScope(item.workspace_id, "member")
    _, answers = grounded_candidates(db, scope, item.goal)
    for candidate in answers:
        # A reviewer can change the wording under the same ID and excerpt.
        # Resolve only the revision scored against this goal.
        version = candidate.version
        knowledge = db.scalar(
            scope.apply(
                select(Knowledge).where(
                    Knowledge.id == candidate.id,
                    Knowledge.version == version,
                    current_knowledge_filter(),
                ),
                Knowledge,
            )
        )
        if knowledge is None:
            continue
        # Pin the version before checking the excerpt so a concurrent edit
        # cannot give an older result the newer source's version ID.
        latest = latest_source_version(db, knowledge.source_id)
        if latest and not knowledge_is_stale(db, knowledge):
            item.knowledge_id = knowledge.id
            item.knowledge_version = version
            item.source_version_id = latest.id
            return "Found approved evidence for review."
    return "No current shared evidence answered the question."


def _finish_claim(db: Session, turn: Turn, worker_id: str, status: str, reason: str) -> bool:
    # Fence every result against a stop, suspension, manual step or lease takeover.
    # The transcript and evidence commit in this same transaction or roll back.
    with db.no_autoflush:
        result = db.execute(
            update(Turn)
            .where(
                Turn.id == turn.id,
                Turn.workspace_id == turn.workspace_id,
                Turn.status == "pending",
                Turn.leased_by == worker_id,
                Turn.lease_expires_at > _now_utc(),
            )
            .values(status=status, stop_reason=reason, leased_by=None, lease_expires_at=None)
            .execution_options(synchronize_session=False)
        )
    if not result.rowcount:
        db.rollback()
        return False
    audit(db, turn.workspace_id, f"turn.{status}", "turn", turn.id, reason)
    db.commit()
    db.refresh(turn)
    return True


def _process_turn(db: Session, turn: Turn, worker_id: str) -> None:
    """Run the short read-only plan and publish its transcript atomically."""
    db.refresh(turn)
    if turn.status != "pending" or turn.leased_by != worker_id:
        return
    item = db.scalar(
        select(WorkItem).where(
            WorkItem.workspace_id == turn.workspace_id, WorkItem.turn_id == turn.id
        )
    )
    plan = turn_plan(turn)
    reason = "plan_complete" if plan else "no_tools"
    for tool_name in plan:
        if turn.steps_used >= turn.step_budget:
            reason = "budget_exhausted"
            _append_step(db, turn, tool="", kind="stop", summary="Step budget exhausted.")
            break
        summary = _research(db, item) if item else _execute_tool(db, turn, tool_name)
        _append_step(db, turn, tool=tool_name, kind="tool", summary=summary)
        if turn.steps_used >= turn.step_budget:
            reason = "budget_exhausted"
            break
    _finish_claim(db, turn, worker_id, "completed", reason)


def _execute_tool(db: Session, turn: Turn, tool_name: str) -> str:
    """Execute a single tool and return a summary string.

    The worker only has access to read tools — write tools are blocked
    at the harness level.
    """
    # Event transcripts are shared with members. Restrict every read accordingly.
    scope = ReadScope(turn.workspace_id, "member") if turn.event_id else _fake_scope(turn)
    if tool_name == "search_knowledge":
        question = turn.instructions
        if not question and turn.event_id:
            question = db.scalar(
                select(BrainEvent.text).where(
                    BrainEvent.id == turn.event_id, BrainEvent.workspace_id == turn.workspace_id
                )
            )
        results = search_knowledge(db, scope, question or "general query")
        if results:
            # search_knowledge returns Knowledge ORM objects, NOT tuples —
            # index them by attribute. (top[0]/top[4] raised TypeError and
            # failed every turn that actually matched something.)
            top = results[0]
            return f"Found {len(results)} results. Top: {top.statement[:120]} (v{top.version})"
        return "No matching knowledge found."
    elif tool_name == "list_sources":
        from .models import Source

        sources = list(db.scalars(scope.apply(select(Source), Source).limit(5)).all())
        return f"Found {len(sources)} sources."
    elif tool_name == "get_proposal":
        from .models import Proposal

        # The proposal vocabulary is "proposed"/"approved"/"rejected" —
        # filtering on "pending" matched nothing and the worker always
        # reported 0 pending proposals.
        proposals = list(
            db.scalars(
                scope.apply(select(Proposal), Proposal)
                .where(
                    Proposal.status == "proposed",
                )
                .limit(5)
            ).all()
        )
        return f"Found {len(proposals)} pending proposals."
    else:
        return f"Unknown tool: {tool_name}"


class _fake_access:
    """Minimal access object for worker-processed turns."""

    def __init__(self, turn: Turn):
        self.workspace_id = turn.workspace_id
        self.principal = "worker"
        self.role = "admin"
        self.can_administer = True
        self.sensitivity_ceiling = "private"


def _fake_scope(turn: Turn) -> ReadScope:
    """The worker's read scope: a real ReadScope with admin role.

    Duck-typing a scope that filtered only by workspace_id let worker
    queries skip the sensitivity ceiling that every API read enforces.
    The worker runs as admin within the turn's own workspace — the same
    reach an admin token has — so build the real thing.
    """
    return ReadScope(turn.workspace_id, "admin")


class Worker:
    """Background worker that processes pending turns."""

    def __init__(self, worker_id: str | None = None):
        self.worker_id = worker_id or new_id("worker")
        self.running = True
        signal.signal(signal.SIGINT, self._handle_signal)
        signal.signal(signal.SIGTERM, self._handle_signal)

    def _handle_signal(self, signum: int, frame: Any) -> None:
        logger.info("Received signal %d, shutting down…", signum)
        self.running = False

    def run(self) -> None:
        """Main worker loop."""
        logger.info(
            "Worker %s starting (poll=%ds, lease=%ds)",
            self.worker_id,
            POLL_INTERVAL,
            LEASE_DURATION,
        )

        while self.running:
            try:
                self._sweep()
            except Exception as exc:
                logger.error("Sweep failed: %s", exc, exc_info=True)
            time.sleep(POLL_INTERVAL)

        logger.info("Worker %s stopped", self.worker_id)

    def _sweep(self) -> None:
        """One sweep: claim pending turns, process them, release leases."""
        db = SessionLocal()
        try:
            self._sweep_sync(db)
            turns = _claim_pending_turns(db, self.worker_id)
            if not turns:
                return

            logger.info("Claimed %d turn(s)", len(turns))
            for turn in turns:
                try:
                    logger.info(
                        "Processing turn %s (action=%s, budget=%d)",
                        turn.id,
                        turn.action,
                        turn.step_budget,
                    )
                    _process_turn(db, turn, self.worker_id)
                    logger.info("Turn %s finished: %s (%s)", turn.id, turn.status, turn.stop_reason)
                except Exception as exc:
                    db.rollback()
                    logger.error("Turn %s failed: %s", turn.id, exc, exc_info=True)
                    _append_step(
                        db,
                        turn,
                        tool="",
                        kind="error",
                        summary="The worker could not complete this run.",
                    )
                    _finish_claim(db, turn, self.worker_id, "failed", "worker_error")
        finally:
            db.close()

    def _sweep_sync(self, db: Session) -> None:
        """Run due plugin sync jobs. A failure here never stops turns."""
        from .plugins.sync import run_due

        try:
            landed = run_due(db, self.worker_id)
            if landed:
                logger.info("Synced %d item(s)", landed)
        except Exception as exc:
            db.rollback()
            logger.error("Sync sweep failed: %s", exc, exc_info=True)
        try:
            from .orchestrator import run_pending

            for run_id, outcome in run_pending(db, self.worker_id):
                logger.info("Agent run %s: %s", run_id, outcome)
        except Exception as exc:
            db.rollback()
            logger.error("Agent run sweep failed: %s", exc, exc_info=True)
        try:
            from .dreaming import run_due

            dreamed = run_due(db, self.worker_id)
            if dreamed:
                logger.info("Completed %d dreaming pass(es)", dreamed)
        except Exception:
            db.rollback()
            logger.error("Dreaming sweep failed")
        try:
            from .plugins.triggers import renew_due

            renewed = renew_due(db)
            if renewed:
                logger.info("Renewed %d provider watch channel(s)", renewed)
        except Exception as exc:
            db.rollback()
            logger.error("Provider watch renewal sweep failed: %s", exc, exc_info=True)
        try:
            from .plugins.triggers import prune_deliveries

            pruned = prune_deliveries()
            if pruned:
                logger.info("Pruned %d expired webhook delivery records", pruned)
        except Exception as exc:
            db.rollback()
            logger.error("Webhook delivery cleanup failed: %s", exc, exc_info=True)


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(name)s %(levelname)s %(message)s",
    )
    worker = Worker()
    worker.run()


if __name__ == "__main__":
    main()
