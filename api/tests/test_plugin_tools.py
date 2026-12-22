"""Manifest-defined Google HTTP tools, approval and bounded egress."""

from __future__ import annotations

import base64
import json
import os
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from pydantic import ValidationError
from sqlalchemy import func, select

from brain.access import grant_workspace
from brain.config import get_settings
from brain.connections import StagedAction
from brain.database import SessionLocal
from brain.migrate import add_staged_action_request_columns
from brain.models import (
    DEFAULT_WORKSPACE_ID,
    Knowledge,
    Proposal,
    Source,
    User,
    Workspace,
    WorkspaceMember,
    new_id,
)
from brain.plugins import egress, oauth
from brain.plugins.builders import BUILDERS
from brain.plugins.builders import ToolArgumentError as BuilderArgumentError
from brain.plugins.manifest import PluginManifest
from brain.plugins.models import PluginConnection, ToolCall, ToolPolicy
from brain.plugins.registry import ResolvedTool, load_manifests
from brain.plugins.tools import render, request_digest
from brain.sessions import create_session

OWNER = {"X-Brain-Token": "test-token"}
MEMBER = {"X-Brain-Token": "member-token"}
ACCESS = "ya29.google-access-token-value"
REFRESH = "1//google-refresh-token-value"


@pytest.fixture(autouse=True)
def public_egress_dns(monkeypatch):
    monkeypatch.setattr(egress, "_resolve", lambda _host: ("93.184.216.34",))


@pytest.fixture
def google_ready(client, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "vault_key", base64.urlsafe_b64encode(os.urandom(32)).decode())
    monkeypatch.setattr(
        settings,
        "plugin_oauth_clients",
        json.dumps(
            {"google": {"client_id": "cid.apps.googleusercontent.com", "client_secret": "s"}}
        ),
    )
    monkeypatch.setattr(settings, "public_base_url", "https://brain.example")
    with SessionLocal() as db:
        grant_workspace(db, db.get(Workspace, DEFAULT_WORKSPACE_ID), "member-token", role="member")
        db.commit()


class TokenEndpoint:
    def __init__(self, scopes: str):
        self.scopes = scopes

    def __call__(self, _url, data=None, timeout=None):
        endpoint = self

        class Response:
            status_code = 200

            @staticmethod
            def json():
                return {
                    "access_token": ACCESS,
                    "refresh_token": REFRESH,
                    "expires_in": 3600,
                    "scope": endpoint.scopes,
                }

        return Response()


def _enable(client, services: list[str]):
    response = client.patch(
        "/api/v1/plugins/google", headers=OWNER, json={"enabled": True, "services": services}
    )
    assert response.status_code == 200, response.text


def _connect(client, monkeypatch, service: str, headers=OWNER, scopes: str | None = None):
    _enable(client, [service])
    if scopes is None:
        manifest = load_manifests()["google"]
        scopes = " ".join(manifest.service(service).scopes)
    monkeypatch.setattr(oauth.httpx, "post", TokenEndpoint(scopes))
    start = client.post(
        "/api/v1/plugins/google/oauth/start",
        headers=headers,
        json={"alias": "default"},
    )
    assert start.status_code == 200, start.text
    state = parse_qs(urlparse(start.json()["authorize_url"]).query)["state"][0]
    callback = client.get(
        "/api/v1/plugins/google/oauth/callback",
        params={"state": state, "code": "auth-code"},
        follow_redirects=False,
    )
    assert callback.headers["location"].endswith("oauth=connected")
    return next(
        row
        for row in client.get("/api/v1/plugins/google/connections", headers=headers).json()
        if row["alias"] == "default"
    )


def _manifest(tool: dict, hosts=("api.example",)) -> dict:
    return {
        "id": "example",
        "name": "Example",
        "version": "1.0.0",
        "description": "Example HTTP tools.",
        "auth": {"type": "oauth2", "token_url": "https://auth.example/token"},
        "hosts": list(hosts),
        "services": [{"id": "service", "name": "Service"}],
        "tools": [tool],
    }


