"""Plugin foundation: registry, opt-in enablement, the token vault and registered tools."""

from __future__ import annotations

import base64
import json
import os
import threading
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError
from sqlalchemy import select

import brain.connectors as connectors
from brain.access import ensure_default_workspace, grant_workspace
from brain.config import Settings, get_settings
from brain.connections import StagedAction
from brain.database import SessionLocal
from brain.models import (
    DEFAULT_WORKSPACE_ID,
    AuditEvent,
    Knowledge,
    Proposal,
    SourceVersion,
    Workspace,
)
from brain.plugins import vault
from brain.plugins.manifest import PluginManifest
from brain.plugins.models import Plugin, PluginConnection, PluginTool, VaultEntry
from brain.plugins.registry import backfill_enablement, load_manifests, sync_tools

OWNER = {"X-Brain-Token": "test-token"}
MEMBER = {"X-Brain-Token": "member-token"}
OTHER_ADMIN = {"X-Brain-Token": "admin-token"}
TOKEN = "ya29.secret-provider-token-value"
LONG = "The deploy freeze starts every Friday at noon and lasts until Monday morning. " * 3


def _key() -> str:
    return base64.urlsafe_b64encode(os.urandom(32)).decode()


@pytest.fixture
def vault_key(monkeypatch):
    monkeypatch.setattr(get_settings(), "vault_key", _key())


@pytest.fixture
def people(client):
    with SessionLocal() as db:
        workspace = db.get(Workspace, DEFAULT_WORKSPACE_ID)
        grant_workspace(db, workspace, "member-token", role="member")
        grant_workspace(db, workspace, "admin-token", role="admin")
        db.commit()


def _enable(client, plugin_id, services, headers=OWNER):
    return client.patch(
        f"/api/v1/plugins/{plugin_id}",
        headers=headers,
        json={"enabled": True, "services": services},
    )


def _fake_drive(monkeypatch, seen=None):
    def fake_get(url, token, *, params=None, headers=None):
        if seen is not None:
            seen.append(token)

        class Response:
            status_code = 200
            text = LONG

            def json(self):
                return {"name": "Deploy policy", "mimeType": "text/plain"}

        return Response()

    monkeypatch.setattr(connectors, "_http_get", fake_get)


class TestManifests:
    def test_every_shipped_manifest_loads_and_registers(self, client):
        manifests = load_manifests()
        assert {"google-drive", "notion", "onedrive", "github", "slack", "x", "linkedin"} <= set(
            manifests
        )
        with SessionLocal() as db:
            tools = {row.name: row.risk for row in db.scalars(select(PluginTool))}
        assert tools["GOOGLE_DRIVE_FETCH_DOCUMENT"] == "read"
        assert tools["X_CREATE_POST"] == "external-send"
        assert tools["X_DELETE_POST"] == "destructive"

    def test_a_read_handler_cannot_be_declared_as_a_write(self):
        manifest = json.loads(load_manifests()["github"].model_dump_json())
        manifest["tools"][0]["risk"] = "write"
        with pytest.raises(ValidationError):
            PluginManifest.model_validate(manifest)

    def test_unknown_fields_and_services_are_rejected(self):
        manifest = json.loads(load_manifests()["github"].model_dump_json())
        with pytest.raises(ValidationError):
            PluginManifest.model_validate({**manifest, "run": "rm -rf /"})
        manifest["tools"][0]["service"] = "nowhere"
        with pytest.raises(ValidationError):
            PluginManifest.model_validate(manifest)

    def test_registry_drops_tools_no_manifest_declares(self, client):
        with SessionLocal() as db:
            db.add(
                PluginTool(
                    name="GONE_TOOL",
                    plugin_id="gone",
                    service="x",
                    risk="write",
                    handler="bridge.call_tool",
                )
            )
            db.commit()
            sync_tools(db)
            db.commit()
            assert db.get(PluginTool, "GONE_TOOL") is None


