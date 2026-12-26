from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select, text

from brain.access import ensure_default_workspace
from brain.config import Settings
from brain.database import SessionLocal
from brain.identity import add_member
from brain.main import app
from brain.models import ApiCredential, AuditEvent, User, WorkspaceMember


@pytest.fixture
def auth_client(monkeypatch):
    import brain.config as config_module
    import brain.identity as identity_module

    settings = Settings(
        identity_provider="local",
        identity_dev_claims=json.dumps(
            {
                "dev-alice": {
                    "subject": "alice",
                    "email": "a@x.test",
                    "display_name": "Alice",
                    "picture_url": "https://example.test/alice.png",
                }
            }
        ),
    )
    monkeypatch.setattr(config_module, "get_settings", lambda: settings)
    monkeypatch.setattr(identity_module, "get_settings", lambda: settings)
    with TestClient(app) as test_client:
        yield test_client


READ_SCOPE_ROUTE_CASES = [
    ("/api/v1/overview", "brain:read"),
    ("/api/v1/knowledge", "brain:read"),
    ("/api/v1/knowledge/missing-knowledge", "brain:read"),
    ("/api/v1/knowledge/missing-knowledge/revisions", "brain:read"),
    ("/api/v1/knowledge/missing-knowledge/edges", "brain:read"),
    ("/api/v1/knowledge/checkup", "brain:read"),
    ("/api/v1/knowledge/retired", "brain:read"),
    ("/api/v1/search?q=read-scope", "brain:read"),
    ("/api/v1/entities", "brain:read"),
    ("/api/v1/entities/missing-entity", "brain:read"),
    ("/api/v1/today", "brain:read"),
    ("/api/v1/proactivity", "brain:read"),
    ("/api/v1/routines/digest", "brain:read"),
    ("/api/v1/graph", "brain:read"),
    ("/api/v1/graph", "graph:read"),
    ("/api/v1/sources", "sources:read"),
    ("/api/v1/search/sources?q=read-scope", "sources:read"),
    ("/api/v1/sources/missing-source/versions", "sources:read"),
    ("/api/v1/sources/missing-source/deletion-preview", "sources:read"),
    ("/api/v1/studio/interviews", "sources:read"),
    ("/api/v1/studio/interviews", "brain:read"),
    ("/api/v1/studio/interviews/missing-interview", "sources:read"),
    ("/api/v1/studio/interviews/missing-interview", "brain:read"),
    ("/api/v1/studio/drafts", "sources:read"),
    ("/api/v1/studio/drafts", "brain:read"),
    ("/api/v1/studio/drafts/missing-draft", "sources:read"),
    ("/api/v1/studio/drafts/missing-draft", "brain:read"),
    ("/api/v1/proposals", "reviews:read"),
    ("/api/v1/dreaming", "reviews:read"),
    ("/api/v1/gardening", "reviews:read"),
    ("/api/v1/integrity", "reviews:read"),
    ("/api/v1/scratchpad", "memory:read"),
    ("/api/v1/operations", "turns:read"),
    ("/api/v1/operations/missing-turn", "turns:read"),
    ("/api/v1/turns", "turns:read"),
    ("/api/v1/turns/missing-turn", "turns:read"),
    ("/api/v1/export", "admin"),
    ("/api/v1/usage", "admin"),
    ("/api/v1/usage/top", "admin"),
    ("/api/v1/usage/unused", "admin"),
    ("/api/v1/messaging/status", "admin"),
]


def _create_key(client, owner_headers, *, role: str, scopes: list[str] | None):
    response = client.post(
        "/api/v1/workspaces/default/tokens",
        headers=owner_headers,
        json={"role": role, "scopes": scopes},
    )
    assert response.status_code == 201, response.text
    return response.json()


def _human_session(client, role: str) -> tuple[dict[str, str], str]:
    response = client.post("/api/v1/auth/login", json={"credential": "dev-alice"})
    assert response.status_code == 200, response.text
    body = response.json()
    with SessionLocal() as db:
        workspace = ensure_default_workspace(db)
        user = db.get(User, body["user"]["id"])
        assert user is not None
        add_member(db, workspace, user, role=role)
        db.commit()
    return {"X-Brain-Session": body["session_token"]}, body["user"]["id"]


