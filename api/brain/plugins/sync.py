"""Run sync jobs: pull one service through one connection into the review queue.

A worker claims due jobs with a compare-and-swap on their status, so two
workers never run the same job. New provider items become sources with
proposals; a changed item gets a new source version on the source it created
before. Nothing is auto-approved, and a job whose plugin, service or connection
was switched off pauses without calling the provider.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import and_, or_, select, update
from sqlalchemy.orm import Session

from ..connectors import ConnectorError
from ..models import Source, new_id
from ..schemas import SourceCreate
from ..services import add_source_version, audit, create_source_with_proposals
from . import google
from .models import PluginConnection, SyncedItem, SyncJob
from .registry import get_manifest, service_enabled
from .runtime import oauth_refresher
from .vault import CredentialUnavailable, VaultUnavailable, access_token

LEASE = timedelta(minutes=15)
ERROR_BACKOFF = timedelta(minutes=30)
MAX_CHARS = 100_000
CLAIM_BATCH = 5

PULLERS = {"google": google.pull}


def _aware(value: datetime | None) -> datetime | None:
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value


def _due(now: datetime):
    return or_(
        and_(SyncJob.status.in_(("idle", "error")), SyncJob.next_run_at <= now),
        and_(SyncJob.status == "running", SyncJob.claimed_at < now - LEASE),
    )


def claim_due(db: Session, worker_id: str, now: datetime | None = None) -> list[str]:
    now = now or datetime.now(UTC)
    candidates = db.scalars(
        select(SyncJob.id).where(_due(now)).order_by(SyncJob.next_run_at).limit(CLAIM_BATCH)
    ).all()
    claimed = []
    for job_id in candidates:
        swapped = db.execute(
            update(SyncJob)
            .where(SyncJob.id == job_id, _due(now))
            .values(status="running", claimed_by=worker_id, claimed_at=now)
        )
        if swapped.rowcount == 1:
            claimed.append(job_id)
    db.commit()
    return claimed


def _finish(db: Session, job: SyncJob, status: str, now: datetime, error: str = "") -> None:
    job.status = status
    job.last_error = error[:500]
    job.last_run_at = now
    if status == "idle":
        job.next_run_at = now + timedelta(minutes=job.interval_minutes or 60)
    elif status == "error":
        job.next_run_at = now + ERROR_BACKOFF
    else:
        job.next_run_at = None
    job.claimed_by = ""
    job.claimed_at = None
    db.commit()


def _land(db: Session, job: SyncJob, doc: google.SyncedDoc, now: datetime) -> bool:
    content = (doc.content or "").strip()[:MAX_CHARS]
    if len(content) < 20:
        return False
    item = db.scalar(
        select(SyncedItem).where(
            SyncedItem.sync_job_id == job.id, SyncedItem.external_id == doc.external_id
        )
    )
    if item is not None and item.modified == doc.modified:
        return False
    if item is not None:
        source = db.get(Source, item.source_id)
        item.modified = doc.modified
        item.synced_at = now
        if source is None or source.workspace_id != job.workspace_id:
            # A reviewer deleted it; do not bring it back.
            db.commit()
            return False
        try:
            add_source_version(
                db,
                source,
                content,
                f"Synced from {job.plugin_id} {job.service}",
                allow_auto_approval=False,
            )
        except ValueError:
            db.commit()
            return False
        db.commit()
        return True
    title = (doc.title or "").strip()[:240]
    if len(title) < 3:
        title = f"{job.plugin_id.title()} {job.service} item"
    source = create_source_with_proposals(
        db,
        SourceCreate(title=title, kind="research", sensitivity=job.sensitivity, content=content),
        job.workspace_id,
        allow_auto_approval=False,
    )
    db.add(
        SyncedItem(
            id=new_id("syi"),
            sync_job_id=job.id,
            external_id=doc.external_id,
            source_id=source.id,
            modified=doc.modified,
            synced_at=now,
        )
    )
    db.commit()
    return True


def run_job(db: Session, job_id: str, worker_id: str, now: datetime | None = None) -> int:
    """Run one claimed job. Returns how many items became sources or versions."""
    now = now or datetime.now(UTC)
    job = db.get(SyncJob, job_id)
    if job is None or job.status != "running" or job.claimed_by != worker_id:
        return 0
    connection = db.get(PluginConnection, job.connection_id)
    if (
        connection is None
        or connection.status != "active"
        or connection.workspace_id != job.workspace_id
        or connection.user_id != job.user_id
    ):
        _finish(db, job, "paused", now, "connection_unavailable")
        return 0
    manifest = get_manifest(job.plugin_id)
    puller = PULLERS.get(job.plugin_id)
    if (
        manifest is None
        or puller is None
        or manifest.sync_tool(job.service) is None
        or not service_enabled(db, job.workspace_id, job.plugin_id, job.service)
    ):
        _finish(db, job, "paused", now, "plugin_not_enabled")
        return 0
    try:
        token = access_token(db, connection, refresher=oauth_refresher(manifest))
        result = puller(job.service, token, job.cursor, now)
    except (CredentialUnavailable, VaultUnavailable) as exc:
        db.rollback()
        _finish(db, db.get(SyncJob, job_id), "error", now, f"credential_unavailable: {exc}")
        return 0
    except ConnectorError as exc:
        _finish(db, db.get(SyncJob, job_id), "error", now, str(exc))
        return 0
    job = db.get(SyncJob, job_id)
    landed = 0
    for doc in result.docs:
        if landed >= google.MAX_ITEMS:
            break
        if _land(db, job, doc, now):
            landed += 1
    job = db.get(SyncJob, job_id)
    job.cursor = result.cursor
    job.items_synced = (job.items_synced or 0) + landed
    audit(
        db,
        job.workspace_id,
        "sync.ran",
        "sync_job",
        job.id,
        f"{job.plugin_id} {job.service}: {landed} new or changed",
    )
    _finish(db, job, "idle", now)
    return landed


def run_due(db: Session, worker_id: str, now: datetime | None = None) -> int:
    """Claim and run every due job once. Used by the worker's sweep."""
    total = 0
    for job_id in claim_due(db, worker_id, now):
        try:
            total += run_job(db, job_id, worker_id, now)
        except Exception:
            db.rollback()
            job = db.get(SyncJob, job_id)
            if job is not None:
                _finish(db, job, "error", now or datetime.now(UTC), "sync_failed")
            raise
    return total
