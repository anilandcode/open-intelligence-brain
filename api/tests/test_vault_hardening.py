import base64
import hashlib
import importlib.util
import json
import os
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from pydantic import ValidationError
from sqlalchemy import update

from brain.config import Settings, get_settings
from brain.database import SessionLocal
from brain.models import DEFAULT_WORKSPACE_ID, AuditEvent
from brain.plugins import vault
from brain.plugins.models import PluginConnection, VaultEntry, WebhookTrigger
from brain.plugins.vault import TokenBundle

OWNER = {"X-Brain-Token": "test-token"}


def _encoded(key: bytes) -> str:
    return base64.urlsafe_b64encode(key).decode()


def _set_keys(monkeypatch, *named_keys: tuple[str, bytes]) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "vault_key", "")
    monkeypatch.setattr(
        settings,
        "vault_keys",
        ",".join(f"{kid}:{_encoded(key)}" for kid, key in named_keys),
    )
    monkeypatch.setattr(settings, "vault_oci_key_ocid", "")
    monkeypatch.setattr(settings, "vault_oci_crypto_endpoint", "")


def _connection(db, connection_id: str) -> PluginConnection:
    row = PluginConnection(
        id=connection_id,
        workspace_id=DEFAULT_WORKSPACE_ID,
        user_id="user:owner",
        plugin_id="google",
        alias=connection_id,
        status="active",
        scopes="[]",
    )
    db.add(row)
    db.flush()
    return row


def _legacy_entry(db, connection: PluginConnection, key: bytes, token: str) -> VaultEntry:
    nonce = os.urandom(12)
    aad = f"{connection.workspace_id}|{connection.user_id}|{connection.id}".encode()
    ciphertext = AESGCM(key).encrypt(
        nonce,
        json.dumps({"access_token": token, "refresh_token": ""}).encode(),
        aad,
    )
    row = VaultEntry(
        connection_id=connection.id,
        workspace_id=connection.workspace_id,
        user_id=connection.user_id,
        ciphertext=base64.urlsafe_b64encode(nonce + ciphertext).decode(),
        key_id=hashlib.sha256(key).hexdigest()[:12],
        format=1,
        version=1,
    )
    db.add(row)
    db.flush()
    return row


def test_legacy_vault_rows_read_using_any_configured_key(client, monkeypatch):
    old_key = os.urandom(32)
    new_key = os.urandom(32)
    _set_keys(monkeypatch, ("active", new_key), ("old", old_key))
    with SessionLocal() as db:
        connection = _connection(db, "con_legacy_multikey")
        entry = _legacy_entry(db, connection, old_key, "legacy-token")
        db.commit()
        assert vault.access_token(db, connection) == "legacy-token"
        assert entry.format == 1


def test_new_vault_writes_use_envelope_format_and_bind_connection(client, monkeypatch):
    _set_keys(monkeypatch, ("active", os.urandom(32)))
    with SessionLocal() as db:
        connection = _connection(db, "con_envelope")
        vault.store(db, connection, TokenBundle("access-value", "refresh-value"))
        db.commit()
        entry = db.get(VaultEntry, connection.id)
        assert entry.format == 2
        assert entry.kek_id == "active"
        assert entry.wrapped_dek
        assert vault.access_token(db, connection) == "access-value"

        other = _connection(db, "con_envelope_copy")
        copied = VaultEntry(
            connection_id=other.id,
            workspace_id=entry.workspace_id,
            user_id=entry.user_id,
            ciphertext=entry.ciphertext,
            key_id=entry.key_id,
            wrapped_dek=entry.wrapped_dek,
            kek_id=entry.kek_id,
            format=entry.format,
            version=entry.version,
        )
        db.add(copied)
        db.flush()
        with pytest.raises(vault.CredentialUnavailable, match="credential_unreadable"):
            vault._open(other, copied)