def test_brain_ask_only_key_cannot_read_listed_routes_but_can_chat(client, headers):
    key = _create_key(client, headers, role="member", scopes=["brain:ask"])
    key_headers = {"X-Brain-Token": key["principal"]}

    routes = list(dict.fromkeys(path for path, _scope in READ_SCOPE_ROUTE_CASES))
    for path in routes:
        response = client.get(path, headers=key_headers)
        assert response.status_code == 403, f"{path}: {response.status_code} {response.text}"

    answer = client.post(
        "/api/v1/chat",
        headers=key_headers,
        json={"question": "What should I know?"},
    )
    assert answer.status_code == 200, answer.text


@pytest.mark.parametrize(("path", "scope"), READ_SCOPE_ROUTE_CASES)
def test_route_accepts_its_declared_scope(client, headers, path, scope):
    role = "admin" if scope == "admin" else "member"
    key = _create_key(client, headers, role=role, scopes=[scope])
    response = client.get(path, headers={"X-Brain-Token": key["principal"]})
    assert response.status_code != 403, f"{path} with {scope}: {response.text}"


@pytest.mark.parametrize("scopes", [["sources:write"], ["brain:read"], ["brain:ask"]])
def test_post_export_requires_admin_scope(client, headers, scopes):
    key = _create_key(client, headers, role="admin", scopes=scopes)
    key_headers = {"X-Brain-Token": key["principal"]}
    for body in ({}, {"passphrase": "correct horse battery staple"}):
        response = client.post("/api/v1/export", headers=key_headers, json=body)
        assert response.status_code == 403, response.text
        assert "workspace_id" not in response.text


def test_post_export_accepts_admin_scope(client, headers):
    key = _create_key(client, headers, role="admin", scopes=["admin"])
    response = client.post("/api/v1/export", headers={"X-Brain-Token": key["principal"]}, json={})
    assert response.status_code == 200, response.text


@pytest.mark.parametrize(
    ("path", "scope"),
    [
        ("/api/v1/overview", "sources:read"),
        ("/api/v1/sources", "brain:read"),
        ("/api/v1/proposals", "memory:read"),
        ("/api/v1/scratchpad", "reviews:read"),
        ("/api/v1/operations", "brain:read"),
        ("/api/v1/graph", "sources:read"),
        ("/api/v1/usage", "brain:read"),
    ],
)
def test_unrelated_scope_does_not_open_another_read_route(client, headers, path, scope):
    key = _create_key(client, headers, role="member", scopes=[scope])
    response = client.get(path, headers={"X-Brain-Token": key["principal"]})
    assert response.status_code == 403, response.text


def test_unrestricted_api_key_keeps_read_access(client, headers):
    key = _create_key(client, headers, role="member", scopes=None)
    key_headers = {"X-Brain-Token": key["principal"]}
    for path in ("/api/v1/sources", "/api/v1/knowledge"):
        assert client.get(path, headers=key_headers).status_code == 200


def test_human_session_keeps_read_access(auth_client):
    session_headers, _user_id = _human_session(auth_client, "owner")
    for path in ("/api/v1/sources", "/api/v1/knowledge"):
        response = auth_client.get(path, headers=session_headers)
        assert response.status_code == 200, response.text


