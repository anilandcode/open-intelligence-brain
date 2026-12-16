import argparse

from openbrain import Brain
from openbrain import cli as openbrain_cli


def _recording_brain(calls: list) -> Brain:
    brain = Brain.__new__(Brain)
    brain._request = lambda method, path, data=None, **_: calls.append((method, path, data)) or {}
    return brain


def test_export_backup_uses_get_only_without_a_passphrase():
    calls: list = []
    brain = _recording_brain(calls)

    brain.export_backup()
    brain.export_backup("")
    brain.export_backup("x")

    assert calls == [
        ("GET", "/api/v1/export", None),
        ("POST", "/api/v1/export", {"passphrase": ""}),
        ("POST", "/api/v1/export", {"passphrase": "x"}),
    ]


def test_cli_export_refuses_an_empty_passphrase(tmp_path, monkeypatch, capsys):
    calls: list = []
    monkeypatch.setattr(openbrain_cli, "get_client", lambda args: _recording_brain(calls))
    out = tmp_path / "backup.oib"

    code = openbrain_cli.cmd_export(argparse.Namespace(passphrase="", output=str(out)))

    assert code == 1
    assert calls == []
    assert not out.exists()
    assert "passphrase is empty" in capsys.readouterr().err
