"""Encrypted storage for provider tokens and standalone webhook secrets."""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
import re
import stat
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Protocol

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from sqlalchemy import and_, exists, func, or_, select, update
from sqlalchemy.orm import Session

from ..config import get_settings
from .models import (
    ModelProviderKey,
    PluginConnection,
    PluginOAuthApp,
    VaultEntry,
    WebhookTrigger,
)

REFRESH_MARGIN = timedelta(seconds=60)


class VaultUnavailable(RuntimeError):
    """No usable vault key is configured."""


class CredentialUnavailable(RuntimeError):
    """The connection has no usable credential (missing, expired or unreadable)."""


class KeyWrapper(Protocol):
    kid: str

    def wrap(self, dek: bytes, aad: bytes) -> bytes: ...

    def unwrap(self, blob: bytes, aad: bytes) -> bytes: ...


@dataclass(frozen=True, repr=False)
class LocalKey:
    kid: str
    key: bytes = field(repr=False)

    def __repr__(self) -> str:
        return f"LocalKey(kid={self.kid!r})"

    def wrap(self, dek: bytes, aad: bytes) -> bytes:
        nonce = os.urandom(12)
        return nonce + AESGCM(self.key).encrypt(nonce, dek, aad)

    def unwrap(self, blob: bytes, aad: bytes) -> bytes:
        if len(blob) < 28:
            raise InvalidTag
        return AESGCM(self.key).decrypt(blob[:12], blob[12:], aad)


class OciKmsKey:
    """OCI KMS DEK wrapper using an instance-principal signer."""

    def __init__(self, key_ocid: str, crypto_endpoint: str, client=None, module=None):
        self.kid = "oci-" + hashlib.sha256(key_ocid.encode()).hexdigest()[:12]
        self._key_ocid = key_ocid
        if module is None or client is None:
            try:
                import oci
            except ImportError as exc:
                raise VaultUnavailable(
                    "OCI vault configured but the optional oci package is missing"
                ) from exc
            module = oci
            signer = oci.auth.signers.InstancePrincipalsSecurityTokenSigner()
            client = oci.key_management.KmsCryptoClient(
                config={}, signer=signer, service_endpoint=crypto_endpoint
            )
        self._client = client
        self._models = module.key_management.models

    def __repr__(self) -> str:
        return f"OciKmsKey(kid={self.kid!r})"

    @staticmethod
    def _context(aad: bytes) -> dict[str, str]:
        return {"brain_aad": base64.b64encode(aad).decode("ascii")}

    def wrap(self, dek: bytes, aad: bytes) -> bytes:
        details = self._models.EncryptDataDetails(
            key_id=self._key_ocid,
            plaintext=base64.b64encode(dek).decode("ascii"),
            encryption_context=self._context(aad),
        )
        result = self._client.encrypt(details)
        return base64.b64decode(result.data.ciphertext)

    def unwrap(self, blob: bytes, aad: bytes) -> bytes:
        details = self._models.DecryptDataDetails(
            key_id=self._key_ocid,
            ciphertext=base64.b64encode(blob).decode("ascii"),
            encryption_context=self._context(aad),
        )
        result = self._client.decrypt(details)
        return base64.b64decode(result.data.plaintext)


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