def test_legacy_key_remains_broad_until_human_restricts_it(auth_client):
    session_headers, _user_id = _human_session(auth_client, "owner")
    key = _create_key(auth_client, session_headers, role="member", scopes=["brain:ask"])
    listed_before = auth_client.get(
        "/api/v1/workspaces/default/tokens", headers=session_headers
    ).json()
    assert (
        next(row for row in listed_before if row["id"] == key["id"])["legacy_read_access"] is False
    )
    with SessionLocal() as db:
        credential = db.get(ApiCredential, key["id"])
        assert credential is not None
        assert credential.legacy_read_access is False
        credential.legacy_read_access = True
        db.commit()

    key_headers = {"X-Brain-Token": key["principal"]}
    assert auth_client.get("/api/v1/sources", headers=key_headers).status_code == 200
    listed = auth_client.get("/api/v1/workspaces/default/tokens", headers=session_headers).json()
    assert next(row for row in listed if row["id"] == key["id"])["legacy_read_access"] is True
    assert (
        auth_client.get("/api/v1/overview", headers=session_headers).json()[
            "legacy_read_access_count"
        ]
        == 1
    )

    rejected_widening = auth_client.patch(
        f"/api/v1/workspaces/default/tokens/{key['id']}/read-access",
        headers=session_headers,
        json={"legacy_read_access": True},
    )
    assert rejected_widening.status_code == 422

    restricted = auth_client.patch(
        f"/api/v1/workspaces/default/tokens/{key['id']}/read-access",
        headers=session_headers,
        json={"legacy_read_access": False},
    )
    assert restricted.status_code == 204, restricted.text
    response = auth_client.get("/api/v1/sources", headers=key_headers)
    assert response.status_code == 403, response.text
    assert (
        auth_client.get("/api/v1/overview", headers=session_headers).json()[
            "legacy_read_access_count"
        ]
        == 0
    )
    with SessionLocal() as db:
        assert db.scalar(
            select(AuditEvent.id).where(AuditEvent.action == "token.legacy_read_restricted")
        )


def test_api_key_cannot_restrict_legacy_read_access(client, headers):
    key = _create_key(client, headers, role="member", scopes=["brain:ask"])
    admin_key = _create_key(client, headers, role="admin", scopes=["admin"])
    response = client.patch(
        f"/api/v1/workspaces/default/tokens/{key['id']}/read-access",
        headers={"X-Brain-Token": admin_key["principal"]},
        json={"legacy_read_access": False},
    )
    assert response.status_code == 403


def test_member_cannot_restrict_legacy_read_access(auth_client):
    owner_headers, user_id = _human_session(auth_client, "owner")
    key = _create_key(auth_client, owner_headers, role="member", scopes=["brain:ask"])
    with SessionLocal() as db:
        member = db.scalar(select(WorkspaceMember).where(WorkspaceMember.user_id == user_id))
        assert member is not None
        member.role = "member"
        db.commit()

    response = auth_client.patch(
        f"/api/v1/workspaces/default/tokens/{key['id']}/read-access",
        headers=owner_headers,
        json={"legacy_read_access": False},
    )
    assert response.status_code == 403


def test_legacy_read_access_migration_is_one_time(monkeypatch):
    from brain import migrate

    legacy_engine = create_engine("sqlite:///:memory:")
    try:
        with legacy_engine.begin() as connection:
            connection.execute(
                text(
                    "CREATE TABLE api_credentials (id VARCHAR(32) PRIMARY KEY, revoked_at DATETIME)"
                )
            )
            connection.execute(
                text(
                    "CREATE TABLE api_credential_scopes "
                    "(credential_id VARCHAR(32), scope VARCHAR(40))"
                )
            )
            connection.execute(
                text(
                    "INSERT INTO api_credentials (id, revoked_at) VALUES "
                    "('legacy', NULL), ('admin', NULL), ('unrestricted', NULL), "
                    "('revoked', '2025-01-01')"
                )
            )
            connection.execute(
                text(
                    "INSERT INTO api_credential_scopes (credential_id, scope) VALUES "
                    "('legacy', 'brain:ask'), ('admin', 'admin'), "
                    "('revoked', 'brain:read')"
                )
            )
        monkeypatch.setattr(migrate, "engine", legacy_engine)
        assert migrate.add_legacy_read_access_column() == ["api_credentials.legacy_read_access"]

        with legacy_engine.begin() as connection:
            values = dict(
                connection.execute(text("SELECT id, legacy_read_access FROM api_credentials")).all()
            )
            assert values == {
                "legacy": 1,
                "admin": 0,
                "unrestricted": 0,
                "revoked": 0,
            }
            connection.execute(
                text("UPDATE api_credentials SET legacy_read_access = false WHERE id = 'legacy'")
            )

        assert migrate.add_legacy_read_access_column() == []
        with legacy_engine.connect() as connection:
            assert (
                connection.scalar(
                    text("SELECT legacy_read_access FROM api_credentials WHERE id = 'legacy'")
                )
                == 0
            )
    finally:
        legacy_engine.dispose()