def test_rotation_rewraps_vault_and_webhook_secrets_then_old_key_can_be_removed(
    client, monkeypatch
):
    old_key = os.urandom(32)
    new_key = os.urandom(32)
    _set_keys(monkeypatch, ("old", old_key))
    with SessionLocal() as db:
        connection = _connection(db, "con_rotation")
        vault.store(db, connection, TokenBundle("rotation-token"))
        ciphertext, nonce, wrapped_dek, kek_id, secret_format = vault.seal_secret(
            "webhook-secret", record_id="whk_rotation", workspace_id=DEFAULT_WORKSPACE_ID
        )
        db.add(
            WebhookTrigger(
                id="whk_rotation",
                workspace_id=DEFAULT_WORKSPACE_ID,
                user_id="user:owner",
                name="rotation",
                channel="webhook:rotation",
                secret_ciphertext=ciphertext,
                secret_nonce=nonce,
                secret_wrapped_dek=wrapped_dek,
                secret_kek_id=kek_id,
                secret_format=secret_format,
                format="brain",
                status="active",
            )
        )
        legacy_secret = "legacy-webhook-secret"
        legacy_nonce = os.urandom(12)
        legacy_aad = f"whk_legacy_rotation|{DEFAULT_WORKSPACE_ID}".encode()
        db.add(
            WebhookTrigger(
                id="whk_legacy_rotation",
                workspace_id=DEFAULT_WORKSPACE_ID,
                user_id="user:owner",
                name="legacy-rotation",
                channel="webhook:legacy-rotation",
                secret_ciphertext=base64.urlsafe_b64encode(
                    AESGCM(old_key).encrypt(legacy_nonce, legacy_secret.encode(), legacy_aad)
                ).decode(),
                secret_nonce=base64.urlsafe_b64encode(legacy_nonce).decode(),
                secret_format=1,
                format="brain",
                status="active",
            )
        )
        db.commit()

        _set_keys(monkeypatch, ("new", new_key), ("old", old_key))
        counts = vault.rewrap_all(db)
        assert counts["rotated"] == 3
        assert counts["conflicts"] == counts["unreadable"] == 0
        status = vault.key_status(db)
        assert status["active_kid"] == "new"
        assert status["entries_by_kid"] == {"new": 3}
        assert status["legacy_entries"] == 0

        _set_keys(monkeypatch, ("new", new_key))
        assert vault.access_token(db, connection) == "rotation-token"
        trigger = db.get(WebhookTrigger, "whk_rotation")
        assert (
            vault.open_secret(
                trigger.secret_ciphertext,
                trigger.secret_nonce,
                record_id=trigger.id,
                workspace_id=trigger.workspace_id,
                wrapped_dek=trigger.secret_wrapped_dek,
                kek_id=trigger.secret_kek_id,
                format=trigger.secret_format,
            )
            == "webhook-secret"
        )
        legacy_trigger = db.get(WebhookTrigger, "whk_legacy_rotation")
        assert (
            vault.open_secret(
                legacy_trigger.secret_ciphertext,
                legacy_trigger.secret_nonce,
                record_id=legacy_trigger.id,
                workspace_id=legacy_trigger.workspace_id,
                wrapped_dek=legacy_trigger.secret_wrapped_dek,
                kek_id=legacy_trigger.secret_kek_id,
                format=legacy_trigger.secret_format,
            )
            == legacy_secret
        )

        unrotated = _connection(db, "con_unrotated")
        entry = _legacy_entry(db, unrotated, old_key, "stranded-token")
        db.commit()
        with pytest.raises(vault.CredentialUnavailable, match="credential_sealed_with_another_key"):
            vault._open(unrotated, entry)


def test_tampered_wrapped_dek_is_unreadable(client, monkeypatch):
    _set_keys(monkeypatch, ("active", os.urandom(32)))
    with SessionLocal() as db:
        connection = _connection(db, "con_tampered")
        vault.store(db, connection, TokenBundle("secret-token"))
        db.commit()
        entry = db.get(VaultEntry, connection.id)
        entry.wrapped_dek = _encoded(os.urandom(64))
        db.flush()
        with pytest.raises(vault.CredentialUnavailable, match="credential_unreadable"):
            vault._open(connection, entry)


