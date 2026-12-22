"""Google push channels that only queue the existing governed sync path."""

from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..models import new_id
from . import egress, vault
from .models import PluginConnection, SyncJob, WatchChannel, WebhookDelivery
from .registry import get_manifest, service_enabled
from .runtime import oauth_refresher

logger = logging.getLogger(__name__)
WATCH_TTL_SECONDS = 7 * 24 * 60 * 60
RENEWAL_WINDOW = timedelta(hours=24)
NOTIFICATION_DEBOUNCE = timedelta(seconds=30)


class TriggerError(RuntimeError):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _aware(value: datetime | None) -> datetime | None:
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value


def _public_notify_url() -> str:
    base = get_settings().public_base_url.rstrip("/")
    parsed = urlsplit(base)
    if parsed.scheme != "https" or not parsed.netloc:
        raise TriggerError("push_needs_https")
    return f"{base}/api/v1/triggers/google/notify"


def _context(db: Session, job: SyncJob):
    if job.plugin_id != "google":
        raise TriggerError("push_not_supported")
    manifest = get_manifest(job.plugin_id)
    service = manifest.service(job.service) if manifest is not None else None
    if manifest is None or service is None or job.service not in ("calendar", "drive", "gmail"):
        raise TriggerError("push_not_supported")
    if not service_enabled(db, job.workspace_id, job.plugin_id, job.service):
        raise TriggerError("plugin_not_enabled")
    connection = db.get(PluginConnection, job.connection_id)
    if (
        connection is None
        or connection.status != "active"
        or connection.workspace_id != job.workspace_id
        or connection.user_id != job.user_id
    ):
        raise TriggerError("connection_unavailable")
    try:
        token = vault.access_token(
            db, connection, refresher=oauth_refresher(db, connection.workspace_id, manifest)
        )
    except (vault.CredentialUnavailable, vault.VaultUnavailable) as exc:
        raise TriggerError(str(exc)) from None
    return manifest, connection, token


def _send(
    manifest,
    token: str,
    method: str,
    url: str,
    *,
    params: dict[str, str] | None = None,
    payload: dict | None = None,
    allow_empty: bool = False,
):
    try:
        response = egress.send(
            method,
            url,
            token=token,
            allowed_hosts=manifest.hosts,
            params=params,
            json=payload,
        )
    except (egress.EgressFailed, egress.EgressRefused, egress.EgressUnknown) as exc:
        raise TriggerError(exc.code) from None
    if response.status_code >= 300:
        raise TriggerError(f"provider_error:{response.status_code}")
    if allow_empty and response.json_or_none is None:
        return {}
    if not isinstance(response.json_or_none, dict):
        raise TriggerError("provider_response_invalid")
    return response.json_or_none


def _provider_expiration(payload: dict, now: datetime) -> datetime:
    try:
        expires_at = datetime.fromtimestamp(int(payload["expiration"]) / 1000, UTC)
    except (KeyError, TypeError, ValueError, OverflowError):
        expires_at = now + timedelta(seconds=WATCH_TTL_SECONDS)
    if expires_at <= now:
        raise TriggerError("provider_expiration_invalid")
    return expires_at