def _tool(*, method="GET", risk="read", url="https://api.example/v1/{id}", schema=None, **request):
    return {
        "name": "EXAMPLE_TOOL",
        "description": "Example tool.",
        "risk": risk,
        "service": "service",
        "handler": "http.request",
        "input_schema": schema
        or {
            "type": "object",
            "additionalProperties": False,
            "properties": {"id": {"type": "string"}},
            "required": ["id"],
        },
        "request": {"method": method, "url": url, **request},
    }


class TestManifestValidation:
    @pytest.mark.parametrize(
        "tool,hosts",
        [
            (_tool(url="https://evil.example/v1/{id}"), ("api.example",)),
            (
                _tool(url="https://{domain}.example/v1/{id}"),
                ("x.example",),
            ),
            (_tool(url="https://api.example/v1/{id}?x=y"), ("api.example",)),
            (_tool(method="GET", risk="write"), ("api.example",)),
            (_tool(method="POST", risk="read"), ("api.example",)),
            (_tool(query={"q": "missing"}), ("api.example",)),
            (
                _tool(method="POST", risk="write", body="json", body_args=("missing",)),
                ("api.example",),
            ),
            (
                _tool(
                    schema={
                        "type": "object",
                        "properties": {"id": {"type": "string"}},
                    }
                ),
                ("api.example",),
            ),
            (
                _tool(
                    schema={
                        "type": "object",
                        "additionalProperties": False,
                        "properties": {"id": {"type": "not-a-json-schema-type"}},
                    }
                ),
                ("api.example",),
            ),
            (_tool(url="https://api.example/v1/{missing}"), ("api.example",)),
            (_tool(url="https://api.example/v1/{id}#fragment-{id}"), ("api.example",)),
            (
                _tool(method="POST", risk="write", body="builder", builder="unknown.builder"),
                ("api.example",),
            ),
        ],
    )
    def test_invalid_http_manifests_are_rejected(self, tool, hosts):
        with pytest.raises((ValueError, ValidationError)):
            PluginManifest.model_validate(_manifest(tool, hosts))

    def test_shipped_google_manifest_loads(self):
        manifest = load_manifests()["google"]
        assert len([tool for tool in manifest.tools if tool.handler == "http.request"]) == 12


def test_manifest_rejects_undeclared_hosts():
    with pytest.raises((ValueError, ValidationError)):
        PluginManifest.model_validate(_manifest(_tool(url="https://outside.example/v1/{id}")))


def test_path_placeholders_are_encoded():
    spec = PluginManifest.model_validate(
        _manifest(
            _tool(
                schema={
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {"id": {"type": "string"}},
                    "required": ["id"],
                }
            )
        )
    ).tools[0]
    rendered = render(spec, {"id": "folder/../x"})
    assert rendered.url.endswith("/folder%2F..%2Fx")


def _response(status=200, payload=None):
    return egress.EgressResponse(status, payload or {})


def _run_tool(
    client, connection, arguments, headers=OWNER, tool="GOOGLE_GMAIL_SEARCH", capture=False
):
    return client.post(
        f"/api/v1/tools/{tool}/run",
        headers=headers,
        json={"connection_id": connection["id"], "arguments": arguments, "capture": capture},
    )


def test_run_read_requires_caller_owned_connection(client, google_ready, monkeypatch):
    connection = _connect(client, monkeypatch, "gmail")
    response = _run_tool(
        client,
        connection,
        {"query": "launch", "max_results": 5},
        headers=MEMBER,
    )
    assert response.status_code == 404
    assert response.json()["detail"] == "connection_not_found"


def test_tool_discovery_exposes_connect_and_reconnect_health(client, google_ready, monkeypatch):
    _enable(client, ["gmail"])
    discovery = client.get("/api/v1/tools?plugin=google", headers=OWNER)
    assert discovery.status_code == 200
    item = next(row for row in discovery.json() if row["name"] == "GOOGLE_GMAIL_SEARCH")
    assert item["connection_status"] == "not_connected"
    assert item["connections"] == []
    assert item["connect_url"].endswith("/#/console/connectors?plugin=google")

    connection = _connect(client, monkeypatch, "gmail")
    with SessionLocal() as db:
        row = db.get(PluginConnection, connection["id"])
        row.status = "needs_reconnect"
        db.commit()

    item = next(
        row
        for row in client.get("/api/v1/tools?plugin=google", headers=OWNER).json()
        if row["name"] == "GOOGLE_GMAIL_SEARCH"
    )
    assert item["connection_status"] == "needs_reconnect"
    assert item["connections"][0]["health"] == "needs_reconnect"
    assert item["connections"][0]["connect_url"].endswith("/#/console/connectors?plugin=google")

    response = _run_tool(client, connection, {"query": "launch", "max_results": 5})
    assert response.status_code == 409
    assert "needs_reconnect" in response.json()["detail"]
    assert "/#/console/connectors?plugin=google" in response.json()["detail"]


