"""Workspace-owned OAuth clients never expose their stored client secret."""

from __future__ import annotations

import base64
import json
import os
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from brain.access import ensure_default_workspace
from brain.config import get_settings
from brain.database import SessionLocal
from brain.models import DEFAULT_WORKSPACE_ID, AuditEvent, User, Workspace, WorkspaceMember, new_id
from brain.plugins import runtime, vault
from brain.plugins.models import PluginConnection, PluginOAuthApp
from brain.plugins.registry import manifest_for
from brain.plugins.vault import TokenBundle
from brain.sessions import create_session

OWNER = {"X-Brain-Token": "test-token"}


def _human_session(role: str = "owner") -> tuple[str, dict[str, str]]:
    with SessionLocal() as db:
        workspace = ensure_default_workspace(db)
        user = User(
            id=new_id("usr"),
            provider="test",
            provider_subject=new_id("subject"),
            display_name=f"Test {role}",
        )
        db.add(user)
        db.flush()
        db.add(
            WorkspaceMember(
                id=new_id("wm"),
                workspace_id=workspace.id,
                user_id=user.id,
                role=role,
            )
        )
        raw, _ = create_session(db, user)
        db.commit()
        return user.id, {"X-Brain-Session": raw}


def _set_key(monkeypatch, *, kid: str = "oauth-test", key: bytes | None = None) -> bytes:
    key = key or os.urandom(32)
    settings = get_settings()
    monkeypatch.setattr(settings, "vault_key", "")
    monkeypatch.setattr(
        settings,
        "vault_keys",
        f"{kid}:{base64.urlsafe_b64encode(key).decode()}",
    )
    monkeypatch.setattr(settings, "vault_oci_key_ocid", "")
    monkeypatch.setattr(settings, "vault_oci_crypto_endpoint", "")
    monkeypatch.setattr(settings, "vault_key_file", "")
    return key


def test_oauth_app_api_is_person_admin_only_and_returns_setup_without_secret(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "plugin_oauth_clients", "")
    _, member_headers = _human_session("member")
    _, owner_headers = _human_session()

    assert "X-Brain-Session" in owner_headers
    assert "X-Brain-Token" in OWNER
    assert client.get("/api/v1/plugins/google/oauth-app", headers=OWNER).status_code == 403
    assert client.get("/api/v1/plugins/google/oauth-app", headers=member_headers).status_code == 403

    response = client.get("/api/v1/plugins/google/oauth-app", headers=owner_headers)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["source"] == "none"
    assert body["client_id"] is None
    assert body["has_secret"] is False
    assert body["redirect_uri"].endswith("/api/v1/plugins/google/oauth/callback")
    assert "https://www.googleapis.com/auth/gmail.send" in body["scopes"]
    assert "Audience to In production" in " ".join(body["setup"]["steps"])
    assert {
        "Gmail API",
        "Google Drive API",
        "Google Calendar API",
        "Google Docs API",
        "Google Sheets API",
        "Google Slides API",
        "People API",
        "Tasks API",
    } == set(body["setup"]["apis"])


def test_oauth_app_secret_is_write_only_and_client_change_marks_connections(
    client, monkeypatch, caplog
):
    _set_key(monkeypatch)
    user_id, owner_headers = _human_session()
    secret = "never-echo-this-oauth-secret"
    first = client.put(
        "/api/v1/plugins/google/oauth-app",
        headers=owner_headers,
        json={"client_id": "google-client-one", "client_secret": secret},
    )
    assert first.status_code == 200, first.text
    assert secret not in first.text
    assert first.json()["source"] == "console"
    assert first.json()["client_id"] == "google-client-one"
    assert first.json()["has_secret"] is True

    with SessionLocal() as db:
        workspace = db.get(Workspace, DEFAULT_WORKSPACE_ID)
        connection = PluginConnection(
            id=new_id("con"),
            workspace_id=workspace.id,
            user_id=f"user:{user_id}",
            plugin_id="google",
            alias="default",
            status="active",
            scopes="[]",
        )
        db.add(connection)
        db.commit()

    missing_secret = client.put(
        "/api/v1/plugins/google/oauth-app",
        headers=owner_headers,
        json={"client_id": "google-client-two"},
    )
    assert missing_secret.status_code == 422
    assert secret not in missing_secret.text

    second_secret = "second-write-only-secret"
    second = client.put(
        "/api/v1/plugins/google/oauth-app",
        headers=owner_headers,
        json={"client_id": "google-client-two", "client_secret": second_secret},
    )
    assert second.status_code == 200, second.text
    assert secret not in second.text
    assert second_secret not in second.text
    with SessionLocal() as db:
        app = db.scalar(select(PluginOAuthApp).where(PluginOAuthApp.plugin_id == "google"))
        connection = db.scalar(
            select(PluginConnection).where(PluginConnection.plugin_id == "google")
        )
        events = db.scalars(
            select(AuditEvent).where(AuditEvent.action == "plugin_oauth_app.updated")
        ).all()
        assert app is not None
        assert second_secret not in app.secret_ciphertext
        assert connection.status == "needs_reconnect"
        assert events
        assert all(secret not in event.detail for event in events)
        assert all(second_secret not in event.detail for event in events)
    assert secret not in caplog.text
    assert second_secret not in caplog.text