def test_rotation_compare_and_swap_preserves_a_concurrent_refresh(client, monkeypatch):
    old_key, new_key = os.urandom(32), os.urandom(32)
    _set_keys(monkeypatch, ("old", old_key))
    with SessionLocal() as db:
        connection = _connection(db, "con_race")
        vault.store(db, connection, TokenBundle("before-refresh"))
        db.commit()
        _set_keys(monkeypatch, ("new", new_key), ("old", old_key))
        original_seal = vault._seal
        raced = False

        def refresh_wins(row, bundle):
            nonlocal raced
            if not raced:
                raced = True
                key_id, ciphertext, wrapped_dek = original_seal(row, TokenBundle("fresh-token"))
                entry = db.get(VaultEntry, row.id)
                db.execute(
                    update(VaultEntry)
                    .where(VaultEntry.connection_id == row.id, VaultEntry.version == entry.version)
                    .values(
                        ciphertext=ciphertext,
                        key_id=key_id,
                        wrapped_dek=wrapped_dek,
                        kek_id=key_id,
                        format=2,
                        version=entry.version + 1,
                    )
                )
                db.flush()
            return original_seal(row, bundle)

        monkeypatch.setattr(vault, "_seal", refresh_wins)
        counts = vault.rewrap_all(db)
        assert counts["conflicts"] == 1
        assert counts["rotated"] == 0
        monkeypatch.setattr(vault, "_seal", original_seal)
        db.expire_all()
        assert vault.access_token(db, connection) == "fresh-token"


def test_oci_key_wrapper_uses_fake_client_and_hides_key_material():
    class Details:
        def __init__(self, **values):
            self.__dict__.update(values)

    module = SimpleNamespace(
        key_management=SimpleNamespace(
            models=SimpleNamespace(EncryptDataDetails=Details, DecryptDataDetails=Details)
        )
    )

    class FakeClient:
        def encrypt(self, details):
            return SimpleNamespace(data=SimpleNamespace(ciphertext=details.plaintext))

        def decrypt(self, details):
            return SimpleNamespace(data=SimpleNamespace(plaintext=details.ciphertext))

    wrapper = vault.OciKmsKey(
        "ocid1.key.oc1..private-value",
        "https://kms.example",
        client=FakeClient(),
        module=module,
    )
    dek = os.urandom(32)
    assert (
        wrapper.unwrap(wrapper.wrap(dek, b"record|workspace|dek"), b"record|workspace|dek") == dek
    )
    assert "private-value" not in repr(wrapper)
    assert "private-value" not in repr(vault.LocalKey("kid", dek))
    assert _encoded(dek) not in repr(vault.LocalKey("kid", dek))
    assert _encoded(dek) not in repr(Settings(vault_key=_encoded(dek)))
    assert "provider-token-value" not in repr(TokenBundle("provider-token-value"))


def test_vault_configuration_rejects_bad_keys_and_duplicate_ids():
    encoded = _encoded(os.urandom(32))
    with pytest.raises(ValidationError):
        Settings(vault_keys=f"duplicate:{encoded},duplicate:{encoded}")
    with pytest.raises(ValidationError):
        Settings(vault_keys="active:not-a-key")


def test_oci_dependency_is_required_only_when_oci_is_configured(monkeypatch):
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: None)
    with pytest.raises(ValidationError, match="optional oci package"):
        Settings(
            vault_oci_key_ocid="ocid1.key",
            vault_oci_crypto_endpoint="https://kms.example",
        )


def test_vault_rotation_cli_accepts_dry_run():
    from brain.cli import _parser

    args = _parser().parse_args(["vault", "rotate", "--dry-run"])
    assert args.command == "vault"
    assert args.vault_command == "rotate"
    assert args.dry_run is True


def test_vault_admin_status_and_rotation_are_audited(client, monkeypatch):
    key = os.urandom(32)
    _set_keys(monkeypatch, ("active", key))
    with SessionLocal() as db:
        connection = _connection(db, "con_admin_rotate")
        vault.store(db, connection, TokenBundle("admin-token"))
        db.commit()

    status = client.get("/api/v1/admin/vault/status", headers=OWNER)
    assert status.status_code == 200
    assert status.json()["active_kid"] == "active"
    assert _encoded(key) not in status.text
    rotated = client.post("/api/v1/admin/vault/rotate", headers=OWNER)
    assert rotated.status_code == 200
    assert rotated.json()["rotated"] == 0
    with SessionLocal() as db:
        assert any(event.action == "vault.rotated" for event in db.query(AuditEvent).all())
