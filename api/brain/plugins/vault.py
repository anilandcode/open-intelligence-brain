"""Encrypted storage for provider tokens.

Tokens are sealed with AES-GCM under `BRAIN_VAULT_KEY` (32 bytes, URL-safe
base64). The associated data binds each ciphertext to its workspace, user and
connection. Access tokens are refreshed here, server-side, and handed only to
the handler that calls the provider; no function in this module returns a
token to an API response, and nothing logs one.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from sqlalchemy import update
from sqlalchemy.orm import Session

from ..config import get_settings
from .models import PluginConnection, VaultEntry

REFRESH_MARGIN = timedelta(seconds=60)


class VaultUnavailable(RuntimeError):
    """No usable vault key is configured."""


class CredentialUnavailable(RuntimeError):
    """The connection has no usable credential (missing, expired or unreadable)."""


@dataclass(frozen=True)
class TokenBundle:
    access_token: str
    refresh_token: str = ""
    expires_at: datetime | None = None

    def __repr__(self) -> str:  # never print a token, even in a traceback
        return f"TokenBundle(expires_at={self.expires_at!r})"


Refresher = Callable[[TokenBundle], TokenBundle]


def parse_key(raw: str) -> bytes:
    try:
        key = base64.urlsafe_b64decode(raw.strip() + "=" * (-len(raw.strip()) % 4))
    except (binascii.Error, ValueError) as exc:
        raise VaultUnavailable("BRAIN_VAULT_KEY is not valid base64") from exc
    if len(key) != 32:
        raise VaultUnavailable("BRAIN_VAULT_KEY must decode to 32 bytes")
    return key


def _cipher() -> tuple[str, AESGCM]:
    raw = get_settings().vault_key
    if not raw:
        raise VaultUnavailable("vault_not_configured")
    key = parse_key(raw)
    return hashlib.sha256(key).hexdigest()[:12], AESGCM(key)


def is_configured() -> bool:
    try:
        _cipher()
    except VaultUnavailable:
        return False
    return True


def _aad(connection: PluginConnection) -> bytes:
    return f"{connection.workspace_id}|{connection.user_id}|{connection.id}".encode()


def _aware(value: datetime | None) -> datetime | None:
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value


def _seal(connection: PluginConnection, bundle: TokenBundle) -> tuple[str, str]:
    key_id, cipher = _cipher()
    nonce = os.urandom(12)
    plain = json.dumps(
        {"access_token": bundle.access_token, "refresh_token": bundle.refresh_token}
    ).encode()
    sealed = cipher.encrypt(nonce, plain, _aad(connection))
    return key_id, base64.urlsafe_b64encode(nonce + sealed).decode()


def _open(connection: PluginConnection, entry: VaultEntry) -> TokenBundle:
    key_id, cipher = _cipher()
    if entry.key_id != key_id:
        raise CredentialUnavailable("credential_sealed_with_another_key")
    blob = base64.urlsafe_b64decode(entry.ciphertext)
    try:
        plain = cipher.decrypt(blob[:12], blob[12:], _aad(connection))
    except InvalidTag as exc:
        raise CredentialUnavailable("credential_unreadable") from exc
    data = json.loads(plain)
    return TokenBundle(
        access_token=data["access_token"],
        refresh_token=data.get("refresh_token", ""),
        expires_at=_aware(entry.expires_at),
    )


def seal_secret(secret: str, *, record_id: str, workspace_id: str) -> tuple[str, str]:
    """Encrypt a standalone secret with workspace-bound associated data."""
    _, cipher = _cipher()
    nonce = os.urandom(12)
    associated = f"{record_id}|{workspace_id}".encode()
    ciphertext = cipher.encrypt(nonce, secret.encode(), associated)
    return (
        base64.urlsafe_b64encode(ciphertext).decode(),
        base64.urlsafe_b64encode(nonce).decode(),
    )


def open_secret(ciphertext: str, nonce: str, *, record_id: str, workspace_id: str) -> str:
    """Decrypt a standalone secret only in its original workspace and record."""
    _, cipher = _cipher()
    associated = f"{record_id}|{workspace_id}".encode()
    try:
        plain = cipher.decrypt(
            base64.urlsafe_b64decode(nonce),
            base64.urlsafe_b64decode(ciphertext),
            associated,
        )
    except (InvalidTag, ValueError) as exc:
        raise CredentialUnavailable("secret_unreadable") from exc
    return plain.decode()


def store(db: Session, connection: PluginConnection, bundle: TokenBundle) -> None:
    """Seal and save a connection's tokens, replacing any earlier ones."""
    key_id, ciphertext = _seal(connection, bundle)
    entry = db.get(VaultEntry, connection.id)
    now = datetime.now(UTC)
    if entry is None:
        db.add(
            VaultEntry(
                connection_id=connection.id,
                workspace_id=connection.workspace_id,
                user_id=connection.user_id,
                ciphertext=ciphertext,
                key_id=key_id,
                expires_at=bundle.expires_at,
                version=1,
                updated_at=now,
            )
        )
    else:
        entry.ciphertext = ciphertext
        entry.key_id = key_id
        entry.expires_at = bundle.expires_at
        entry.version = (entry.version or 0) + 1
        entry.updated_at = now