def test_run_read_validates_scope_schema_and_enabled_service(client, google_ready, monkeypatch):
    connection = _connect(client, monkeypatch, "gmail")
    assert (
        _run_tool(
            client,
            connection,
            {"query": "private", "max_results": 5, "extra": "not allowed"},
        ).status_code
        == 422
    )
    _enable(client, ["gmail", "gmail-send"])
    assert (
        _run_tool(
            client,
            connection,
            {"query": "private", "max_results": 5},
            tool="GOOGLE_GMAIL_SEND_EMAIL",
        ).json()["detail"]
        == "stage_required"
    )
    with SessionLocal() as db:
        db.get(PluginConnection, connection["id"]).scopes = "[]"
        db.commit()
    assert (
        _run_tool(client, connection, {"query": "private", "max_results": 5}).json()["detail"]
        == "scope_not_granted"
    )
    _enable(client, [])
    assert (
        _run_tool(client, connection, {"query": "private", "max_results": 5}).json()["detail"]
        == "plugin_not_enabled"
    )


def test_read_tool_logs_only_argument_names_and_never_token(
    client, google_ready, monkeypatch, caplog
):
    connection = _connect(client, monkeypatch, "gmail")
    calls = []

    def fake_send(method, url, **kwargs):
        calls.append((method, url, kwargs))
        return _response(payload={"messages": []})

    monkeypatch.setattr("brain.plugins.tools.egress.send", fake_send)
    secret_query = "private query that must never be logged"
    result = _run_tool(client, connection, {"query": secret_query, "max_results": 5})
    assert result.status_code == 200, result.text
    assert result.json()["untrusted"] is True
    assert result.json()["data"] == {"messages": []}
    assert calls[0][2]["token"] == ACCESS
    assert calls[0][1] == "https://gmail.googleapis.com/gmail/v1/users/me/messages"
    with SessionLocal() as db:
        row = db.scalars(select(ToolCall)).one()
        assert json.loads(row.arg_names) == ["max_results", "query"]
        assert secret_query not in row.arg_names
        assert ACCESS not in " ".join(str(value) for value in row.__dict__.values())
    listed = client.get("/api/v1/tool-calls", headers=OWNER)
    assert listed.status_code == 200
    assert secret_query not in listed.text and ACCESS not in listed.text
    assert ACCESS not in caplog.text


def test_pattern_policy_blocks_run_and_hides_tool_discovery(client, google_ready, monkeypatch):
    connection = _connect(client, monkeypatch, "gmail")
    with SessionLocal() as db:
        db.add(
            ToolPolicy(
                id="tpl_deny_mail",
                workspace_id="ws_default",
                name="Block Gmail search",
                tool_pattern="GOOGLE_GMAIL_SEARCH",
                effect="deny",
                recipient_domains=None,
                applies_to="all",
                enabled=True,
                created_by="owner",
            )
        )
        db.commit()

    discovery = client.get("/api/v1/tools?plugin=google", headers=OWNER)
    assert discovery.status_code == 200, discovery.text
    assert all(row["name"] != "GOOGLE_GMAIL_SEARCH" for row in discovery.json())
    schema = client.get("/api/v1/tools/GOOGLE_GMAIL_SEARCH", headers=OWNER)
    assert schema.status_code == 404

    result = _run_tool(client, connection, {"query": "launch", "max_results": 5})
    assert result.status_code == 403
    assert result.json()["detail"] == "blocked_by_policy:tpl_deny_mail"
    with SessionLocal() as db:
        call = db.scalars(select(ToolCall)).one()
        assert call.status == "blocked"
        assert json.loads(call.arg_names) == ["max_results", "query"]