def _parse_local_keys() -> list[LocalKey]:
    settings = get_settings()
    if settings.vault_keys:
        keys: list[LocalKey] = []
        seen: set[str] = set()
        for raw_entry in settings.vault_keys.split(","):
            kid, raw = (part.strip() for part in raw_entry.split(":", 1))
            if not re.fullmatch(r"[a-z0-9-]{1,16}", kid) or kid in seen:
                raise VaultUnavailable("invalid_or_duplicate_vault_kid")
            keys.append(LocalKey(kid, parse_key(raw)))
            seen.add(kid)
        return keys
    if settings.vault_key:
        key = parse_key(settings.vault_key)
        return [LocalKey(hashlib.sha256(key).hexdigest()[:12], key)]
    if settings.vault_oci_key_ocid and settings.vault_oci_crypto_endpoint:
        return []
    if not settings.vault_key_file:
        return []

    path = Path(settings.vault_key_file).expanduser()
    try:
        descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        pass
    except OSError as exc:
        raise VaultUnavailable("vault_key_file_unavailable") from exc
    else:
        try:
            with os.fdopen(descriptor, "w", encoding="ascii") as key_file:
                key_file.write(base64.urlsafe_b64encode(os.urandom(32)).decode("ascii") + "\n")
                key_file.flush()
                os.fsync(key_file.fileno())
        except OSError as exc:
            raise VaultUnavailable("vault_key_file_unavailable") from exc

    try:
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(descriptor, "r", encoding="ascii") as key_file:
            file_stat = os.fstat(key_file.fileno())
            if not stat.S_ISREG(file_stat.st_mode):
                raise VaultUnavailable("vault_key_file_invalid")
            if stat.S_IMODE(file_stat.st_mode) & 0o077:
                raise VaultUnavailable("vault_key_file_permissions")
            key = parse_key(key_file.read())
    except VaultUnavailable:
        raise
    except (OSError, UnicodeDecodeError) as exc:
        raise VaultUnavailable("vault_key_file_unavailable") from exc
    return [LocalKey(hashlib.sha256(key).hexdigest()[:12], key)]


def _make_oci_key(key_ocid: str, endpoint: str) -> OciKmsKey:
    return OciKmsKey(key_ocid, endpoint)


def _keyring() -> tuple[KeyWrapper, dict[str, KeyWrapper], dict[str, LocalKey], list[str]]:
    settings = get_settings()
    local_keys = _parse_local_keys()
    wrappers: dict[str, KeyWrapper] = {key.kid: key for key in local_keys}
    legacy: dict[str, LocalKey] = {}
    for key in local_keys:
        legacy[key.kid] = key
        legacy[hashlib.sha256(key.key).hexdigest()[:12]] = key
    key_ids = [key.kid for key in local_keys]
    if settings.vault_oci_key_ocid and settings.vault_oci_crypto_endpoint:
        oci_key = _make_oci_key(settings.vault_oci_key_ocid, settings.vault_oci_crypto_endpoint)
        wrappers[oci_key.kid] = oci_key
        key_ids.append(oci_key.kid)
        return oci_key, wrappers, legacy, key_ids
    if not local_keys:
        raise VaultUnavailable("vault_not_configured")
    return local_keys[0], wrappers, legacy, key_ids


def is_configured() -> bool:
    try:
        _keyring()
    except VaultUnavailable:
        return False
    return True


def _aad(connection: PluginConnection) -> bytes:
    return f"{connection.workspace_id}|{connection.user_id}|{connection.id}".encode()


def _aware(value: datetime | None) -> datetime | None:
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value


def _seal(connection: PluginConnection, bundle: TokenBundle) -> tuple[str, str, str]:
    active, _, _, _ = _keyring()
    dek = os.urandom(32)
    nonce = os.urandom(12)
    plain = json.dumps(
        {"access_token": bundle.access_token, "refresh_token": bundle.refresh_token}
    ).encode()
    sealed = AESGCM(dek).encrypt(nonce, plain, _aad(connection))
    wrapped = active.wrap(dek, _aad(connection) + b"|dek")
    return (
        active.kid,
        base64.urlsafe_b64encode(nonce + sealed).decode(),
        base64.urlsafe_b64encode(wrapped).decode(),
    )


