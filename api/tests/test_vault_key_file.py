import base64
import hashlib
import os
import stat

import pytest

from brain.config import get_settings
from brain.database import SessionLocal
from brain.plugins import vault


def _configure(monkeypatch, path: str, *, key: str = "") -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "vault_key", key)
    monkeypatch.setattr(settings, "vault_keys", "")
    monkeypatch.setattr(settings, "vault_key_file", path)
    monkeypatch.setattr(settings, "vault_oci_key_ocid", "")
    monkeypatch.setattr(settings, "vault_oci_crypto_endpoint", "")


def test_vault_key_file_is_created_with_private_permissions_and_reused(tmp_path, monkeypatch):
    path = tmp_path / ".brain-vault-key"
    _configure(monkeypatch, str(path))

    first = vault._parse_local_keys()
    saved_value = path.read_text(encoding="ascii")
    second = vault._parse_local_keys()

    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert len(first) == 1
    assert first[0].key == second[0].key
    assert first[0].kid == hashlib.sha256(first[0].key).hexdigest()[:12]
    assert saved_value.endswith("\n")
    assert len(base64.urlsafe_b64decode(saved_value.strip())) == 32


def test_vault_key_file_existing_path_handles_concurrent_creator(tmp_path, monkeypatch):
    path = tmp_path / ".brain-vault-key"
    key = os.urandom(32)
    path.write_text(base64.urlsafe_b64encode(key).decode("ascii") + "\n", encoding="ascii")
    path.chmod(0o600)
    _configure(monkeypatch, str(path))

    parsed = vault._parse_local_keys()

    assert len(parsed) == 1
    assert parsed[0].key == key


def test_vault_key_file_refuses_group_or_world_readable_permissions(tmp_path, monkeypatch):
    path = tmp_path / ".brain-vault-key"
    path.write_text(base64.urlsafe_b64encode(os.urandom(32)).decode("ascii") + "\n")
    path.chmod(0o644)
    _configure(monkeypatch, str(path))

    with pytest.raises(vault.VaultUnavailable, match="vault_key_file_permissions"):
        vault._parse_local_keys()


def test_environment_key_takes_precedence_over_vault_key_file(tmp_path, monkeypatch):
    path = tmp_path / "must-not-be-created"
    key = os.urandom(32)
    encoded = base64.urlsafe_b64encode(key).decode("ascii")
    _configure(monkeypatch, str(path), key=encoded)

    parsed = vault._parse_local_keys()

    assert parsed[0].key == key
    assert parsed[0].kid == hashlib.sha256(key).hexdigest()[:12]
    assert not path.exists()


def test_empty_vault_key_file_disables_file_fallback(monkeypatch):
    _configure(monkeypatch, "")

    assert vault._parse_local_keys() == []
    with pytest.raises(vault.VaultUnavailable, match="vault_not_configured"):
        vault._keyring()


def test_oci_configuration_disables_file_fallback(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "vault_key", "")
    monkeypatch.setattr(settings, "vault_keys", "")
    monkeypatch.setattr(settings, "vault_key_file", "/does/not/exist")
    monkeypatch.setattr(settings, "vault_oci_key_ocid", "ocid1.key")
    monkeypatch.setattr(settings, "vault_oci_crypto_endpoint", "https://kms.example")

    assert vault._parse_local_keys() == []


def test_vault_status_reports_file_source_and_expanded_path(tmp_path, monkeypatch):
    path = tmp_path / ".brain-vault-key"
    _configure(monkeypatch, str(path))

    with SessionLocal() as db:
        status = vault.key_status(db)

    assert status["key_source"] == "file"
    assert status["key_file_path"] == str(path)
    assert status["keys"] == [status["active_kid"]]