def test_human_tool_detail_matches_unconnected_tool_discovery(client, google_ready):
    _enable(client, ["gmail"])
    with SessionLocal() as db:
        workspace = db.get(Workspace, DEFAULT_WORKSPACE_ID)
        user = User(
            id=new_id("usr"),
            provider="test",
            provider_subject=new_id("subject"),
            display_name="Human tool reader",
        )
        db.add(user)
        db.flush()
        db.add(
            WorkspaceMember(
                id=new_id("wm"),
                workspace_id=workspace.id,
                user_id=user.id,
                role="owner",
            )
        )
        session, _ = create_session(db, user)
        db.commit()
    headers = {"X-Brain-Session": session}

    discovery = client.get("/api/v1/tools?plugin=google", headers=headers)
    assert discovery.status_code == 200, discovery.text
    discovered = next(row for row in discovery.json() if row["name"] == "GOOGLE_GMAIL_SEARCH")

    detail = client.get("/api/v1/tools/GOOGLE_GMAIL_SEARCH", headers=headers)
    assert detail.status_code == 200, detail.text
    assert detail.json()["input_schema"]["type"] == "object"
    assert detail.json()["connections"] == discovered["connections"]
    assert detail.json()["connect_url"] == discovered["connect_url"]
    assert detail.json()["connect_url"]


def test_recipient_policy_blocks_write_stage_and_approval_rechecks_new_rules(
    client, google_ready, monkeypatch
):
    connection = _connect(client, monkeypatch, "gmail-drafts")
    with SessionLocal() as db:
        db.add(
            ToolPolicy(
                id="tpl_recipient",
                workspace_id="ws_default",
                name="Restrict recipients",
                tool_pattern="GOOGLE_GMAIL_CREATE_DRAFT",
                effect="deny",
                recipient_domains=json.dumps(["example.com"]),
                applies_to="all",
                enabled=True,
                created_by="owner",
            )
        )
        db.commit()
    blocked = client.post(
        "/api/v1/staged-actions",
        headers=OWNER,
        json={
            "tool_name": "GOOGLE_GMAIL_CREATE_DRAFT",
            "connection_id": connection["id"],
            "account_alias": "default",
            "payload": {
                "to": ["person@outside.test"],
                "subject": "Plan",
                "body": "Ready.",
            },
        },
    )
    assert blocked.status_code == 403
    assert blocked.json()["detail"] == "blocked_by_policy:tpl_recipient"

    with SessionLocal() as db:
        db.query(ToolPolicy).delete()
        db.commit()
    action = _stage_write(
        client,
        connection,
        payload={
            "to": ["person@outside.test"],
            "subject": "Plan",
            "body": "Ready.",
        },
    )
    with SessionLocal() as db:
        db.add(
            ToolPolicy(
                id="tpl_added_later",
                workspace_id="ws_default",
                name="Restrict recipients added later",
                tool_pattern="GOOGLE_GMAIL_CREATE_DRAFT",
                effect="deny",
                recipient_domains=json.dumps(["example.com"]),
                applies_to="all",
                enabled=True,
                created_by="owner",
            )
        )
        db.commit()
    approval = client.post(
        f"/api/v1/staged-actions/{action['id']}/approve",
        headers=OWNER,
    )
    assert approval.status_code == 403
    assert approval.json()["detail"] == "blocked_by_policy:tpl_added_later"
    with SessionLocal() as db:
        call = db.scalars(select(ToolCall).where(ToolCall.status == "blocked")).all()
        assert len(call) == 2


def test_capture_creates_review_source_without_knowledge(client, google_ready, monkeypatch):
    connection = _connect(client, monkeypatch, "gmail")
    monkeypatch.setattr(
        "brain.plugins.tools.egress.send",
        lambda *_args, **_kwargs: _response(
            payload={"messages": [], "description": "The release review happens every Friday."}
        ),
    )
    result = _run_tool(
        client,
        connection,
        {"query": "review", "max_results": 5},
        capture=True,
    )
    assert result.status_code == 200, result.text
    assert result.json()["source_id"]
    with SessionLocal() as db:
        source = db.get(Source, result.json()["source_id"])
        assert source.kind == "document" and source.sensitivity == "private"
        assert db.scalar(select(func.count()).select_from(Proposal)) >= 1
        assert db.scalar(select(func.count()).select_from(Knowledge)) == 0