def _open(connection: PluginConnection, entry: VaultEntry) -> TokenBundle:
    _, wrappers, legacy, _ = _keyring()
    associated = _aad(connection)
    try:
        blob = base64.urlsafe_b64decode(entry.ciphertext)
        if (entry.format or 1) == 1:
            key = legacy.get(entry.key_id)
            if key is None:
                raise CredentialUnavailable("credential_sealed_with_another_key")
            plain = AESGCM(key.key).decrypt(blob[:12], blob[12:], associated)
        elif entry.format == 2:
            wrapper = wrappers.get(entry.kek_id or "")
            if wrapper is None:
                raise CredentialUnavailable("credential_sealed_with_another_key")
            if not entry.wrapped_dek:
                raise CredentialUnavailable("credential_unreadable")
            try:
                dek = wrapper.unwrap(
                    base64.urlsafe_b64decode(entry.wrapped_dek),
                    associated + b"|dek",
                )
            except Exception as exc:
                raise CredentialUnavailable("credential_unreadable") from exc
            plain = AESGCM(dek).decrypt(blob[:12], blob[12:], associated)
        else:
            raise CredentialUnavailable("credential_unreadable")
        data = json.loads(plain)
    except CredentialUnavailable:
        raise
    except (InvalidTag, ValueError, binascii.Error, json.JSONDecodeError) as exc:
        raise CredentialUnavailable("credential_unreadable") from exc
    return TokenBundle(
        access_token=data["access_token"],
        refresh_token=data.get("refresh_token", ""),
        expires_at=_aware(entry.expires_at),
    )


def seal_secret(
    secret: str, *, record_id: str, workspace_id: str
) -> tuple[str, str, str, str, int]:
    """Encrypt a standalone secret and return its envelope metadata."""
    active, _, _, _ = _keyring()
    dek = os.urandom(32)
    nonce = os.urandom(12)
    associated = f"{record_id}|{workspace_id}".encode()
    ciphertext = AESGCM(dek).encrypt(nonce, secret.encode(), associated)
    wrapped = active.wrap(dek, associated + b"|dek")
    return (
        base64.urlsafe_b64encode(ciphertext).decode(),
        base64.urlsafe_b64encode(nonce).decode(),
        base64.urlsafe_b64encode(wrapped).decode(),
        active.kid,
        2,
    )


def open_secret(
    ciphertext: str,
    nonce: str,
    *,
    record_id: str,
    workspace_id: str,
    wrapped_dek: str | None = None,
    kek_id: str | None = None,
    format: int = 1,
) -> str:
    """Decrypt a standalone secret only in its original workspace and record."""
    associated = f"{record_id}|{workspace_id}".encode()
    try:
        raw_nonce = base64.urlsafe_b64decode(nonce)
        raw_ciphertext = base64.urlsafe_b64decode(ciphertext)
        if format == 2:
            _, wrappers, _, _ = _keyring()
            wrapper = wrappers.get(kek_id or "")
            if wrapper is None:
                raise CredentialUnavailable("credential_sealed_with_another_key")
            if not wrapped_dek:
                raise CredentialUnavailable("secret_unreadable")
            try:
                dek = wrapper.unwrap(
                    base64.urlsafe_b64decode(wrapped_dek),
                    associated + b"|dek",
                )
            except Exception as exc:
                raise CredentialUnavailable("secret_unreadable") from exc
            plain = AESGCM(dek).decrypt(raw_nonce, raw_ciphertext, associated)
        elif format == 1:
            _, _, legacy, _ = _keyring()
            if kek_id:
                key = legacy.get(kek_id)
                if key is None:
                    raise CredentialUnavailable("credential_sealed_with_another_key")
                candidates = [key]
            else:
                candidates = list(dict.fromkeys(legacy.values()))
            if not candidates:
                raise VaultUnavailable("vault_not_configured")
            plain = None
            for key in candidates:
                try:
                    plain = AESGCM(key.key).decrypt(raw_nonce, raw_ciphertext, associated)
                    break
                except InvalidTag:
                    continue
            if plain is None:
                raise CredentialUnavailable("secret_unreadable")
        else:
            raise CredentialUnavailable("secret_unreadable")
        result = plain.decode()
    except CredentialUnavailable:
        raise
    except (InvalidTag, ValueError, binascii.Error, UnicodeDecodeError) as exc:
        raise CredentialUnavailable("secret_unreadable") from exc
    return result