class TestEnablement:
    def test_plugins_are_off_by_default(self, client):
        plugins = client.get("/api/v1/plugins", headers=OWNER).json()
        assert plugins and all(not p["enabled"] for p in plugins)
        assert all(not s["enabled"] for p in plugins for s in p["services"])

    def test_disabled_content_plugin_refuses_ingest(self, client, monkeypatch):
        _fake_drive(monkeypatch)
        response = client.post(
            "/api/v1/connectors/google-drive/ingest",
            headers=OWNER,
            json={"document_id": "doc", "access_token": TOKEN},
        )
        assert response.status_code == 409
        assert response.json()["detail"] == "plugin_not_enabled"

    def test_each_service_is_switched_separately(self, client):
        assert _enable(client, "google-drive", []).status_code == 200
        response = client.post(
            "/api/v1/connectors/google-drive/ingest",
            headers=OWNER,
            json={"document_id": "doc", "access_token": TOKEN},
        )
        assert response.status_code == 409

    def test_only_owner_or_admin_changes_plugins(self, client, people):
        assert _enable(client, "github", ["repositories"], MEMBER).status_code == 403
        assert _enable(client, "github", ["repositories"], OTHER_ADMIN).status_code == 200
        assert _enable(client, "github", ["nope"]).status_code == 422

    def test_backfill_keeps_existing_users_working(self, client):
        with SessionLocal() as db:
            db.add(
                StagedAction(
                    id="sta_old",
                    workspace_id=DEFAULT_WORKSPACE_ID,
                    tool_name="X_CREATE_POST",
                    account_alias="me",
                    payload_json="{}",
                    status="EXECUTED",
                )
            )
            db.commit()
            assert backfill_enablement(db) == [f"{DEFAULT_WORKSPACE_ID}:x"]
            db.commit()
            row = db.scalar(select(Plugin).where(Plugin.plugin_id == "x"))
            assert row.enabled and json.loads(row.services) == ["posts"]
            assert backfill_enablement(db) == []


