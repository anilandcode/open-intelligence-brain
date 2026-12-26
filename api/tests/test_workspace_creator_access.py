"""Creating a workspace must never turn a public identifier into a password.

A hashed key's `key_prefix` (`brn_live_<id>`) is shown in token listings and a
person's user id (`usr_<id>`) is not secret either. Neither may become a legacy
plaintext grant that `X-Brain-Token` then accepts as owner access.
"""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from brain.access import (
    AccessDenied,
    ensure_default_workspace,
    grant_workspace,
    resolve_workspace,
)
from brain.config import Settings
from brain.database import SessionLocal
from brain.identity import add_member
from brain.main import app
from brain.migrate import retire_identifier_grants
from brain.models import ApiCredential, User, Workspace, WorkspaceGrant, WorkspaceMember, new_id

OWNER = {"X-Brain-Token": "test-token"}


def _admin_key(client) -> dict:
    created = client.post(
        "/api/v1/workspaces/default/tokens",
        headers=OWNER,
        json={"name": "workspace manager", "role": "admin"},
    )
    assert created.status_code == 201, created.text
    return created.json()


def test_hashed_key_creator_prefix_is_not_an_owner_token(client):
    key = _admin_key(client)
    created = client.post(
        "/api/v1/workspaces",
        headers={"X-Brain-Token": key["principal"]},
        json={"slug": "acme-legal", "name": "Acme Legal"},
    )
    assert created.status_code == 201, created.text
    body = created.json()

    with SessionLocal() as db:
        prefix = db.get(ApiCredential, key["id"]).key_prefix
        assert prefix == "brn_live_" + key["id"].removeprefix("key_")
        assert (
            db.scalars(
                select(WorkspaceGrant).where(WorkspaceGrant.workspace_id == body["id"])
            ).all()
            == []
        )

    for headers in (
        {"X-Brain-Token": prefix},
        {"X-Brain-Token": prefix, "X-Brain-Workspace": "acme-legal"},
    ):
        assert client.get("/api/v1/overview", headers=headers).status_code == 401

    owner_token = body["owner_token"]
    assert owner_token and owner_token.startswith("brn_live_")
    reached = client.get("/api/v1/workspaces", headers={"X-Brain-Token": owner_token})
    assert reached.status_code == 200, reached.text
    assert [row["slug"] for row in reached.json()] == ["acme-legal"]
    with SessionLocal() as db:
        minted = db.scalar(select(ApiCredential).where(ApiCredential.workspace_id == body["id"]))
        assert minted is not None and minted.role == "owner"


def test_legacy_owner_token_creator_still_gets_a_grant(client):
    created = client.post(
        "/api/v1/workspaces",
        headers=OWNER,
        json={"slug": "other-co", "name": "Other Co"},
    )
    assert created.status_code == 201, created.text
    assert created.json()["owner_token"] is None
    reached = client.get("/api/v1/overview", headers={**OWNER, "X-Brain-Workspace": "other-co"})
    assert reached.status_code == 200, reached.text


@pytest.fixture
def auth_client(monkeypatch):
    import brain.config as config_module
    import brain.identity as identity_module

    claims = json.dumps({"dev-alice": {"subject": "alice", "email": "a@x.test"}})
    settings = Settings(identity_provider="local", identity_dev_claims=claims)
    monkeypatch.setattr(config_module, "get_settings", lambda: settings)
    monkeypatch.setattr(identity_module, "get_settings", lambda: settings)
    with TestClient(app) as client:
        yield client


def test_session_creator_becomes_member_and_user_id_is_not_a_token(auth_client):
    login = auth_client.post("/api/v1/auth/login", json={"credential": "dev-alice"})
    assert login.status_code == 200, login.text
    session = login.json()["session_token"]
    user_id = login.json()["user"]["id"]
    with SessionLocal() as db:
        add_member(db, ensure_default_workspace(db), db.get(User, user_id), role="admin")
        db.commit()

    created = auth_client.post(
        "/api/v1/workspaces",
        headers={"X-Brain-Session": session, "X-Brain-Workspace": "default"},
        json={"slug": "alice-co", "name": "Alice Co"},
    )
    assert created.status_code == 201, created.text
    workspace_id = created.json()["id"]

    with SessionLocal() as db:
        member = db.scalar(
            select(WorkspaceMember).where(
                WorkspaceMember.workspace_id == workspace_id,
                WorkspaceMember.user_id == user_id,
            )
        )
        assert member is not None and member.role == "owner"
        assert (
            db.scalars(
                select(WorkspaceGrant).where(WorkspaceGrant.workspace_id == workspace_id)
            ).all()
            == []
        )

    for headers in (
        {"X-Brain-Token": user_id},
        {"X-Brain-Token": user_id, "X-Brain-Workspace": "alice-co"},
    ):
        assert auth_client.get("/api/v1/overview", headers=headers).status_code == 401
    reached = auth_client.get(
        "/api/v1/overview", headers={"X-Brain-Session": session, "X-Brain-Workspace": "alice-co"}
    )
    assert reached.status_code == 200, reached.text


def test_identifier_principals_cannot_be_granted(client):
    with SessionLocal() as db:
        workspace = ensure_default_workspace(db)
        for principal in ("brn_live_abc", "usr_abc"):
            with pytest.raises(ValueError):
                grant_workspace(db, workspace, principal, role="owner")


def test_legacy_lookup_and_migration_drop_existing_identifier_grants(client):
    with SessionLocal() as db:
        workspace = ensure_default_workspace(db)
        db.add(User(id="usr_existing", provider="local", provider_subject="s"))
        for principal in ("brn_live_deadbeef", "usr_existing", "keep-me"):
            db.add(
                WorkspaceGrant(
                    id=new_id("wsg"), workspace_id=workspace.id, principal=principal, role="owner"
                )
            )
        db.commit()
        for token in ("brn_live_deadbeef", "usr_existing"):
            with pytest.raises(AccessDenied):
                resolve_workspace(db, token)
        assert resolve_workspace(db, "keep-me").role == "owner"

    assert retire_identifier_grants() == 2
    assert retire_identifier_grants() == 0
    with SessionLocal() as db:
        principals = set(db.scalars(select(WorkspaceGrant.principal)).all())
        assert "keep-me" in principals and "test-token" in principals
        assert not {"brn_live_deadbeef", "usr_existing"} & principals
        assert db.get(Workspace, "ws_default") is not None