def _create_watch(db: Session, job: SyncJob, now: datetime) -> WatchChannel:
    manifest, connection, token = _context(db, job)
    channel_id = uuid.uuid4().hex
    raw_token = ""
    token_hash = ""
    resource_id = ""
    page_token = ""
    watch_email = ""

    if job.service in ("calendar", "drive"):
        address = _public_notify_url()
        raw_token = secrets.token_urlsafe(32)
        token_hash = hashlib.sha256(raw_token.encode()).hexdigest()
        if job.service == "calendar":
            response = _send(
                manifest,
                token,
                "POST",
                "https://www.googleapis.com/calendar/v3/calendars/primary/events/watch",
                payload={
                    "id": channel_id,
                    "type": "web_hook",
                    "address": address,
                    "token": raw_token,
                    "params": {"ttl": str(WATCH_TTL_SECONDS)},
                },
            )
        else:
            start = _send(
                manifest,
                token,
                "GET",
                "https://www.googleapis.com/drive/v3/changes/startPageToken",
            )
            page_token = str(start.get("startPageToken") or "")
            if not page_token:
                raise TriggerError("provider_response_invalid")
            expiration = int((now + timedelta(seconds=WATCH_TTL_SECONDS)).timestamp() * 1000)
            response = _send(
                manifest,
                token,
                "POST",
                "https://www.googleapis.com/drive/v3/changes/watch",
                params={"pageToken": page_token},
                payload={
                    "id": channel_id,
                    "type": "web_hook",
                    "address": address,
                    "token": raw_token,
                    "expiration": str(expiration),
                },
            )
        resource_id = str(response.get("resourceId") or "")
        if not resource_id:
            raise TriggerError("provider_response_invalid")
        expires_at = _provider_expiration(response, now)
    else:
        settings = get_settings()
        if not (
            settings.google_pubsub_topic
            and settings.google_pubsub_audience
            and settings.google_pubsub_service_account
        ):
            raise TriggerError("gmail_push_not_configured")
        profile = _send(
            manifest,
            token,
            "GET",
            "https://gmail.googleapis.com/gmail/v1/users/me/profile",
        )
        watch_email = str(profile.get("emailAddress") or "").strip()
        if not watch_email:
            raise TriggerError("provider_response_invalid")
        response = _send(
            manifest,
            token,
            "POST",
            "https://gmail.googleapis.com/gmail/v1/users/me/watch",
            payload={
                "topicName": settings.google_pubsub_topic,
                "labelIds": ["INBOX"],
                "labelFilterBehavior": "include",
            },
        )
        page_token = str(response.get("historyId") or "")
        if not page_token:
            raise TriggerError("provider_response_invalid")
        expires_at = _provider_expiration(response, now)

    row = WatchChannel(
        id=new_id("wch"),
        workspace_id=job.workspace_id,
        user_id=job.user_id,
        connection_id=connection.id,
        sync_job_id=job.id,
        service=job.service,
        channel_id=channel_id,
        token_hash=token_hash,
        resource_id=resource_id,
        page_token=page_token,
        watch_email=watch_email,
        expires_at=expires_at,
        status="active",
        created_at=now,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def start_watch(db: Session, job: SyncJob, now: datetime | None = None) -> WatchChannel:
    """Create a push watch, reusing an active channel until it needs renewal."""
    now = now or datetime.now(UTC)
    existing = db.scalar(
        select(WatchChannel)
        .where(WatchChannel.sync_job_id == job.id, WatchChannel.status == "active")
        .order_by(WatchChannel.created_at.desc())
    )
    if existing is not None and (_aware(existing.expires_at) or now) > now:
        return existing
    new = _create_watch(db, job, now)
    if existing is not None:
        _retire_replaced_watch(db, existing)
    return new


def stop_watch(db: Session, channel: WatchChannel) -> None:
    """Stop a provider channel when possible, but always make it inactive locally."""
    if channel.status == "stopped":
        return
    error = ""
    try:
        manifest, _, token = _context_for_channel(db, channel)
        if channel.service == "gmail":
            _send(
                manifest,
                token,
                "POST",
                "https://gmail.googleapis.com/gmail/v1/users/me/stop",
                payload={},
                allow_empty=True,
            )
        else:
            host_path = (
                "calendar/v3/channels/stop"
                if channel.service == "calendar"
                else "drive/v3/channels/stop"
            )
            _send(
                manifest,
                token,
                "POST",
                f"https://www.googleapis.com/{host_path}",
                payload={"id": channel.channel_id, "resourceId": channel.resource_id},
                allow_empty=True,
            )
    except TriggerError as exc:
        error = exc.code
    except Exception:
        error = "stop_failed"
        logger.exception("Failed to stop Google watch channel %s", channel.id)
    channel.status = "stopped"
    channel.error = error
    db.flush()
    if error:
        logger.warning("Google watch channel %s stop failed: %s", channel.id, error)


def _retire_replaced_watch(db: Session, channel: WatchChannel) -> None:
    if channel.service == "gmail":
        # Gmail watches are mailbox-wide; users.stop would cancel their replacement too.
        channel.status = "stopped"
        channel.error = ""
        db.flush()
        return
    stop_watch(db, channel)


def _context_for_channel(db: Session, channel: WatchChannel):
    manifest = get_manifest("google")
    connection = db.get(PluginConnection, channel.connection_id)
    if (
        manifest is None
        or connection is None
        or connection.status != "active"
        or connection.workspace_id != channel.workspace_id
        or connection.user_id != channel.user_id
    ):
        raise TriggerError("connection_unavailable")
    try:
        token = vault.access_token(
            db, connection, refresher=oauth_refresher(db, connection.workspace_id, manifest)
        )
    except (vault.CredentialUnavailable, vault.VaultUnavailable) as exc:
        raise TriggerError(str(exc)) from None
    return manifest, connection, token


def _kick(db: Session, channel: WatchChannel, now: datetime) -> bool:
    last = _aware(channel.last_notified_at)
    if last is not None and now - last < NOTIFICATION_DEBOUNCE:
        return False
    channel.last_notified_at = now
    job = db.get(SyncJob, channel.sync_job_id)
    if job is not None and job.status in ("idle", "error"):
        job.next_run_at = now
    db.commit()
    return True


def handle_google_notification(
    db: Session,
    *,
    channel_id: str,
    token: str,
    resource_state: str,
    now: datetime | None = None,
) -> bool:
    now = now or datetime.now(UTC)
    channel = db.scalar(select(WatchChannel).where(WatchChannel.channel_id == channel_id))
    if channel is None or channel.status != "active" or not token:
        logger.warning("Ignored invalid Google watch notification")
        return False
    digest = hashlib.sha256(token.encode()).hexdigest()
    if not hmac.compare_digest(digest, channel.token_hash):
        logger.warning("Ignored invalid Google watch notification")
        return False
    if resource_state.lower() == "sync":
        return True
    _kick(db, channel, now)
    return True


def handle_pubsub_notification(db: Session, email: str, now: datetime | None = None) -> int:
    now = now or datetime.now(UTC)
    normalized = email.strip().casefold()
    if not normalized:
        return 0
    channels = db.scalars(
        select(WatchChannel).where(
            WatchChannel.status == "active",
            WatchChannel.service == "gmail",
        )
    ).all()
    kicked = 0
    for channel in channels:
        if channel.watch_email.strip().casefold() == normalized and _kick(db, channel, now):
            kicked += 1
    return kicked


def renew_due(db: Session, now: datetime | None = None) -> int:
    """Replace watches expiring within a day; polling remains the fallback."""
    now = now or datetime.now(UTC)
    channels = db.scalars(select(WatchChannel).where(WatchChannel.status == "active")).all()
    renewed = 0
    for channel in channels:
        expires_at = _aware(channel.expires_at)
        if expires_at is None or expires_at > now + RENEWAL_WINDOW:
            continue
        job = db.get(SyncJob, channel.sync_job_id)
        if job is None:
            stop_watch(db, channel)
            db.commit()
            continue
        if job.status == "paused" or not service_enabled(
            db, job.workspace_id, job.plugin_id, job.service
        ):
            stop_watch(db, channel)
            db.commit()
            continue
        try:
            new = _create_watch(db, job, now)
        except TriggerError as exc:
            channel.status = "error"
            channel.error = exc.code
            db.commit()
            logger.warning("Google watch renewal failed for %s: %s", channel.id, exc.code)
            continue
        _retire_replaced_watch(db, channel)
        db.commit()
        renewed += 1
        logger.info("Renewed Google watch channel %s as %s", channel.id, new.id)
    return renewed


def prune_deliveries(now: datetime | None = None) -> int:
    """Drop delivery deduplication records after their seven-day window."""
    from ..database import SessionLocal

    now = now or datetime.now(UTC)
    with SessionLocal() as db:
        result = db.execute(
            delete(WebhookDelivery).where(WebhookDelivery.received_at < now - timedelta(days=7))
        )
        db.commit()
        return result.rowcount or 0