class TestVault:
    def test_saved_token_is_encrypted_and_never_returned(self, client, vault_key):
        _enable(client, "google-drive", ["drive"])
        response = client.post(
            "/api/v1/plugins/google-drive/connections",
            headers=OWNER,
            json={"alias": "work", "access_token": TOKEN, "refresh_token": "1//refresh-secret"},
        )
        assert response.status_code == 201, response.text
        assert TOKEN not in response.text and "refresh-secret" not in response.text
        assert response.json()["credential_state"] == "stored"
        listed = client.get("/api/v1/plugins/google-drive/connections", headers=OWNER)
        assert TOKEN not in listed.text
        with SessionLocal() as db:
            entry = db.scalar(select(VaultEntry))
            assert TOKEN not in entry.ciphertext and "refresh-secret" not in entry.ciphertext
            audits = " ".join(a.detail for a in db.scalars(select(AuditEvent)))
            assert TOKEN not in audits

    def test_no_vault_key_means_no_stored_connections(self, client, monkeypatch):
        monkeypatch.setattr(get_settings(), "vault_key", "")
        _enable(client, "google-drive", ["drive"])
        response = client.post(
            "/api/v1/plugins/google-drive/connections",
            headers=OWNER,
            json={"access_token": TOKEN},
        )
        assert response.status_code == 503

    def test_ciphertext_is_bound_to_its_owner(self, client, vault_key):
        with SessionLocal() as db:
            mine = PluginConnection(
                id="con_a",
                workspace_id=DEFAULT_WORKSPACE_ID,
                user_id="user:a",
                plugin_id="github",
                alias="a",
            )
            theirs = PluginConnection(
                id="con_b",
                workspace_id=DEFAULT_WORKSPACE_ID,
                user_id="user:b",
                plugin_id="github",
                alias="b",
            )
            db.add_all([mine, theirs])
            db.flush()
            vault.store(db, mine, vault.TokenBundle(TOKEN))
            vault.store(db, theirs, vault.TokenBundle("other"))
            db.commit()
            db.get(VaultEntry, "con_b").ciphertext = db.get(VaultEntry, "con_a").ciphertext
            db.commit()
            with pytest.raises(vault.CredentialUnavailable):
                vault.access_token(db, theirs)
            assert vault.access_token(db, mine) == TOKEN

    def test_a_rotated_key_does_not_decrypt_old_entries(self, client, vault_key, monkeypatch):
        with SessionLocal() as db:
            row = PluginConnection(
                id="con_a",
                workspace_id=DEFAULT_WORKSPACE_ID,
                user_id="user:a",
                plugin_id="github",
                alias="a",
            )
            db.add(row)
            db.flush()
            vault.store(db, row, vault.TokenBundle(TOKEN))
            db.commit()
            monkeypatch.setattr(get_settings(), "vault_key", _key())
            with pytest.raises(vault.CredentialUnavailable):
                vault.access_token(db, row)

    def test_expired_token_refreshes_server_side_once(self, client, vault_key):
        now = datetime.now(UTC)
        calls: list[str] = []

        def refresher(bundle):
            calls.append(bundle.refresh_token)
            return vault.TokenBundle("fresh-token", "", now + timedelta(hours=1))

        with SessionLocal() as db:
            row = PluginConnection(
                id="con_a",
                workspace_id=DEFAULT_WORKSPACE_ID,
                user_id="user:a",
                plugin_id="github",
                alias="a",
            )
            db.add(row)
            db.flush()
            vault.store(db, row, vault.TokenBundle(TOKEN, "1//refresh", now - timedelta(minutes=1)))
            db.commit()
            assert vault.access_token(db, row, refresher=refresher) == "fresh-token"
            assert vault.access_token(db, row, refresher=refresher) == "fresh-token"
            assert calls == ["1//refresh"]
            entry = db.get(VaultEntry, "con_a")
            assert entry.version == 2
            # The refresh token survives a refresh response that omits it.
            assert vault._open(row, entry).refresh_token == "1//refresh"

    def test_concurrent_refresh_keeps_one_winner(self, client, vault_key):
        now = datetime.now(UTC)
        with SessionLocal() as db:
            row = PluginConnection(
                id="con_a",
                workspace_id=DEFAULT_WORKSPACE_ID,
                user_id="user:a",
                plugin_id="github",
                alias="a",
            )
            db.add(row)
            db.flush()
            vault.store(db, row, vault.TokenBundle(TOKEN, "r", now - timedelta(minutes=1)))
            db.commit()
        barrier = threading.Barrier(2)
        results: list[str] = []

        def run(token: str) -> None:
            def refresher(bundle):
                barrier.wait(timeout=5)
                return vault.TokenBundle(token, "r", now + timedelta(hours=1))

            with SessionLocal() as db:
                results.append(
                    vault.access_token(db, db.get(PluginConnection, "con_a"), refresher=refresher)
                )

        threads = [threading.Thread(target=run, args=(t,)) for t in ("one", "two")]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert len(results) == 2 and results[0] == results[1]
        with SessionLocal() as db:
            assert db.get(VaultEntry, "con_a").version == 2

    def test_expired_without_refresh_is_unavailable(self, client, vault_key):
        with SessionLocal() as db:
            row = PluginConnection(
                id="con_a",
                workspace_id=DEFAULT_WORKSPACE_ID,
                user_id="user:a",
                plugin_id="github",
                alias="a",
            )
            db.add(row)
            db.flush()
            vault.store(
                db, row, vault.TokenBundle(TOKEN, "", datetime.now(UTC) - timedelta(hours=1))
            )
            db.commit()
            with pytest.raises(vault.CredentialUnavailable):
                vault.access_token(db, row)

    def test_token_bundle_repr_hides_the_token(self):
        assert TOKEN not in repr(vault.TokenBundle(TOKEN, "refresh"))