def store(db: Session, connection: PluginConnection, bundle: TokenBundle) -> None:
    """Seal and save a connection's tokens, replacing any earlier ones."""
    key_id, ciphertext, wrapped_dek = _seal(connection, bundle)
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
                wrapped_dek=wrapped_dek,
                kek_id=key_id,
                format=2,
                expires_at=bundle.expires_at,
                version=1,
                updated_at=now,
            )
        )
    else:
        entry.ciphertext = ciphertext
        entry.key_id = key_id
        entry.wrapped_dek = wrapped_dek
        entry.kek_id = key_id
        entry.format = 2
        entry.expires_at = bundle.expires_at
        entry.version = (entry.version or 0) + 1
        entry.updated_at = now


def rewrap_all(db: Session, batch: int = 200, *, dry_run: bool = False) -> dict[str, int | bool]:
    """Rewrap legacy or non-active entries using optimistic row updates."""
    if batch < 1:
        raise ValueError("batch must be positive")
    active, _, _, _ = _keyring()
    counts: dict[str, int | bool] = {
        "vault_entries": 0,
        "webhook_secrets": 0,
        "plugin_oauth_secrets": 0,
        "model_provider_keys": 0,
        "rotated": 0,
        "conflicts": 0,
        "unreadable": 0,
        "dry_run": dry_run,
    }
    pending_vault = or_(
        VaultEntry.format.is_(None),
        VaultEntry.format != 2,
        VaultEntry.kek_id.is_(None),
        VaultEntry.kek_id != active.kid,
    )
    last_id = ""
    while True:
        rows = db.scalars(
            select(VaultEntry)
            .where(VaultEntry.connection_id > last_id, pending_vault)
            .order_by(VaultEntry.connection_id)
            .limit(batch)
        ).all()
        if not rows:
            break
        last_id = rows[-1].connection_id
        counts["vault_entries"] = int(counts["vault_entries"]) + len(rows)
        for entry in rows:
            if dry_run:
                continue
            connection = db.get(PluginConnection, entry.connection_id)
            if connection is None:
                counts["unreadable"] = int(counts["unreadable"]) + 1
                continue
            seen_version = entry.version
            try:
                bundle = _open(connection, entry)
                key_id, ciphertext, wrapped_dek = _seal(connection, bundle)
            except (CredentialUnavailable, VaultUnavailable):
                counts["unreadable"] = int(counts["unreadable"]) + 1
                continue
            result = db.execute(
                update(VaultEntry)
                .where(
                    VaultEntry.connection_id == entry.connection_id,
                    VaultEntry.version == seen_version,
                )
                .values(
                    ciphertext=ciphertext,
                    key_id=key_id,
                    wrapped_dek=wrapped_dek,
                    kek_id=key_id,
                    format=2,
                    version=seen_version + 1,
                    updated_at=datetime.now(UTC),
                )
                .execution_options(synchronize_session=False)
            )
            if result.rowcount == 1:
                counts["rotated"] = int(counts["rotated"]) + 1
            else:
                counts["conflicts"] = int(counts["conflicts"]) + 1
        db.commit()
        db.expire_all()

    pending_secrets = or_(
        WebhookTrigger.secret_format.is_(None),
        WebhookTrigger.secret_format != 2,
        WebhookTrigger.secret_kek_id.is_(None),
        WebhookTrigger.secret_kek_id != active.kid,
    )
    last_id = ""
    while True:
        rows = db.scalars(
            select(WebhookTrigger)
            .where(WebhookTrigger.id > last_id, pending_secrets)
            .order_by(WebhookTrigger.id)
            .limit(batch)
        ).all()
        if not rows:
            break
        last_id = rows[-1].id
        counts["webhook_secrets"] = int(counts["webhook_secrets"]) + len(rows)
        for row in rows:
            if dry_run:
                continue
            try:
                secret = open_secret(
                    row.secret_ciphertext,
                    row.secret_nonce,
                    record_id=row.id,
                    workspace_id=row.workspace_id,
                    wrapped_dek=row.secret_wrapped_dek,
                    kek_id=row.secret_kek_id,
                    format=row.secret_format or 1,
                )
                ciphertext, nonce, wrapped_dek, key_id, secret_format = seal_secret(
                    secret,
                    record_id=row.id,
                    workspace_id=row.workspace_id,
                )
            except (CredentialUnavailable, VaultUnavailable):
                counts["unreadable"] = int(counts["unreadable"]) + 1
                continue
            result = db.execute(
                update(WebhookTrigger)
                .where(
                    WebhookTrigger.id == row.id,
                    WebhookTrigger.secret_ciphertext == row.secret_ciphertext,
                    WebhookTrigger.secret_nonce == row.secret_nonce,
                    WebhookTrigger.secret_wrapped_dek == row.secret_wrapped_dek,
                    WebhookTrigger.secret_kek_id == row.secret_kek_id,
                    WebhookTrigger.secret_format == row.secret_format,
                )
                .values(
                    secret_ciphertext=ciphertext,
                    secret_nonce=nonce,
                    secret_wrapped_dek=wrapped_dek,
                    secret_kek_id=key_id,
                    secret_format=secret_format,
                )
                .execution_options(synchronize_session=False)
            )
            if result.rowcount == 1:
                counts["rotated"] = int(counts["rotated"]) + 1
            else:
                counts["conflicts"] = int(counts["conflicts"]) + 1
        db.commit()
        db.expire_all()

    pending_oauth_secrets = and_(
        PluginOAuthApp.secret_ciphertext.is_not(None),
        or_(
            PluginOAuthApp.secret_format.is_(None),
            PluginOAuthApp.secret_format != 2,
            PluginOAuthApp.secret_kek_id.is_(None),
            PluginOAuthApp.secret_kek_id != active.kid,
        ),
    )
    last_id = ""
    while True:
        rows = db.scalars(
            select(PluginOAuthApp)
            .where(PluginOAuthApp.id > last_id, pending_oauth_secrets)
            .order_by(PluginOAuthApp.id)
            .limit(batch)
        ).all()
        if not rows:
            break
        last_id = rows[-1].id
        counts["plugin_oauth_secrets"] = int(counts["plugin_oauth_secrets"]) + len(rows)
        for row in rows:
            if dry_run:
                continue
            if not row.secret_nonce:
                counts["unreadable"] = int(counts["unreadable"]) + 1
                continue
            try:
                secret = open_secret(
                    row.secret_ciphertext,
                    row.secret_nonce,
                    record_id=row.plugin_id,
                    workspace_id=row.workspace_id,
                    wrapped_dek=row.secret_wrapped_dek,
                    kek_id=row.secret_kek_id,
                    format=row.secret_format or 1,
                )
                ciphertext, nonce, wrapped_dek, key_id, secret_format = seal_secret(
                    secret,
                    record_id=row.plugin_id,
                    workspace_id=row.workspace_id,
                )
            except (CredentialUnavailable, VaultUnavailable):
                counts["unreadable"] = int(counts["unreadable"]) + 1
                continue
            result = db.execute(
                update(PluginOAuthApp)
                .where(
                    PluginOAuthApp.id == row.id,
                    PluginOAuthApp.secret_ciphertext == row.secret_ciphertext,
                    PluginOAuthApp.secret_nonce == row.secret_nonce,
                    PluginOAuthApp.secret_wrapped_dek == row.secret_wrapped_dek,
                    PluginOAuthApp.secret_kek_id == row.secret_kek_id,
                    PluginOAuthApp.secret_format == row.secret_format,
                )
                .values(
                    secret_ciphertext=ciphertext,
                    secret_nonce=nonce,
                    secret_wrapped_dek=wrapped_dek,
                    secret_kek_id=key_id,
                    secret_format=secret_format,
                )
                .execution_options(synchronize_session=False)
            )
            if result.rowcount == 1:
                counts["rotated"] = int(counts["rotated"]) + 1
            else:
                counts["conflicts"] = int(counts["conflicts"]) + 1
        db.commit()
        db.expire_all()

    pending_model_keys = or_(
        ModelProviderKey.secret_format != 2,
        ModelProviderKey.secret_kek_id != active.kid,
    )
    last_id = ""
    while True:
        rows = db.scalars(
            select(ModelProviderKey)
            .where(ModelProviderKey.id > last_id, pending_model_keys)
            .order_by(ModelProviderKey.id)
            .limit(batch)
        ).all()
        if not rows:
            break
        last_id = rows[-1].id
        counts["model_provider_keys"] = int(counts["model_provider_keys"]) + len(rows)
        for row in rows:
            if dry_run:
                continue
            try:
                secret = open_secret(
                    row.secret_ciphertext,
                    row.secret_nonce,
                    record_id=row.id,
                    workspace_id=row.workspace_id,
                    wrapped_dek=row.secret_wrapped_dek,
                    kek_id=row.secret_kek_id,
                    format=row.secret_format,
                )
                ciphertext, nonce, wrapped_dek, key_id, secret_format = seal_secret(
                    secret,
                    record_id=row.id,
                    workspace_id=row.workspace_id,
                )
            except (CredentialUnavailable, VaultUnavailable):
                counts["unreadable"] = int(counts["unreadable"]) + 1
                continue
            result = db.execute(
                update(ModelProviderKey)
                .where(
                    ModelProviderKey.id == row.id,
                    ModelProviderKey.secret_ciphertext == row.secret_ciphertext,
                )
                .values(
                    secret_ciphertext=ciphertext,
                    secret_nonce=nonce,
                    secret_wrapped_dek=wrapped_dek,
                    secret_kek_id=key_id,
                    secret_format=secret_format,
                )
                .execution_options(synchronize_session=False)
            )
            if result.rowcount == 1:
                counts["rotated"] = int(counts["rotated"]) + 1
            else:
                counts["conflicts"] = int(counts["conflicts"]) + 1
        db.commit()
        db.expire_all()
    return counts