def stored_refresh_token(db: Session, connection: PluginConnection) -> str:
    """The refresh token already sealed for this connection, or "". Server-side only."""
    entry = db.get(VaultEntry, connection.id)
    if entry is None:
        return ""
    try:
        return _open(connection, entry).refresh_token
    except (CredentialUnavailable, VaultUnavailable):
        return ""


def forget(db: Session, connection: PluginConnection) -> None:
    entry = db.get(VaultEntry, connection.id)
    if entry is not None:
        db.delete(entry)


def credential_state(db: Session, connection: PluginConnection) -> tuple[str, datetime | None]:
    """ "stored", "expired" or "none", and the expiry. Never the token."""
    entry = db.get(VaultEntry, connection.id)
    if entry is None:
        return "none", None
    expires = _aware(entry.expires_at)
    if expires is not None and expires <= datetime.now(UTC):
        return "expired", expires
    return "stored", expires


def access_token(
    db: Session,
    connection: PluginConnection,
    *,
    refresher: Refresher | None = None,
    now: datetime | None = None,
) -> str:
    """The connection's current access token, refreshed first when it is about to expire.

    For server-side provider calls only. The provider refresh runs with no
    transaction open, and the write is a compare-and-swap on the entry's
    version: when two callers refresh at once, the loser uses the winner's token.
    """
    now = now or datetime.now(UTC)
    entry = db.get(VaultEntry, connection.id)
    if entry is None or connection.status != "active":
        raise CredentialUnavailable("no_credential")
    bundle = _open(connection, entry)
    if bundle.expires_at is None or bundle.expires_at - now > REFRESH_MARGIN:
        return bundle.access_token
    if refresher is None or not bundle.refresh_token:
        raise CredentialUnavailable("credential_expired")
    seen_version = entry.version
    db.commit()
    fresh = refresher(bundle)
    if not fresh.refresh_token:
        fresh = TokenBundle(fresh.access_token, bundle.refresh_token, fresh.expires_at)
    key_id, ciphertext = _seal(connection, fresh)
    swapped = db.execute(
        update(VaultEntry)
        .where(VaultEntry.connection_id == connection.id, VaultEntry.version == seen_version)
        .values(
            ciphertext=ciphertext,
            key_id=key_id,
            expires_at=fresh.expires_at,
            version=seen_version + 1,
            updated_at=datetime.now(UTC),
        )
    )
    db.commit()
    if swapped.rowcount == 1:
        return fresh.access_token
    db.expire_all()
    winner = db.get(VaultEntry, connection.id)
    if winner is None:
        raise CredentialUnavailable("no_credential")
    return _open(connection, winner).access_token