class TestConnections:
    def test_connection_ingest_creates_a_source_version_and_proposals_only(
        self, client, vault_key, monkeypatch
    ):
        seen: list[str] = []
        _fake_drive(monkeypatch, seen)
        _enable(client, "google-drive", ["drive"])
        connection = client.post(
            "/api/v1/plugins/google-drive/connections",
            headers=OWNER,
            json={"access_token": TOKEN},
        ).json()
        response = client.post(
            "/api/v1/connectors/google-drive/ingest",
            headers=OWNER,
            json={"document_id": "doc", "connection_id": connection["id"]},
        )
        assert response.status_code == 201, response.text
        assert seen and set(seen) == {TOKEN}
        assert TOKEN not in response.text
        with SessionLocal() as db:
            assert db.scalars(select(SourceVersion)).all()
            assert db.scalars(select(Proposal)).all()
            assert db.scalars(select(Knowledge)).all() == []

    def test_connections_are_private_to_their_owner(self, client, vault_key, people, monkeypatch):
        _fake_drive(monkeypatch)
        _enable(client, "google-drive", ["drive"])
        connection = client.post(
            "/api/v1/plugins/google-drive/connections",
            headers=OWNER,
            json={"access_token": TOKEN},
        ).json()
        assert client.get("/api/v1/plugins/google-drive/connections", headers=MEMBER).json() == []
        response = client.post(
            "/api/v1/connectors/google-drive/ingest",
            headers=MEMBER,
            json={"document_id": "doc", "connection_id": connection["id"]},
        )
        assert response.status_code == 404
        revoke = client.delete(
            f"/api/v1/plugins/google-drive/connections/{connection['id']}", headers=OTHER_ADMIN
        )
        assert revoke.status_code == 404

    def test_revoking_forgets_the_token(self, client, vault_key):
        _enable(client, "google-drive", ["drive"])
        connection = client.post(
            "/api/v1/plugins/google-drive/connections",
            headers=OWNER,
            json={"access_token": TOKEN},
        ).json()
        url = f"/api/v1/plugins/google-drive/connections/{connection['id']}"
        assert client.delete(url, headers=OWNER).status_code == 204
        with SessionLocal() as db:
            assert db.scalars(select(VaultEntry)).all() == []
        listed = client.get("/api/v1/plugins/google-drive/connections", headers=OWNER).json()
        assert listed[0]["status"] == "revoked" and listed[0]["credential_state"] == "none"

    def test_ingest_needs_exactly_one_credential(self, client):
        _enable(client, "google-drive", ["drive"])
        both = {"document_id": "d", "access_token": TOKEN, "connection_id": "con_x"}
        neither = {"document_id": "d"}
        for body in (both, neither):
            response = client.post(
                "/api/v1/connectors/google-drive/ingest", headers=OWNER, json=body
            )
            assert response.status_code == 422

    def test_bridge_plugins_do_not_take_vault_tokens(self, client, vault_key):
        _enable(client, "x", ["posts"])
        response = client.post(
            "/api/v1/plugins/x/connections", headers=OWNER, json={"access_token": TOKEN}
        )
        assert response.status_code == 400


class FakeBridge:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def call_tool(self, **kwargs):
        self.calls.append(json.dumps(kwargs, sort_keys=True))
        return {
            "result": {
                "content": [{"type": "text", "text": '{"data": {"id": "urn:li:share:1"}}'}],
                "isError": False,
            }
        }


@pytest.fixture
def bridge(monkeypatch):
    import brain.connections_api as connections_api

    fake = FakeBridge()
    monkeypatch.setattr(connections_api, "get_bridge", lambda: fake)
    return fake


@pytest.fixture
def owner_key(client):
    # Bridge accounts belong to a hashed key or a person, never a legacy grant.
    minted = client.post("/api/v1/workspaces/default/tokens", headers=OWNER, json={"role": "admin"})
    assert minted.status_code == 201, minted.text
    return {"X-Brain-Token": minted.json()["principal"]}


def _stage(client, tool="X_CREATE_POST", payload=None, headers=OWNER):
    return client.post(
        "/api/v1/staged-actions",
        headers=headers,
        json={"tool_name": tool, "account_alias": "me", "payload": payload or {"text": "hi"}},
    )


