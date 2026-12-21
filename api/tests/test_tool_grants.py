"""Per-key grants for manifest-defined provider tools."""

from __future__ import annotations

import base64
import json
import os

import pytest
from sqlalchemy import select

from brain.config import get_settings
from brain.credentials import create_api_credential
from brain.database import SessionLocal
from brain.models import (
    DEFAULT_WORKSPACE_ID,
    AuditEvent,
    User,
    Workspace,
    WorkspaceMember,
    new_id,
)
from brain.plugins.egress import EgressResponse
from brain.plugins.models import PluginConnection, ToolCall, ToolGrant
from brain.plugins.vault import TokenBundle, store
from brain.sessions import create_session

OWNER = {"X-Brain-Token": "test-token"}
ACCESS = "ya29.google-access-token-value"
GOOGLE_SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/gmail.compose",
]


def _human_session(role="owner"):
    with SessionLocal() as db:
        workspace = db.get(Workspace, DEFAULT_WORKSPACE_ID)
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


def _credential(client, name="agent", scopes=None):
    response = client.post(
        "/api/v1/workspaces/default/tokens",
        headers=OWNER,
        json={
            "role": "member",
            "scopes": scopes or ["tools:run", "reviews:write"],
            "name": name,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


@pytest.fixture
def google_connection(client, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "vault_key", base64.urlsafe_b64encode(os.urandom(32)).decode())
    owner_id, owner_headers = _human_session()
    enabled = client.patch(
        "/api/v1/plugins/google",
        headers=owner_headers,
        json={"enabled": True, "services": ["gmail", "gmail-send", "gmail-drafts"]},
    )
    assert enabled.status_code == 200, enabled.text
    with SessionLocal() as db:
        workspace = db.get(Workspace, DEFAULT_WORKSPACE_ID)
        connection = PluginConnection(
            id=new_id("con"),
            workspace_id=workspace.id,
            user_id=f"user:{owner_id}",
            plugin_id="google",
            alias="owner-google",
            status="active",
            scopes=json.dumps(GOOGLE_SCOPES),
            account_label="owner@example.com",
        )
        db.add(connection)
        store(db, connection, TokenBundle(access_token=ACCESS, refresh_token="refresh-token"))
        db.commit()
        connection_id = connection.id
    return {
        "owner_id": owner_id,
        "owner_headers": owner_headers,
        "connection_id": connection_id,
    }


def _grant(client, headers, credential_id, connection_id, tools):
    return client.post(
        "/api/v1/tool-grants",
        headers=headers,
        json={
            "credential_id": credential_id,
            "connection_id": connection_id,
            "tools": tools,
        },
    )


def test_owner_grants_are_scoped_to_key_connection_and_tool(client, google_connection, monkeypatch):
    credential = _credential(client)
    tool_names = ["GOOGLE_GMAIL_SEARCH", "GOOGLE_GMAIL_SEND_EMAIL"]
    granted = _grant(
        client,
        google_connection["owner_headers"],
        credential["id"],
        google_connection["connection_id"],
        tool_names,
    )
    assert granted.status_code == 201, granted.text
    assert {row["tool_name"] for row in granted.json()} == set(tool_names)
    assert all(row["id"].startswith("tgr_") for row in granted.json())
    with SessionLocal() as db:
        rows = db.scalars(select(ToolGrant)).all()
        assert {row.granted_by for row in rows} == {f"user:{google_connection['owner_id']}"}

    key_headers = {"X-Brain-Token": credential["principal"]}
    listing = client.get("/api/v1/tools", headers=key_headers)
    assert listing.status_code == 200, listing.text
    assert {row["name"] for row in listing.json()} == set(tool_names)
    assert all(
        row["connections"]
        == [
            {
                "id": google_connection["connection_id"],
                "alias": "owner-google",
                "account_label": "owner@example.com",
                "health": "connected",
                "connect_url": None,
            }
        ]
        for row in listing.json()
    )
    denied = client.get("/api/v1/tools/GOOGLE_CALENDAR_LIST_EVENTS", headers=key_headers)
    assert denied.status_code == 404
    assert denied.json()["detail"] == "tool_not_found"

    ranked = client.get("/api/v1/tools?query=gmail%20send", headers=key_headers)
    assert ranked.status_code == 200, ranked.text
    assert ranked.json()[0]["name"] == "GOOGLE_GMAIL_SEND_EMAIL"
    schema = client.get("/api/v1/tools/GOOGLE_GMAIL_SEND_EMAIL", headers=key_headers)
    assert schema.status_code == 200
    assert schema.json()["input_schema"]["type"] == "object"

    calls = []

    def fake_send(method, url, **kwargs):
        calls.append((method, url, kwargs))
        return EgressResponse(status_code=200, json_or_none={"messages": [{"id": "msg-1"}]})

    monkeypatch.setattr("brain.plugins.tools.egress.send", fake_send)
    read = client.post(
        "/api/v1/tools/GOOGLE_GMAIL_SEARCH/run",
        headers=key_headers,
        json={
            "connection_id": google_connection["connection_id"],
            "arguments": {"query": "quarterly planning", "max_results": 5},
        },
    )
    assert read.status_code == 200, read.text
    assert read.json()["untrusted"] is True
    assert read.json()["data"]["messages"][0]["id"] == "msg-1"

    ungranted = client.post(
        "/api/v1/tools/GOOGLE_GMAIL_GET_MESSAGE/run",
        headers=key_headers,
        json={
            "connection_id": google_connection["connection_id"],
            "arguments": {"id": "message-123"},
        },
    )
    assert ungranted.status_code == 404
    assert ungranted.json()["detail"] == "connection_not_found"
    with SessionLocal() as db:
        call = db.scalars(select(ToolCall)).one()
        assert call.actor_kind == "token"
        assert call.user_id == f"credential:{credential['id']}"
        assert call.tool_name == "GOOGLE_GMAIL_SEARCH"

    owner_calls = client.get("/api/v1/tool-calls", headers=google_connection["owner_headers"])
    assert owner_calls.status_code == 200
    assert any(row["tool_name"] == "GOOGLE_GMAIL_SEARCH" for row in owner_calls.json())
    assert len(calls) == 1


def test_ungranted_key_cannot_discover_or_run(client, google_connection):
    credential = _credential(client, "no grants")
    key_headers = {"X-Brain-Token": credential["principal"]}
    listing = client.get("/api/v1/tools", headers=key_headers)
    assert listing.status_code == 200
    assert listing.json() == []
    detail = client.get("/api/v1/tools/GOOGLE_GMAIL_SEARCH", headers=key_headers)
    assert detail.status_code == 404
    read = client.post(
        "/api/v1/tools/GOOGLE_GMAIL_SEARCH/run",
        headers=key_headers,
        json={
            "connection_id": google_connection["connection_id"],
            "arguments": {"query": "planning", "max_results": 5},
        },
    )
    assert read.status_code == 404
    assert read.json()["detail"] == "connection_not_found"
    invalid = client.post(
        "/api/v1/tools/GOOGLE_GMAIL_SEARCH/run",
        headers=key_headers,
        json={
            "connection_id": google_connection["connection_id"],
            "arguments": {"unknown_argument": "hidden"},
        },
    )
    assert invalid.status_code == 404
    assert invalid.json()["detail"] == "connection_not_found"


def test_granted_key_stages_write_but_only_connection_owner_approves(
    client, google_connection, monkeypatch
):
    credential = _credential(client)
    tool_name = "GOOGLE_GMAIL_SEND_EMAIL"
    granted = _grant(
        client,
        google_connection["owner_headers"],
        credential["id"],
        google_connection["connection_id"],
        [tool_name],
    )
    assert granted.status_code == 201, granted.text
    key_headers = {"X-Brain-Token": credential["principal"]}
    payload = {"to": ["ana@example.com"], "subject": "Plan", "body": "Ready."}
    staged = client.post(
        "/api/v1/staged-actions",
        headers=key_headers,
        json={
            "tool_name": tool_name,
            "connection_id": google_connection["connection_id"],
            "payload": payload,
        },
    )
    assert staged.status_code == 201, staged.text
    assert staged.json()["status"] == "PENDING"

    denied = client.post(
        f"/api/v1/staged-actions/{staged.json()['id']}/approve",
        headers=key_headers,
    )
    assert denied.status_code == 403
    assert denied.json()["detail"] == "connection_owner_must_approve"

    calls = []

    def fake_send(method, url, **kwargs):
        calls.append((method, url, kwargs))
        return EgressResponse(status_code=200, json_or_none={"id": "provider-message"})

    monkeypatch.setattr("brain.plugins.tools.egress.send", fake_send)
    approved = client.post(
        f"/api/v1/staged-actions/{staged.json()['id']}/approve",
        headers=google_connection["owner_headers"],
    )
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "EXECUTED"
    assert approved.json()["result_urn"] == "provider-message"
    assert len(calls) == 1


def test_ungranted_write_cannot_be_staged(client, google_connection):
    credential = _credential(client)
    response = client.post(
        "/api/v1/staged-actions",
        headers={"X-Brain-Token": credential["principal"]},
        json={
            "tool_name": "GOOGLE_GMAIL_SEND_EMAIL",
            "connection_id": google_connection["connection_id"],
            "payload": {"to": ["ana@example.com"], "subject": "Plan", "body": "Ready."},
        },
    )
    assert response.status_code == 404
    assert response.json()["detail"] == "connection_not_found"


def test_only_connection_owner_can_grant_and_only_people_manage_grants(client, google_connection):
    credential = _credential(client)
    machine = _grant(
        client,
        {"X-Brain-Token": credential["principal"]},
        credential["id"],
        google_connection["connection_id"],
        ["GOOGLE_GMAIL_SEARCH"],
    )
    assert machine.status_code == 403
    assert machine.json()["detail"] == "only_a_person_can_grant"

    _, member_headers = _human_session(role="member")
    non_owner = _grant(
        client,
        member_headers,
        credential["id"],
        google_connection["connection_id"],
        ["GOOGLE_GMAIL_SEARCH"],
    )
    assert non_owner.status_code == 404
    assert non_owner.json()["detail"] == "connection_not_found"


def test_grants_reject_wrong_workspace_credentials_and_unknown_tools(client, google_connection):
    credential = _credential(client)
    with SessionLocal() as db:
        other_workspace = Workspace(id=new_id("ws"), slug="other", name="Other")
        db.add(other_workspace)
        db.flush()
        other_raw, other_credential = create_api_credential(
            db, other_workspace, name="foreign", role="member", scopes=["tools:run"]
        )
        db.commit()
        other_id = other_credential.id
        assert other_raw
    foreign = _grant(
        client,
        google_connection["owner_headers"],
        other_id,
        google_connection["connection_id"],
        ["GOOGLE_GMAIL_SEARCH"],
    )
    assert foreign.status_code == 404

    unknown = _grant(
        client,
        google_connection["owner_headers"],
        credential["id"],
        google_connection["connection_id"],
        ["NOT_A_GOOGLE_TOOL"],
    )
    assert unknown.status_code == 422
    assert unknown.json()["detail"] == "unknown_tool:NOT_A_GOOGLE_TOOL"


def test_revoking_a_grant_or_credential_stops_tool_discovery_and_runs(
    client, google_connection, monkeypatch
):
    credential = _credential(client)
    grant = _grant(
        client,
        google_connection["owner_headers"],
        credential["id"],
        google_connection["connection_id"],
        ["GOOGLE_GMAIL_SEARCH"],
    )
    assert grant.status_code == 201, grant.text
    grant_id = grant.json()[0]["id"]
    key_headers = {"X-Brain-Token": credential["principal"]}
    revoke = client.delete(
        f"/api/v1/tool-grants/{grant_id}", headers=google_connection["owner_headers"]
    )
    assert revoke.status_code == 204
    with SessionLocal() as db:
        row = db.get(ToolGrant, grant_id)
        assert row.revoked_at is not None
    denied = client.post(
        "/api/v1/tools/GOOGLE_GMAIL_SEARCH/run",
        headers=key_headers,
        json={
            "connection_id": google_connection["connection_id"],
            "arguments": {"query": "x", "max_results": 1},
        },
    )
    assert denied.status_code == 404

    regranted = _grant(
        client,
        google_connection["owner_headers"],
        credential["id"],
        google_connection["connection_id"],
        ["GOOGLE_GMAIL_SEARCH"],
    )
    assert regranted.status_code == 201
    assert regranted.json()[0]["id"] == grant_id
    assert regranted.json()[0]["revoked_at"] is None
    revoked_key = client.delete(
        f"/api/v1/workspaces/default/tokens/{credential['id']}", headers=OWNER
    )
    assert revoked_key.status_code == 204
    no_longer_authenticated = client.get("/api/v1/tools", headers=key_headers)
    assert no_longer_authenticated.status_code == 401


def test_owner_grant_listing_includes_revoked_grants(client, google_connection):
    credential = _credential(client, "reader")
    created = _grant(
        client,
        google_connection["owner_headers"],
        credential["id"],
        google_connection["connection_id"],
        ["GOOGLE_GMAIL_SEARCH"],
    )
    assert created.status_code == 201
    grant_id = created.json()[0]["id"]
    assert (
        client.delete(
            f"/api/v1/tool-grants/{grant_id}", headers=google_connection["owner_headers"]
        ).status_code
        == 204
    )
    listed = client.get("/api/v1/tool-grants", headers=google_connection["owner_headers"])
    assert listed.status_code == 200
    row = next(item for item in listed.json() if item["id"] == grant_id)
    assert row["credential_name"] == "reader"
    assert row["connection_alias"] == "owner-google"
    assert row["revoked_at"] is not None


def test_connection_revoke_keeps_grants_revoked_after_same_alias_is_saved(
    client, google_connection
):
    credential = _credential(client)
    connection_id = google_connection["connection_id"]
    granted = _grant(
        client,
        google_connection["owner_headers"],
        credential["id"],
        connection_id,
        ["GOOGLE_GMAIL_SEARCH"],
    )
    assert granted.status_code == 201, granted.text
    grant_id = granted.json()[0]["id"]
    key_headers = {"X-Brain-Token": credential["principal"]}
    assert client.get("/api/v1/tools/GOOGLE_GMAIL_SEARCH", headers=key_headers).status_code == 200

    revoked = client.delete(
        f"/api/v1/plugins/google/connections/{connection_id}",
        headers=google_connection["owner_headers"],
    )
    assert revoked.status_code == 204
    with SessionLocal() as db:
        grant = db.get(ToolGrant, grant_id)
        assert grant is not None and grant.revoked_at is not None
        audit_event = db.scalar(
            select(AuditEvent)
            .where(AuditEvent.action == "tool_grants.revoked_for_connection")
            .order_by(AuditEvent.created_at.desc())
        )
        assert audit_event is not None and "1 grants" in audit_event.detail

    saved = client.post(
        "/api/v1/plugins/google/connections",
        headers=google_connection["owner_headers"],
        json={
            "alias": "owner-google",
            "access_token": ACCESS,
            "account_label": "owner@example.com",
        },
    )
    assert saved.status_code == 201, saved.text
    assert saved.json()["id"] == connection_id
    denied = client.get("/api/v1/tools/GOOGLE_GMAIL_SEARCH", headers=key_headers)
    assert denied.status_code == 404

    regranted = _grant(
        client,
        google_connection["owner_headers"],
        credential["id"],
        connection_id,
        ["GOOGLE_GMAIL_SEARCH"],
    )
    assert regranted.status_code == 201, regranted.text
    assert regranted.json()[0]["id"] == grant_id
    assert regranted.json()[0]["revoked_at"] is None
    assert client.get("/api/v1/tools/GOOGLE_GMAIL_SEARCH", headers=key_headers).status_code == 200


def test_needs_reconnect_preserves_grants_after_reauthorization(client, google_connection):
    credential = _credential(client)
    connection_id = google_connection["connection_id"]
    granted = _grant(
        client,
        google_connection["owner_headers"],
        credential["id"],
        connection_id,
        ["GOOGLE_GMAIL_SEARCH"],
    )
    assert granted.status_code == 201, granted.text
    with SessionLocal() as db:
        connection = db.get(PluginConnection, connection_id)
        assert connection is not None
        connection.status = "needs_reconnect"
        db.commit()

    saved = client.post(
        "/api/v1/plugins/google/connections",
        headers=google_connection["owner_headers"],
        json={
            "alias": "owner-google",
            "access_token": ACCESS,
            "account_label": "owner@example.com",
        },
    )
    assert saved.status_code == 201, saved.text
    assert (
        client.get(
            "/api/v1/tools/GOOGLE_GMAIL_SEARCH",
            headers={"X-Brain-Token": credential["principal"]},
        ).status_code
        == 200
    )
    with SessionLocal() as db:
        grant = db.scalar(select(ToolGrant).where(ToolGrant.connection_id == connection_id))
        assert grant is not None and grant.revoked_at is None
