"""Authenticated management and signed public receivers for event triggers."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import re
import secrets
import time
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .access import WorkspaceAccess, audit_access, require_scope, resolve_request_access
from .config import get_settings
from .database import get_db
from .models import Workspace, new_id
from .plugins import triggers as push_triggers
from .plugins import vault
from .plugins.models import WatchChannel, WebhookDelivery, WebhookTrigger
from .plugins.runtime import connection_owner
from .plugins_schemas import WatchChannelRead, WebhookCreate, WebhookCreated, WebhookRead
from .turns import handle_event

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1", tags=["Triggers"])
MAX_PUBSUB_BODY = 64 * 1024
MAX_WEBHOOK_BODY = 256 * 1024
# Printable ASCII without ".", so the signed `timestamp.delivery.body` string splits one way.
BRAIN_DELIVERY_ID = re.compile(r"[\x21-\x2d\x2f-\x7e]{1,100}")


def _resolve_access(
    db: Session = Depends(get_db),
    x_brain_token: str = Header(""),
    x_brain_session: str = Header(""),
    x_brain_workspace: str | None = Header(None),
) -> WorkspaceAccess:
    return resolve_request_access(db, x_brain_token, x_brain_session, x_brain_workspace)


def _require_admin(access: WorkspaceAccess) -> None:
    require_scope(access, "admin")
    if not access.can_administer:
        raise HTTPException(403, "Only an owner or admin can manage webhooks")


def _system_access(db: Session, workspace_id: str) -> WorkspaceAccess:
    workspace = db.get(Workspace, workspace_id)
    if workspace is None:
        raise HTTPException(404, "workspace_not_found")
    return WorkspaceAccess(
        workspace=workspace,
        principal="system",
        role="member",
        actor_kind="system",
        scopes=frozenset(),
    )


async def _bounded_body(request: Request, limit: int) -> bytes:
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > limit:
            raise HTTPException(413, "body_too_large")
        body.extend(chunk)
    return bytes(body)


def _verify_pubsub_jwt(token: str) -> dict:
    from google.auth.transport.requests import Request as GoogleAuthRequest
    from google.oauth2 import id_token

    settings = get_settings()
    if not settings.google_pubsub_audience:
        raise ValueError("pubsub_audience_not_configured")
    return id_token.verify_oauth2_token(
        token,
        GoogleAuthRequest(),
        audience=settings.google_pubsub_audience,
    )


@router.get("/triggers", response_model=list[WatchChannelRead])
def list_watch_channels(
    access: WorkspaceAccess = Depends(_resolve_access),
    db: Session = Depends(get_db),
) -> list[WatchChannelRead]:
    require_scope(access, "connectors:read")
    rows = db.scalars(
        select(WatchChannel)
        .where(
            WatchChannel.workspace_id == access.workspace_id,
            WatchChannel.user_id == connection_owner(access),
        )
        .order_by(WatchChannel.created_at.desc())
    ).all()
    return [WatchChannelRead.model_validate(row, from_attributes=True) for row in rows]


@router.post("/webhooks", response_model=WebhookCreated, status_code=201)
def create_webhook(
    body: WebhookCreate,
    access: WorkspaceAccess = Depends(_resolve_access),
    db: Session = Depends(get_db),
) -> WebhookCreated:
    _require_admin(access)
    if not vault.is_configured():
        raise HTTPException(409, "vault_not_configured")
    now = datetime.now(UTC)
    trigger_id = new_id("whk")
    secret = secrets.token_urlsafe(32)
    try:
        ciphertext, nonce, wrapped_dek, kek_id, secret_format = vault.seal_secret(
            secret,
            record_id=trigger_id,
            workspace_id=access.workspace_id,
        )
    except vault.VaultUnavailable as exc:
        raise HTTPException(409, "vault_not_configured") from exc
    row = WebhookTrigger(
        id=trigger_id,
        workspace_id=access.workspace_id,
        user_id=connection_owner(access),
        name=body.name.strip(),
        channel=body.channel,
        secret_ciphertext=ciphertext,
        secret_nonce=nonce,
        secret_wrapped_dek=wrapped_dek,
        secret_kek_id=kek_id,
        secret_format=secret_format,
        format=body.format,
        status="active",
        created_at=now,
    )
    db.add(row)
    audit_access(db, access, "webhook.created", f"{row.name} on {row.channel}")
    db.commit()
    db.refresh(row)
    public = get_settings().public_base_url.rstrip("/")
    return WebhookCreated(
        id=row.id,
        name=row.name,
        channel=row.channel,
        format=row.format,
        status=row.status,
        last_event_at=row.last_event_at,
        created_at=row.created_at,
        url=f"{public}/api/v1/triggers/webhooks/{row.id}",
        secret=secret,
    )


@router.get("/webhooks", response_model=list[WebhookRead])
def list_webhooks(
    access: WorkspaceAccess = Depends(_resolve_access),
    db: Session = Depends(get_db),
) -> list[WebhookRead]:
    _require_admin(access)
    rows = db.scalars(
        select(WebhookTrigger)
        .where(
            WebhookTrigger.workspace_id == access.workspace_id,
            WebhookTrigger.user_id == connection_owner(access),
        )
        .order_by(WebhookTrigger.created_at.desc())
    ).all()
    return [WebhookRead.model_validate(row, from_attributes=True) for row in rows]


@router.delete("/webhooks/{trigger_id}", status_code=204)
def disable_webhook(
    trigger_id: str,
    access: WorkspaceAccess = Depends(_resolve_access),
    db: Session = Depends(get_db),
) -> Response:
    _require_admin(access)
    row = db.scalar(
        select(WebhookTrigger).where(
            WebhookTrigger.id == trigger_id,
            WebhookTrigger.workspace_id == access.workspace_id,
            WebhookTrigger.user_id == connection_owner(access),
        )
    )
    if row is None:
        raise HTTPException(404, "webhook_not_found")
    row.status = "disabled"
    audit_access(db, access, "webhook.deleted", f"{row.name} on {row.channel}")
    db.commit()
    return Response(status_code=204)


@router.post("/triggers/google/notify", include_in_schema=False)
def google_notify(
    x_goog_channel_id: str = Header("", alias="X-Goog-Channel-ID"),
    x_goog_channel_token: str = Header("", alias="X-Goog-Channel-Token"),
    x_goog_resource_state: str = Header("", alias="X-Goog-Resource-State"),
    x_goog_message_number: str = Header("", alias="X-Goog-Message-Number"),
    db: Session = Depends(get_db),
) -> Response:
    del x_goog_message_number
    push_triggers.handle_google_notification(
        db,
        channel_id=x_goog_channel_id,
        token=x_goog_channel_token,
        resource_state=x_goog_resource_state,
    )
    return Response(status_code=204)


@router.post("/triggers/google/pubsub", include_in_schema=False)
async def google_pubsub(
    request: Request,
    authorization: str = Header(""),
    db: Session = Depends(get_db),
) -> Response:
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise HTTPException(401, "invalid_pubsub_token")
    try:
        claims = _verify_pubsub_jwt(token)
    except Exception:
        logger.warning("Rejected invalid Google Pub/Sub OIDC token")
        raise HTTPException(401, "invalid_pubsub_token") from None
    settings = get_settings()
    if (
        not isinstance(claims, dict)
        or not isinstance(claims.get("email"), str)
        or claims["email"].casefold() != settings.google_pubsub_service_account.casefold()
        or claims.get("email_verified") is not True
    ):
        logger.warning("Rejected Google Pub/Sub token with an unexpected service account")
        raise HTTPException(401, "invalid_pubsub_token")
    body = await _bounded_body(request, MAX_PUBSUB_BODY)
    try:
        envelope = json.loads(body)
        encoded = envelope["message"]["data"]
        payload = json.loads(base64.b64decode(encoded, validate=True))
        email = payload["emailAddress"]
        if not isinstance(email, str):
            raise ValueError("invalid_email")
    except (KeyError, TypeError, ValueError, UnicodeDecodeError):
        logger.warning("Ignored malformed verified Google Pub/Sub notification")
        return Response(status_code=204)
    push_triggers.handle_pubsub_notification(db, email)
    return Response(status_code=204)


def _signature_matches(header: str, secret: str, body: bytes) -> bool:
    if not header.startswith("sha256="):
        return False
    supplied = header.removeprefix("sha256=")
    if len(supplied) != 64:
        return False
    expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(supplied, expected)


def _brain_delivery_id_valid(delivery_id: str) -> bool:
    return BRAIN_DELIVERY_ID.fullmatch(delivery_id) is not None


def _webhook_text(trigger: WebhookTrigger, payload: dict, headers) -> tuple[str, str]:
    if trigger.format == "brain":
        delivery_id = headers.get("x-brain-delivery", "")
        text = payload.get("text")
        if not isinstance(text, str) or len(text) > 2000:
            raise HTTPException(400, "invalid_webhook_text")
        return delivery_id, text

    delivery_id = headers.get("x-github-delivery", "")
    event = headers.get("x-github-event", "")
    if not (1 <= len(delivery_id) <= 100) or not event:
        raise HTTPException(401, "invalid_webhook")
    if event == "ping":
        return delivery_id, ""
    action = str(payload.get("action") or "")
    repository = payload.get("repository")
    repository_name = repository.get("full_name", "") if isinstance(repository, dict) else ""
    title = ""
    for key in ("pull_request", "issue"):
        item = payload.get(key)
        if isinstance(item, dict) and item.get("title"):
            title = str(item["title"])
            break
    if not title:
        commit = payload.get("head_commit")
        if isinstance(commit, dict):
            message = str(commit.get("message") or "")
            title = message.splitlines()[0] if message else ""
    text = f"GitHub {event} {action} in {repository_name}: {title}".strip()[:500]
    return delivery_id, text


@router.post("/triggers/webhooks/{trigger_id}", include_in_schema=False)
async def receive_webhook(
    trigger_id: str,
    request: Request,
    db: Session = Depends(get_db),
) -> Response:
    body = await _bounded_body(request, MAX_WEBHOOK_BODY)
    trigger = db.get(WebhookTrigger, trigger_id)
    if trigger is None or trigger.status != "active":
        raise HTTPException(401, "invalid_webhook")
    try:
        secret = vault.open_secret(
            trigger.secret_ciphertext,
            trigger.secret_nonce,
            record_id=trigger.id,
            workspace_id=trigger.workspace_id,
            wrapped_dek=trigger.secret_wrapped_dek,
            kek_id=trigger.secret_kek_id,
            format=trigger.secret_format or 1,
        )
    except (vault.CredentialUnavailable, vault.VaultUnavailable):
        raise HTTPException(401, "invalid_webhook") from None

    signature = (
        request.headers.get("x-brain-signature", "")
        if trigger.format == "brain"
        else request.headers.get("x-hub-signature-256", "")
    )
    signed_body = body
    if trigger.format == "brain":
        timestamp = request.headers.get("x-brain-timestamp", "")
        delivery_header = request.headers.get("x-brain-delivery", "")
        if (
            not timestamp.isascii()
            or not timestamp.isdigit()
            or abs(int(time.time()) - int(timestamp)) > 300
            or not _brain_delivery_id_valid(delivery_header)
        ):
            raise HTTPException(401, "invalid_webhook")
        signed_body = f"{timestamp}.{delivery_header}.".encode() + body
    if not _signature_matches(signature, secret, signed_body):
        raise HTTPException(401, "invalid_webhook")
    try:
        payload = json.loads(body)
    except (ValueError, UnicodeDecodeError) as exc:
        raise HTTPException(400, "invalid_webhook_body") from exc
    if not isinstance(payload, dict):
        raise HTTPException(400, "invalid_webhook_body")
    delivery_id, text = _webhook_text(trigger, payload, request.headers)
    if trigger.format == "github" and request.headers.get("x-github-event") == "ping":
        return Response(status_code=204)

    # GitHub signs only the body, so a captured body must not replay under a new delivery id.
    dedupe_keys = [delivery_id]
    if trigger.format == "github":
        dedupe_keys.append("body:sha256:" + hashlib.sha256(body).hexdigest())
    existing = db.scalar(
        select(WebhookDelivery.id)
        .where(
            WebhookDelivery.trigger_id == trigger.id,
            WebhookDelivery.delivery_id.in_(dedupe_keys),
        )
        .limit(1)
    )
    if existing is not None:
        return Response(status_code=204)
    now = datetime.now(UTC)
    for key in dedupe_keys:
        db.add(
            WebhookDelivery(
                id=new_id("whd"),
                trigger_id=trigger.id,
                delivery_id=key,
                received_at=now,
            )
        )
    trigger.last_event_at = now
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        return Response(status_code=204)

    access = _system_access(db, trigger.workspace_id)
    try:
        outcome = handle_event(
            db,
            access,
            channel=trigger.channel,
            text=text,
            author="",
            external_id=delivery_id[:120],
            addressed=False,
            is_bot=False,
            provider=True,
        )
    except Exception:
        db.rollback()
        logger.exception("Webhook event triage failed for trigger %s", trigger.id)
        raise
    return Response(
        content=json.dumps({"event_id": outcome.event.id}),
        status_code=202,
        media_type="application/json",
    )