def test_oauth_app_rejects_oversized_secret_without_echoing_it(client, monkeypatch):
    _set_key(monkeypatch)
    _, owner_headers = _human_session()
    secret = "s" * 8193
    response = client.put(
        "/api/v1/plugins/google/oauth-app",
        headers=owner_headers,
        json={"client_id": "bounded-client", "client_secret": secret},
    )
    assert response.status_code == 422
    assert secret not in response.text


def test_oauth_app_uses_console_client_before_server_fallback(client, monkeypatch):
    _set_key(monkeypatch)
    settings = get_settings()
    monkeypatch.setattr(
        settings,
        "plugin_oauth_clients",
        json.dumps(
            {
                "google": {
                    "client_id": "server-client",
                    "client_secret": "server-secret",
                }
            }
        ),
    )
    _, owner_headers = _human_session()
    server = client.get("/api/v1/plugins/google/oauth-app", headers=owner_headers)
    assert server.status_code == 200, server.text
    assert server.json()["source"] == "server"
    assert server.json()["has_secret"] is True

    response = client.put(
        "/api/v1/plugins/google/oauth-app",
        headers=owner_headers,
        json={"client_id": "console-client", "client_secret": "console-secret"},
    )
    assert response.status_code == 200, response.text
    with SessionLocal() as db:
        resolved = runtime.oauth_client(db, DEFAULT_WORKSPACE_ID, "google")
    assert resolved == {"client_id": "console-client", "client_secret": "console-secret"}


def test_oauth_app_delete_removes_console_config_without_auditing_secret(client, monkeypatch):
    _set_key(monkeypatch)
    _, owner_headers = _human_session()
    secret = "delete-me-only-in-the-vault"
    created = client.put(
        "/api/v1/plugins/google/oauth-app",
        headers=owner_headers,
        json={"client_id": "delete-client", "client_secret": secret},
    )
    assert created.status_code == 200

    deleted = client.delete("/api/v1/plugins/google/oauth-app", headers=owner_headers)
    assert deleted.status_code == 204
    assert secret not in deleted.text
    with SessionLocal() as db:
        assert db.scalar(select(PluginOAuthApp).where(PluginOAuthApp.plugin_id == "google")) is None
        event = db.scalar(select(AuditEvent).where(AuditEvent.action == "plugin_oauth_app.deleted"))
        assert event is not None
        assert secret not in event.detail


def test_oauth_app_secret_aad_binds_workspace_and_plugin(client, monkeypatch):
    _set_key(monkeypatch)
    with SessionLocal() as db:
        workspace = ensure_default_workspace(db)
        ciphertext, nonce, wrapped_dek, kid, fmt = vault.seal_secret(
            "bound-secret",
            record_id="google",
            workspace_id=workspace.id,
        )
        with pytest.raises(vault.CredentialUnavailable, match="secret_unreadable"):
            vault.open_secret(
                ciphertext,
                nonce,
                record_id="google",
                workspace_id="another-workspace",
                wrapped_dek=wrapped_dek,
                kek_id=kid,
                format=fmt,
            )
        with pytest.raises(vault.CredentialUnavailable, match="secret_unreadable"):
            vault.open_secret(
                ciphertext,
                nonce,
                record_id="drive",
                workspace_id=workspace.id,
                wrapped_dek=wrapped_dek,
                kek_id=kid,
                format=fmt,
            )