def test_staging_requires_connection_valid_arguments_and_request_digest(
    client, google_ready, monkeypatch
):
    connection = _connect(client, monkeypatch, "gmail-drafts")
    payload = {"to": ["ana@example.com"], "subject": "Plan", "body": "The plan is ready."}
    missing = client.post(
        "/api/v1/staged-actions",
        headers=OWNER,
        json={"tool_name": "GOOGLE_GMAIL_CREATE_DRAFT", "payload": payload},
    )
    assert missing.status_code == 422
    invalid = client.post(
        "/api/v1/staged-actions",
        headers=OWNER,
        json={
            "tool_name": "GOOGLE_GMAIL_CREATE_DRAFT",
            "connection_id": connection["id"],
            "payload": {**payload, "extra": "not allowed"},
        },
    )
    assert invalid.status_code == 422
    injection = client.post(
        "/api/v1/staged-actions",
        headers=OWNER,
        json={
            "tool_name": "GOOGLE_GMAIL_CREATE_DRAFT",
            "connection_id": connection["id"],
            "payload": {
                "to": ["ana@example.com"],
                "subject": "Plan\r\nBcc: other@example.com",
                "body": "The plan is ready.",
            },
        },
    )
    assert injection.status_code == 422
    staged = client.post(
        "/api/v1/staged-actions",
        headers=OWNER,
        json={
            "tool_name": "GOOGLE_GMAIL_CREATE_DRAFT",
            "connection_id": connection["id"],
            "payload": payload,
        },
    )
    assert staged.status_code == 201, staged.text
    assert staged.json()["connection_id"] == connection["id"]
    with SessionLocal() as db:
        row = db.get(StagedAction, staged.json()["id"])
        assert len(row.request_sha256) == 64
        assert row.account_alias == "default"