class TestStagedTools:
    def test_unregistered_tool_is_refused(self, client, bridge):
        assert _stage(client, "SHELL_EXEC").status_code == 400

    def test_disabled_plugin_cannot_stage(self, client, bridge):
        response = _stage(client)
        assert response.status_code == 409
        assert response.json()["detail"] == "plugin_not_enabled"

    def test_read_tools_are_not_staged(self, client, bridge):
        _enable(client, "github", ["repositories"])
        assert _stage(client, "GITHUB_FETCH_DOCUMENT").status_code == 400

    def test_staged_action_records_registry_risk_and_digest(self, client, bridge):
        _enable(client, "x", ["posts"])
        body = _stage(client, "X_DELETE_POST", {"post_id": "1"}).json()
        assert body["risk"] == "destructive" and body["plugin_id"] == "x"
        assert len(body["payload_sha256"]) == 64

    def test_member_cannot_approve_external_send(self, client, bridge, people, owner_key):
        _enable(client, "x", ["posts"])
        action = _stage(client, headers=MEMBER).json()
        response = client.post(f"/api/v1/staged-actions/{action['id']}/approve", headers=MEMBER)
        assert response.status_code == 403
        assert bridge.calls == []
        approved = client.post(f"/api/v1/staged-actions/{action['id']}/approve", headers=owner_key)
        assert approved.json()["status"] == "EXECUTED"
        assert len(bridge.calls) == 1 and "X_CREATE_POST" in bridge.calls[0]

    def test_approval_naming_another_payload_is_refused(self, client, bridge, owner_key):
        _enable(client, "x", ["posts"])
        action = _stage(client).json()
        response = client.post(
            f"/api/v1/staged-actions/{action['id']}/approve",
            headers=owner_key,
            json={"payload_sha256": "0" * 64},
        )
        assert response.status_code == 409 and bridge.calls == []
        ok = client.post(
            f"/api/v1/staged-actions/{action['id']}/approve",
            headers=owner_key,
            json={"payload_sha256": action["payload_sha256"]},
        )
        assert ok.json()["status"] == "EXECUTED"

    def test_switching_a_plugin_off_blocks_pending_approvals(self, client, bridge):
        _enable(client, "x", ["posts"])
        action = _stage(client).json()
        client.patch("/api/v1/plugins/x", headers=OWNER, json={"enabled": False})
        response = client.post(f"/api/v1/staged-actions/{action['id']}/approve", headers=OWNER)
        assert response.status_code == 409 and bridge.calls == []


def test_production_rejects_a_malformed_vault_key():
    with pytest.raises(ValidationError, match="vault key"):
        Settings(env="production", owner_token="x" * 40, vault_key="short")


def _multi_manifest() -> PluginManifest:
    return PluginManifest.model_validate(
        {
            "id": "multi",
            "name": "Multi",
            "version": "1.0.0",
            "description": "Two services.",
            "auth": {"type": "bridge"},
            "services": [{"id": "alpha", "name": "Alpha"}, {"id": "beta", "name": "Beta"}],
            "tools": [
                {
                    "name": "MULTI_ALPHA",
                    "description": "Alpha write.",
                    "risk": "write",
                    "service": "alpha",
                    "handler": "bridge.call_tool",
                },
                {
                    "name": "MULTI_BETA",
                    "description": "Beta write.",
                    "risk": "write",
                    "service": "beta",
                    "handler": "bridge.call_tool",
                },
            ],
        }
    )


def test_backfill_enables_every_service_already_in_use(client, monkeypatch):
    import brain.plugins.registry as registry

    monkeypatch.setattr(registry, "load_manifests", lambda: {"multi": _multi_manifest()})
    with SessionLocal() as db:
        for index, tool in enumerate(("MULTI_ALPHA", "MULTI_BETA")):
            db.add(
                StagedAction(
                    id=f"sta_multi_{index}",
                    workspace_id=DEFAULT_WORKSPACE_ID,
                    tool_name=tool,
                    account_alias="me",
                    payload_json="{}",
                    status="EXECUTED",
                )
            )
        db.commit()
        assert backfill_enablement(db) == [f"{DEFAULT_WORKSPACE_ID}:multi"]
        db.commit()
        row = db.scalar(select(Plugin).where(Plugin.plugin_id == "multi"))
        assert json.loads(row.services) == ["alpha", "beta"]


def test_refresh_answer_that_is_not_json_is_transient(monkeypatch):
    import brain.plugins.runtime as runtime

    manifest = PluginManifest.model_validate(
        {
            "id": "oauthy",
            "name": "OAuthy",
            "version": "1.0.0",
            "description": "OAuth plugin.",
            "auth": {"type": "oauth2", "token_url": "https://example.test/token"},
            "services": [{"id": "files", "name": "Files"}],
        }
    )
    monkeypatch.setattr(
        get_settings(), "plugin_oauth_clients", json.dumps({"oauthy": {"client_id": "cid"}})
    )

    class NotJson:
        status_code = 200

        def json(self):
            raise ValueError("not json")

    monkeypatch.setattr(runtime.httpx, "post", lambda *args, **kwargs: NotJson())
    with SessionLocal() as db:
        workspace = ensure_default_workspace(db)
        refresher = runtime.oauth_refresher(db, workspace.id, manifest)
        assert refresher is not None
        with pytest.raises(vault.CredentialUnavailable, match="refresh_failed"):
            refresher(vault.TokenBundle(TOKEN, "1//refresh"))