def test_console_oauth_clients_are_isolated_by_workspace(client, monkeypatch):
    _set_key(monkeypatch)
    with SessionLocal() as db:
        first = ensure_default_workspace(db)
        second = Workspace(
            id=new_id("ws"),
            slug="oauth-app-second",
            name="OAuth app second workspace",
        )
        db.add(second)
        db.flush()
        for workspace, suffix in ((first, "first"), (second, "second")):
            ciphertext, nonce, wrapped_dek, kid, fmt = vault.seal_secret(
                f"{suffix}-secret",
                record_id="google",
                workspace_id=workspace.id,
            )
            db.add(
                PluginOAuthApp(
                    id=new_id("poa"),
                    workspace_id=workspace.id,
                    plugin_id="google",
                    client_id=f"{suffix}-client",
                    secret_ciphertext=ciphertext,
                    secret_nonce=nonce,
                    secret_wrapped_dek=wrapped_dek,
                    secret_kek_id=kid,
                    secret_format=fmt,
                )
            )
        db.commit()
        assert runtime.oauth_client(db, first.id, "google") == {
            "client_id": "first-client",
            "client_secret": "first-secret",
        }
        assert runtime.oauth_client(db, second.id, "google") == {
            "client_id": "second-client",
            "client_secret": "second-secret",
        }


def test_worker_refresh_uses_workspace_console_client_and_secret(client, monkeypatch):
    _set_key(monkeypatch)
    with SessionLocal() as db:
        workspace = ensure_default_workspace(db)
        ciphertext, nonce, wrapped_dek, kid, fmt = vault.seal_secret(
            "workspace-secret",
            record_id="google",
            workspace_id=workspace.id,
        )
        db.add(
            PluginOAuthApp(
                id=new_id("poa"),
                workspace_id=workspace.id,
                plugin_id="google",
                client_id="workspace-client",
                secret_ciphertext=ciphertext,
                secret_nonce=nonce,
                secret_wrapped_dek=wrapped_dek,
                secret_kek_id=kid,
                secret_format=fmt,
            )
        )
        manifest = manifest_for(db, workspace.id, "google")
        assert manifest is not None

        sent = {}

        def fake_post(url, *, data, timeout):
            sent.update(data)
            return SimpleNamespace(
                status_code=200,
                json=lambda: {"access_token": "fresh-access", "expires_in": 3600},
            )

        monkeypatch.setattr(runtime.httpx, "post", fake_post)
        refresher = runtime.oauth_refresher(db, workspace.id, manifest)
        assert refresher is not None
        result = refresher(TokenBundle("old-access", "refresh-token"))
        assert result.access_token == "fresh-access"
        assert sent["client_id"] == "workspace-client"
        assert sent["client_secret"] == "workspace-secret"


def test_oauth_app_secret_is_included_in_vault_rotation_and_status(client, monkeypatch):
    key_old = os.urandom(32)
    key_new = os.urandom(32)
    settings = get_settings()
    _set_key(monkeypatch, kid="old", key=key_old)
    with SessionLocal() as db:
        workspace = ensure_default_workspace(db)
        ciphertext, nonce, wrapped_dek, kid, fmt = vault.seal_secret(
            "rotation-secret",
            record_id="google",
            workspace_id=workspace.id,
        )
        row = PluginOAuthApp(
            id=new_id("poa"),
            workspace_id=workspace.id,
            plugin_id="google",
            client_id="rotation-client",
            secret_ciphertext=ciphertext,
            secret_nonce=nonce,
            secret_wrapped_dek=wrapped_dek,
            secret_kek_id=kid,
            secret_format=fmt,
        )
        db.add(row)
        db.commit()

        monkeypatch.setattr(settings, "vault_key", "")
        monkeypatch.setattr(
            settings,
            "vault_keys",
            "new:"
            + base64.urlsafe_b64encode(key_new).decode()
            + ",old:"
            + base64.urlsafe_b64encode(key_old).decode(),
        )
        counts = vault.rewrap_all(db, batch=1)
        assert counts["plugin_oauth_secrets"] == 1
        assert counts["rotated"] == 1
        status = vault.key_status(db)
        assert status["entries_by_kid"] == {"new": 1}

        monkeypatch.setattr(
            settings, "vault_keys", "new:" + base64.urlsafe_b64encode(key_new).decode()
        )
        assert runtime.oauth_client(db, workspace.id, "google") == {
            "client_id": "rotation-client",
            "client_secret": "rotation-secret",
        }