def _stage_write(
    client, connection, *, tool="GOOGLE_GMAIL_CREATE_DRAFT", payload=None, headers=OWNER
):
    body = payload or {"to": ["ana@example.com"], "subject": "Plan", "body": "The plan is ready."}
    response = client.post(
        "/api/v1/staged-actions",
        headers=headers,
        json={
            "tool_name": tool,
            "connection_id": connection["id"],
            "payload": body,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_connection_owner_must_approve_staged_google_writes(client, google_ready, monkeypatch):
    member_connection = _connect(client, monkeypatch, "gmail-drafts", headers=MEMBER)
    action = _stage_write(client, member_connection, headers=MEMBER)
    response = client.post(
        f"/api/v1/staged-actions/{action['id']}/approve",
        headers=OWNER,
    )
    assert response.status_code == 403
    assert response.json()["detail"] == "connection_owner_must_approve"


def test_member_cannot_approve_external_send_and_owner_executes_once(
    client, google_ready, monkeypatch
):
    connection = _connect(
        client,
        monkeypatch,
        "gmail-send",
        scopes="https://www.googleapis.com/auth/gmail.send",
    )
    payload = {"to": ["ana@example.com"], "subject": "Plan", "body": "The plan is ready."}
    action = _stage_write(
        client,
        connection,
        tool="GOOGLE_GMAIL_SEND_EMAIL",
        payload=payload,
        headers=OWNER,
    )
    seen = []

    def fake_send(rendered, token, hosts):
        seen.append((rendered, token, hosts))
        return _response(payload={"id": "provider-message-id"})

    monkeypatch.setattr("brain.connections_api.tool_runtime._send", fake_send)
    refused = client.post(
        f"/api/v1/staged-actions/{action['id']}/approve",
        headers=MEMBER,
    )
    assert refused.status_code == 403
    approved = client.post(
        f"/api/v1/staged-actions/{action['id']}/approve",
        headers=OWNER,
    )
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "EXECUTED"
    assert approved.json()["result_urn"] == "provider-message-id"
    assert len(seen) == 1 and seen[0][1] == ACCESS
    assert seen[0][0].url.endswith("/users/me/messages/send")
    with SessionLocal() as db:
        call = db.scalars(select(ToolCall).where(ToolCall.status == "ok")).one()
        assert call.staged_action_id == action["id"]
        assert json.loads(call.arg_names) == ["body", "subject", "to"]
        assert "The plan is ready." not in call.arg_names
        staged = db.scalars(select(ToolCall).where(ToolCall.status == "staged")).one()
        assert staged.staged_action_id == action["id"]
    again = client.post(
        f"/api/v1/staged-actions/{action['id']}/approve",
        headers=OWNER,
    )
    assert again.status_code == 409


def test_unknown_write_outcome_is_never_retried(client, google_ready, monkeypatch):
    connection = _connect(client, monkeypatch, "gmail-drafts")
    action = _stage_write(client, connection)
    calls = []

    def unknown(*_args, **_kwargs):
        calls.append(True)
        raise egress.EgressUnknown("outcome_unknown")

    monkeypatch.setattr("brain.connections_api.tool_runtime._send", unknown)
    approved = client.post(
        f"/api/v1/staged-actions/{action['id']}/approve",
        headers=OWNER,
    )
    assert approved.status_code == 200
    assert approved.json()["status"] == "UNKNOWN"
    assert approved.json()["error"] == "outcome_unknown"
    again = client.post(
        f"/api/v1/staged-actions/{action['id']}/approve",
        headers=OWNER,
    )
    assert again.status_code == 409 and again.json()["detail"] == "already_decided"
    assert len(calls) == 1


def test_approval_rejects_manifest_changed_request(client, google_ready, monkeypatch):
    connection = _connect(client, monkeypatch, "gmail-drafts")
    action = _stage_write(client, connection)
    original_resolve = __import__("brain.connections_api", fromlist=["resolve_tool"]).resolve_tool

    def changed_resolve(db, workspace_id, name):
        resolved = original_resolve(db, workspace_id, name)
        request = resolved.spec.request.model_copy(
            update={"url": "https://gmail.googleapis.com/gmail/v1/users/me/drafts?changed=1"}
        )
        return ResolvedTool(
            manifest=resolved.manifest,
            spec=resolved.spec.model_copy(update={"request": request}),
        )

    monkeypatch.setattr("brain.connections_api.resolve_tool", changed_resolve)
    response = client.post(
        f"/api/v1/staged-actions/{action['id']}/approve",
        headers=OWNER,
    )
    assert response.status_code == 409
    assert response.json()["detail"] == "tool_changed"
    with SessionLocal() as db:
        assert db.get(StagedAction, action["id"]).status == "PENDING"


def test_switching_service_off_blocks_pending_http_approval(client, google_ready, monkeypatch):
    connection = _connect(client, monkeypatch, "gmail-drafts")
    action = _stage_write(client, connection)
    _enable(client, [])
    response = client.post(
        f"/api/v1/staged-actions/{action['id']}/approve",
        headers=OWNER,
    )
    assert response.status_code == 409
    assert response.json()["detail"] == "plugin_not_enabled"


def test_approval_rejects_changed_staged_payload(client, google_ready, monkeypatch):
    connection = _connect(client, monkeypatch, "gmail-drafts")
    action = _stage_write(client, connection)
    with SessionLocal() as db:
        row = db.get(StagedAction, action["id"])
        row.payload_json = json.dumps(
            {"to": ["ana@example.com"], "subject": "Changed", "body": "The plan is ready."}
        )
        db.commit()
    response = client.post(
        f"/api/v1/staged-actions/{action['id']}/approve",
        headers=OWNER,
    )
    assert response.status_code == 409
    assert response.json()["detail"] == "payload_changed"
    with SessionLocal() as db:
        assert db.get(StagedAction, action["id"]).status == "PENDING"


def test_gmail_builder_rejects_header_injection():
    for payload in (
        {"to": ["ana@example.com"], "subject": "Plan\nBcc: other@example.com", "body": "Hi"},
        {"to": ["ana@example.com\nBcc: other@example.com"], "subject": "Plan", "body": "Hi"},
        {"to": ["ana@example.com"], "subject": "Plan", "thread_id": "thread\r\nbad", "body": "Hi"},
    ):
        with pytest.raises(BuilderArgumentError):
            BUILDERS["gmail.draft"](payload)


def test_google_builders_shape_mail_calendar_and_docs_payloads():
    mail = BUILDERS["gmail.message"](
        {"to": ["ana@example.com"], "subject": "Plan", "body": "The plan is ready."}
    )[1]
    raw = base64.urlsafe_b64decode(mail["raw"] + "===")
    assert b"To: ana@example.com" in raw and b"Subject: Plan" in raw
    assert b"The plan is ready." in raw
    calendar = BUILDERS["calendar.event"](
        {
            "summary": "Review",
            "start": "2027-01-01T10:00:00Z",
            "end": "2027-01-01T11:00:00Z",
            "attendees": ["ana@example.com"],
        }
    )[1]
    assert calendar["start"] == {"dateTime": "2027-01-01T10:00:00Z"}
    assert calendar["attendees"] == [{"email": "ana@example.com"}]
    content_type, multipart = BUILDERS["drive.doc"]({"title": "Notes", "content": "Text"})
    assert content_type.startswith("multipart/related; boundary=")
    assert b'"mimeType":"application/vnd.google-apps.document"' in multipart
    assert b"Content-Type: text/plain" in multipart and b"\r\n\r\nText\r\n" in multipart
    first = render(
        load_manifests()["google"].tool("GOOGLE_DOCS_CREATE"),
        {"title": "Notes", "content": "Text"},
    )
    second = render(
        load_manifests()["google"].tool("GOOGLE_DOCS_CREATE"),
        {"title": "Notes", "content": "Text"},
    )
    assert request_digest(first) == request_digest(second)


class _FakeResponse:
    def __init__(self, status=200, chunks=()):
        self.status_code = status
        self.chunks = chunks

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def iter_bytes(self):
        yield from self.chunks


class _FakeClient:
    def __init__(self, *, follow_redirects, timeout, response=None, error=None):
        self.follow_redirects = follow_redirects
        self.timeout = timeout
        self.response = response or _FakeResponse()
        self.error = error
        self.calls = []

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def stream(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        if self.error:
            raise self.error
        return self.response


def test_egress_refuses_undeclared_hosts_and_does_not_follow_redirects(monkeypatch):
    clients = []

    def factory(**kwargs):
        client = _FakeClient(**kwargs, response=_FakeResponse(302))
        clients.append(client)
        return client

    monkeypatch.setattr(egress.httpx, "Client", factory)
    with pytest.raises(egress.EgressRefused, match="host_not_allowed"):
        egress.send(
            "GET", "https://evil.example/path", token=ACCESS, allowed_hosts=("api.example",)
        )
    assert clients == []
    response = egress.send(
        "GET", "https://api.example/path", token=ACCESS, allowed_hosts=("api.example",)
    )
    assert response.status_code == 302
    assert clients[0].follow_redirects is False
    assert len(clients[0].calls) == 1
    assert clients[0].calls[0][2]["headers"]["Authorization"] == f"Bearer {ACCESS}"


def test_egress_limits_response_and_classifies_transport_errors(monkeypatch):
    monkeypatch.setattr(
        egress.httpx,
        "Client",
        lambda **kwargs: _FakeClient(
            **kwargs,
            response=_FakeResponse(chunks=(b"x" * (egress.MAX_RESPONSE_BYTES + 1),)),
        ),
    )
    with pytest.raises(egress.EgressRefused, match="response_too_large"):
        egress.send("GET", "https://api.example/path", token=ACCESS, allowed_hosts=("api.example",))

    def connect_client(**kwargs):
        return _FakeClient(**kwargs, error=httpx.ConnectError("private connection detail"))

    monkeypatch.setattr(egress.httpx, "Client", connect_client)
    with pytest.raises(egress.EgressFailed, match="connect_failed"):
        egress.send("GET", "https://api.example/path", token=ACCESS, allowed_hosts=("api.example",))

    def timeout_client(**kwargs):
        return _FakeClient(**kwargs, error=httpx.ReadTimeout("private timeout detail"))

    monkeypatch.setattr(egress.httpx, "Client", timeout_client)
    with pytest.raises(egress.EgressUnknown, match="outcome_unknown"):
        egress.send("GET", "https://api.example/path", token=ACCESS, allowed_hosts=("api.example",))


def test_staged_action_request_columns_migration_is_idempotent(client):
    assert add_staged_action_request_columns() == []
    assert add_staged_action_request_columns() == []