def key_status(db: Session, workspace_id: str | None = None) -> dict:
    """Return key identifiers and counts, never key material.

    With `workspace_id`, counts cover only that workspace's secrets.
    """

    def scoped(stmt, model):
        return stmt if workspace_id is None else stmt.where(model.workspace_id == workspace_id)

    settings = get_settings()
    if settings.vault_oci_key_ocid and settings.vault_oci_crypto_endpoint:
        key_source = "oci"
    elif settings.vault_keys or settings.vault_key:
        key_source = "env"
    elif settings.vault_key_file:
        key_source = "file"
    else:
        key_source = "none"
    try:
        active, _, _, key_ids = _keyring()
        active_kid: str | None = active.kid
    except VaultUnavailable:
        key_ids = []
        active_kid = None
    entries_by_kid: dict[str, int] = {}
    legacy_entries = 0
    for entry_format, kek_id, key_id, count in db.execute(
        scoped(
            select(
                VaultEntry.format,
                VaultEntry.kek_id,
                VaultEntry.key_id,
                func.count(),
            ),
            VaultEntry,
        ).group_by(VaultEntry.format, VaultEntry.kek_id, VaultEntry.key_id)
    ):
        if entry_format != 2:
            legacy_entries += count
        kid = kek_id if entry_format == 2 else key_id
        label = kid or "legacy"
        entries_by_kid[label] = entries_by_kid.get(label, 0) + count
    for secret_format, kek_id, count in db.execute(
        scoped(
            select(
                WebhookTrigger.secret_format,
                WebhookTrigger.secret_kek_id,
                func.count(),
            ),
            WebhookTrigger,
        ).group_by(WebhookTrigger.secret_format, WebhookTrigger.secret_kek_id)
    ):
        if secret_format != 2:
            legacy_entries += count
        label = kek_id if secret_format == 2 else (kek_id or "legacy")
        entries_by_kid[label] = entries_by_kid.get(label, 0) + count
    for secret_format, kek_id, count in db.execute(
        scoped(
            select(
                PluginOAuthApp.secret_format,
                PluginOAuthApp.secret_kek_id,
                func.count(),
            ),
            PluginOAuthApp,
        )
        .where(PluginOAuthApp.secret_ciphertext.is_not(None))
        .group_by(PluginOAuthApp.secret_format, PluginOAuthApp.secret_kek_id)
    ):
        if secret_format != 2:
            legacy_entries += count
        label = kek_id if secret_format == 2 else (kek_id or "legacy")
        entries_by_kid[label] = entries_by_kid.get(label, 0) + count
    for secret_format, kek_id, count in db.execute(
        scoped(
            select(
                ModelProviderKey.secret_format,
                ModelProviderKey.secret_kek_id,
                func.count(),
            ),
            ModelProviderKey,
        ).group_by(ModelProviderKey.secret_format, ModelProviderKey.secret_kek_id)
    ):
        if secret_format != 2:
            legacy_entries += count
        entries_by_kid[kek_id] = entries_by_kid.get(kek_id, 0) + count
    result = {
        "active_kid": active_kid,
        "keys": key_ids,
        "entries_by_kid": entries_by_kid,
        "legacy_entries": legacy_entries,
        "key_source": key_source,
    }
    if key_source == "file":
        result["key_file_path"] = str(Path(settings.vault_key_file).expanduser())
    return result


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


