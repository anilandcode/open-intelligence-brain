"""Server-wide actions need the deployment operator, not a workspace role.

Vault keys and the broker's shared app credentials serve every workspace on the
deployment. An owner of one workspace must not read another workspace's vault
counts, rotate every workspace's secrets, or replace the app other workspaces
link through.
"""

from __future__ import annotations

import base64
import os
from typing import Any

import pytest

from brain import connections_api
from brain.access import WorkspaceAccess, is_deployment_operator
from brain.config import get_settings
from brain.database import SessionLocal
from brain.models import DEFAULT_WORKSPACE_ID, Workspace
from brain.plugins import vault
from brain.plugins.models import PluginConnection
from brain.plugins.vault import TokenBundle

OPERATOR = {"X-Brain-Token": "test-token"}
APP_PAYLOAD = {
    "toolkit_slug": "x",
    "client_id": "globex-client",
    "client_secret": "globex-secret",
    "environment": "production",
}


class FakeBridge:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def set_app_credentials(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(kwargs)
        return {"toolkit_slug": kwargs["toolkit_slug"], "client_id": kwargs["client_id"]}


@pytest.fixture
def vault_key(monkeypatch):
    settings = get_settings()
    encoded = base64.urlsafe_b64encode(os.urandom(32)).decode()
    monkeypatch.setattr(settings, "vault_key", "")
    monkeypatch.setattr(settings, "vault_keys", f"active:{encoded}")
    monkeypatch.setattr(settings, "vault_oci_key_ocid", "")
    monkeypatch.setattr(settings, "vault_oci_crypto_endpoint", "")


def _store_secret(workspace_id: str, connection_id: str) -> None:
    with SessionLocal() as db:
        connection = PluginConnection(
            id=connection_id,
            workspace_id=workspace_id,
            user_id="user:owner",
            plugin_id="google",
            alias=connection_id,
            status="active",
            scopes="[]",
        )
        db.add(connection)
        db.flush()
        vault.store(db, connection, TokenBundle(f"{connection_id}-token"))
        db.commit()


def _globex_owner(client) -> dict[str, str]:
    created = client.post(
        "/api/v1/workspaces", headers=OPERATOR, json={"slug": "globex", "name": "Globex"}
    )
    assert created.status_code == 201, created.text
    minted = client.post(
        "/api/v1/workspaces/globex/tokens",
        headers={**OPERATOR, "X-Brain-Workspace": "globex"},
        json={"name": "Globex owner", "role": "owner"},
    )
    assert minted.status_code == 201, minted.text
    return {"X-Brain-Token": minted.json()["principal"]}


def _entry_total(status: dict) -> int:
    return sum(status["entries_by_kid"].values())


def test_other_workspace_owner_cannot_act_on_the_whole_deployment(client, vault_key, monkeypatch):
    globex = _globex_owner(client)
    with SessionLocal() as db:
        globex_id = db.query(Workspace).filter_by(slug="globex").one().id
    _store_secret(DEFAULT_WORKSPACE_ID, "con_acme")
    _store_secret(globex_id, "con_globex")
    fake = FakeBridge()
    monkeypatch.setattr(connections_api, "get_bridge", lambda: fake)

    status = client.get("/api/v1/admin/vault/status", headers=globex)
    assert status.status_code == 200, status.text
    assert _entry_total(status.json()) == 1
    assert client.post("/api/v1/admin/vault/rotate", headers=globex).status_code == 403
    denied = client.put("/api/v1/connections/app-credentials", headers=globex, json=APP_PAYLOAD)
    assert denied.status_code == 403
    assert fake.calls == []

    # The bootstrap token now reaches both workspaces, so it names one.
    operator = {**OPERATOR, "X-Brain-Workspace": "default"}
    full = client.get("/api/v1/admin/vault/status", headers=operator)
    assert full.status_code == 200
    assert _entry_total(full.json()) == 2
    assert client.post("/api/v1/admin/vault/rotate", headers=operator).status_code == 200
    saved = client.put("/api/v1/connections/app-credentials", headers=operator, json=APP_PAYLOAD)
    assert saved.status_code == 200, saved.text
    assert len(fake.calls) == 1


def test_owner_key_in_the_bootstrap_workspace_is_not_the_operator(client, vault_key):
    minted = client.post(
        "/api/v1/workspaces/default/tokens", headers=OPERATOR, json={"role": "owner"}
    )
    assert minted.status_code == 201, minted.text
    owner_key = {"X-Brain-Token": minted.json()["principal"]}
    assert client.post("/api/v1/admin/vault/rotate", headers=owner_key).status_code == 403


def _access(**overrides: Any) -> WorkspaceAccess:
    values: dict[str, Any] = {
        "workspace": Workspace(id="ws_x", slug="x", name="X"),
        "principal": "test-token",
        "role": "owner",
        "grant_id": "wsg_1",
    }
    values.update(overrides)
    return WorkspaceAccess(**values)


def test_operator_is_the_bootstrap_token_or_a_listed_person(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "operator_user_ids", " usr_ops , usr_other ")

    assert is_deployment_operator(_access())
    assert not is_deployment_operator(_access(principal="another-legacy-token"))
    assert not is_deployment_operator(_access(role="admin"))
    assert not is_deployment_operator(_access(grant_id=None))
    assert not is_deployment_operator(_access(credential_id="key_1", grant_id=None))
    assert is_deployment_operator(
        _access(actor_kind="user", actor_id="usr_ops", principal="usr_ops", grant_id=None)
    )
    assert not is_deployment_operator(
        _access(actor_kind="user", actor_id="usr_owner", principal="usr_owner", grant_id=None)
    )
