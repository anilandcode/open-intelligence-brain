import base64
import builtins
import json
import runpy
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from brain.services import encrypt_backup_data

READER = Path(__file__).resolve().parents[2] / "scripts" / "oib_reader.py"
PASSPHRASE = "test-only cafe passphrase"


@pytest.fixture
def real_export(client, headers, tmp_path):
    source = client.post(
        "/api/v1/sources",
        headers=headers,
        json={
            "title": "Café operations",
            "kind": "note",
            "sensitivity": "internal",
            "content": "The café closes at 8 p.m. on weekdays.",
        },
    )
    assert source.is_success, source.text
    plaintext = client.get("/api/v1/export", headers=headers)
    assert plaintext.is_success, plaintext.text
    encrypted = client.get(
        "/api/v1/export",
        headers={**headers, "X-Brain-Encryption-Passphrase": PASSPHRASE},
    )
    assert encrypted.is_success, encrypted.text
    backup = tmp_path / "backup.oib"
    backup.write_bytes(encrypted.content)
    return backup, plaintext.json()


def test_reader_module_without_brain_imports(real_export, monkeypatch):
    backup, expected = real_export
    actual_import = builtins.__import__

    def no_brain_import(name, *args, **kwargs):
        assert name.split(".")[0] != "brain", "The standalone reader must not import brain"
        return actual_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", no_brain_import)
    reader = runpy.run_path(str(READER))
    envelope = backup.read_bytes()
    payload = reader["decrypt_backup"](envelope, PASSPHRASE)
    assert payload == expected
    assert "café" in payload["sources"][0]["content"]
    raw = base64.b64decode(json.loads(envelope)["encrypted_data"])
    assert reader["decrypt_backup"](raw, PASSPHRASE) == payload
    summary = reader["inspect_backup"](payload)
    assert summary["workspace"] == expected["workspace"]
    assert summary["schema_version"] == 4
    assert summary["counts"]["sources"] == 1


@pytest.mark.parametrize("command", ["inspect", "decrypt"])
def test_reader_cli(real_export, tmp_path, command):
    backup, expected = real_export
    script = shutil.copyfile(READER, tmp_path / READER.name)
    result = subprocess.run(
        [sys.executable, "-I", script, command, backup],
        cwd=tmp_path,
        env={"OIB_PASSPHRASE": PASSPHRASE},
        capture_output=True,
        text=True,
        timeout=10,
        check=True,
    )
    assert not result.stderr
    if command == "decrypt":
        assert json.loads(result.stdout) == expected
    else:
        assert json.loads(result.stdout) == {
            "schema_version": 4,
            "workspace": expected["workspace"],
            "counts": {
                key: len(value) for key, value in expected.items() if isinstance(value, list)
            },
        }


@pytest.mark.parametrize("tampered", [False, True], ids=["wrong-passphrase", "tampered-token"])
def test_reader_cli_rejects_unauthenticated_backups(real_export, tampered):
    backup, _ = real_export
    if tampered:
        envelope = json.loads(backup.read_bytes())
        container = base64.b64decode(envelope["encrypted_data"])
        prefix, token = container[:27], container[27:]
        decoded_token = bytearray(base64.urlsafe_b64decode(token))
        decoded_token[-1] ^= 1
        envelope["encrypted_data"] = base64.b64encode(
            prefix + base64.urlsafe_b64encode(decoded_token)
        ).decode("ascii")
        backup.write_text(json.dumps(envelope), encoding="utf-8")

    result = subprocess.run(
        [
            sys.executable,
            "-I",
            READER,
            "decrypt",
            backup,
            "--passphrase",
            PASSPHRASE if tampered else "wrong",
        ],
        env={"OIB_PASSPHRASE": PASSPHRASE},
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 1
    assert result.stdout == ""
    assert "incorrect passphrase or corrupted backup" in result.stderr


def test_reader_versions(real_export):
    _, payload = real_export
    decrypt = runpy.run_path(str(READER))["decrypt_backup"]
    legacy = {**payload, "schema_version": 3}
    assert decrypt(encrypt_backup_data(legacy, PASSPHRASE), PASSPHRASE) == legacy
    future = {**payload, "schema_version": 5}
    with pytest.raises(ValueError, match="Unsupported backup schema version: 5"):
        decrypt(encrypt_backup_data(future, PASSPHRASE), PASSPHRASE)
    with pytest.raises(ValueError, match="Unsupported .oib container version"):
        decrypt(b"OIB_ENC_V2:" + encrypt_backup_data(payload, PASSPHRASE)[11:], PASSPHRASE)