def mark_needs_reconnect(connection: PluginConnection) -> None:
    connection.status = "needs_reconnect"
    connection.updated_at = datetime.now(UTC)


def _mark_needs_reconnect_after_rejected_refresh(
    db: Session, connection: PluginConnection, seen_version: int
) -> None:
    db.execute(
        update(PluginConnection)
        .where(
            PluginConnection.id == connection.id,
            PluginConnection.status == "active",
            exists(
                select(VaultEntry.connection_id).where(
                    VaultEntry.connection_id == connection.id,
                    VaultEntry.version == seen_version,
                )
            ),
        )
        .values(status="needs_reconnect", updated_at=datetime.now(UTC))
    )
    db.commit()
    db.refresh(connection)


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
    try:
        fresh = refresher(bundle)
    except CredentialUnavailable as exc:
        if str(exc) == "refresh_rejected":
            _mark_needs_reconnect_after_rejected_refresh(db, connection, seen_version)
        raise
    if not fresh.refresh_token:
        fresh = TokenBundle(fresh.access_token, bundle.refresh_token, fresh.expires_at)
    key_id, ciphertext, wrapped_dek = _seal(connection, fresh)
    swapped = db.execute(
        update(VaultEntry)
        .where(VaultEntry.connection_id == connection.id, VaultEntry.version == seen_version)
        .values(
            ciphertext=ciphertext,
            key_id=key_id,
            wrapped_dek=wrapped_dek,
            kek_id=key_id,
            format=2,
            expires_at=fresh.expires_at,
            version=seen_version + 1,
            updated_at=datetime.now(UTC),
        )
    )
    if swapped.rowcount == 1:
        db.execute(
            update(PluginConnection)
            .where(
                PluginConnection.id == connection.id,
                PluginConnection.status == "needs_reconnect",
            )
            .values(status="active", updated_at=datetime.now(UTC))
        )
    db.commit()
    if swapped.rowcount == 1:
        return fresh.access_token
    db.expire_all()
    winner = db.get(VaultEntry, connection.id)
    if winner is None:
        raise CredentialUnavailable("no_credential")
    return _open(connection, winner).access_token
