from __future__ import annotations

import re

import pytest
from sqlalchemy import func, select

from brain import __version__
from brain.access import ReadScope, resolve_workspace
from brain.credentials import create_api_credential
from brain.database import SessionLocal
from brain.mcp_hosted import build_hosted_mcp
from brain.mcp_server import (
    capture_source_scoped,
    propose_update_scoped,
    scratch_promote_scoped,
    scratch_write_scoped,
)
from brain.models import DEFAULT_WORKSPACE_ID, Knowledge, Proposal, Source
from brain.schemas import WorkspacePolicyUpdate
from brain.services import update_workspace_policy

LIMITED_SCOPES = [
    "brain:read",
    "brain:ask",
    "sources:read",
    "memory:read",
    "graph:read",
]


def test_mcp_owner_capture_never_auto_approves(client, headers):
    with SessionLocal() as db:
        bootstrap = resolve_workspace(db, headers["X-Brain-Token"])
        update_workspace_policy(
            db,
            bootstrap.workspace_id,
            WorkspacePolicyUpdate(
                auto_approve_enabled=True,
                auto_approve_types="belief,lesson,fact,decision",
                auto_approve_max_sensitivity="private",
                require_clean_critic=False,
                require_zero_conflicts=False,
            ),
        )
        key, _ = create_api_credential(
            db, bootstrap.workspace, role="owner", scopes=["sources:write"]
        )
        db.commit()
        access = resolve_workspace(db, key)
        assert access.role == "owner"
        scope = ReadScope.of(access)

    result = capture_source_scoped(
        scope,
        title="Owner capture",
        content="We believe production workloads need reliable distributed backups.",
        scopes_ops=list(access.scopes) if access.scopes else None,
        credential_id=access.credential_id,
    )
    assert result.proposal_count > 0
    assert result.status == "awaiting_review"
    assert result.approved_count == 0
    assert result.knowledge_ids == []
    with SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(Knowledge)) == 0
        assert set(db.scalars(select(Proposal.status))) == {"proposed"}
        assert db.get(Source, result.source_id).sensitivity == "private"


@pytest.mark.parametrize(
    ("maximum", "requested", "expected_error"),
    [
        ("public", None, PermissionError),
        ("private", "internal", ValueError),
        ("internal", "private", ValueError),
    ],
)
def test_mcp_capture_does_not_write_outside_the_read_ceiling(
    client, maximum, requested, expected_error
):
    with pytest.raises(expected_error, match="ceiling"):
        capture_source_scoped(
            ReadScope(DEFAULT_WORKSPACE_ID, "owner", maximum),
            title="Capture at an invalid tier",
            content="The credential should not create any source at an invalid tier.",
            sensitivity=requested,
            scopes_ops=["sources:write"],
        )
    with SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(Source)) == 0


@pytest.fixture
def scoped_admin(client, headers):
    response = client.post(
        "/api/v1/workspaces/default/tokens",
        headers=headers,
        json={
            "name": "scope-limited admin",
            "role": "admin",
            "scopes": LIMITED_SCOPES,
            "max_sensitivity": "private",
        },
    )
    assert response.status_code == 201, response.text
    return {
        "headers": {"X-Brain-Token": response.json()["principal"]},
        "scopes": response.json()["scopes"],
    }


def test_brain_ask_only_key_cannot_list_sources_or_knowledge(client, headers):
    created = client.post(
        "/api/v1/workspaces/default/tokens",
        headers=headers,
        json={"role": "member", "scopes": ["brain:ask"]},
    )
    assert created.status_code == 201, created.text
    key_headers = {"X-Brain-Token": created.json()["principal"]}

    responses = [
        client.get("/api/v1/sources", headers=key_headers),
        client.get("/api/v1/knowledge", headers=key_headers),
    ]
    assert [response.status_code for response in responses] == [403, 403], [
        response.status_code for response in responses
    ]


_RESTRICTED_REQUESTS = [
    pytest.param(
        "POST",
        "/api/v1/workspaces",
        {"json": {"slug": "restricted-workspace", "name": "Restricted Workspace"}},
        "admin",
        id="workspace-create",
    ),
    pytest.param(
        "POST",
        "/api/v1/connectors/x/ingest",
        {"json": {"document_id": "doc", "access_token": "provider-token"}},
        "connectors:manage",
        id="connector-ingest",
    ),
    pytest.param(
        "DELETE",
        "/api/v1/scratchpad/missing-note",
        {},
        "memory:write",
        id="scratchpad-delete",
    ),
    pytest.param(
        "POST",
        "/api/v1/import/chats/preview",
        {"files": {"file": ("chats.json", b"[]", "application/json")}},
        "imports:create",
        id="chat-import-preview",
    ),
    pytest.param(
        "POST",
        "/api/v1/import/chats",
        {
            "files": {"file": ("chats.json", b"[]", "application/json")},
            "data": {"all": "true"},
        },
        "imports:create",
        id="chat-import",
    ),
    pytest.param(
        "POST",
        "/api/v1/sources/missing-source/sync-derived",
        {},
        "sources:write",
        id="sync-derived",
    ),
    pytest.param(
        "POST",
        "/api/v1/sources/missing-source/versions",
        {
            "json": {
                "content": "A replacement source version with sufficient content.",
                "change_note": "Update",
            }
        },
        "sources:write",
        id="source-version",
    ),
    pytest.param(
        "POST",
        "/api/v1/knowledge/missing-knowledge/supersede",
        {
            "json": {
                "statement": "A replacement statement",
                "change_note": "Update",
            }
        },
        "reviews:write",
        id="knowledge-supersede",
    ),
    pytest.param(
        "POST",
        "/api/v1/restore/preview",
        {"json": {"backup": {}}},
        "admin",
        id="restore-preview",
    ),
    pytest.param(
        "POST",
        "/api/v1/restore",
        {"json": {"backup": {}, "confirm_empty_workspace": True}},
        "admin",
        id="restore",
    ),
    pytest.param(
        "POST",
        "/api/v1/transfer/preview",
        {"json": {"backup": {}}},
        "admin",
        id="transfer-preview",
    ),
    pytest.param(
        "POST",
        "/api/v1/transfer",
        {
            "json": {
                "backup": {},
                "confirm_empty_workspace": True,
                "confirm_source_workspace": "source",
            }
        },
        "admin",
        id="transfer",
    ),
    pytest.param(
        "POST",
        "/api/v1/events",
        {"json": {"text": "A message for the Brain.", "addressed": True}},
        "turns:execute",
        id="event-intake",
    ),
    pytest.param(
        "POST",
        "/api/v1/turns/missing-turn/step",
        {"json": {"tool": "search", "summary": "Checked approved knowledge."}},
        "turns:execute",
        id="turn-step",
    ),
    pytest.param(
        "POST",
        "/api/v1/turns/missing-turn/steer",
        {"json": {"note": "Change the investigation direction."}},
        "turns:execute",
        id="turn-steer",
    ),
    pytest.param(
        "POST",
        "/api/v1/turns/missing-turn/suspend",
        {"json": {"proposal_id": "proposal", "question": "Please review this claim."}},
        "turns:execute",
        id="turn-suspend",
    ),
    pytest.param(
        "POST",
        "/api/v1/turns/missing-turn/resume",
        {"json": {"approved": True}},
        "turns:execute",
        id="turn-resume",
    ),
    pytest.param(
        "POST",
        "/api/v1/turns/missing-turn/stop",
        {"json": {"reason": "cancel"}},
        "turns:execute",
        id="turn-stop",
    ),
    pytest.param(
        "PUT",
        "/api/v1/proactivity",
        {"json": {"channel": "#general"}},
        "admin",
        id="proactivity-update",
    ),
    pytest.param(
        "POST",
        "/api/v1/routines/gardening/send",
        {},
        "admin",
        id="gardening-send",
    ),
    pytest.param(
        "POST",
        "/api/v1/unanswered/missing-question/dismiss",
        {},
        "reviews:write",
        id="unanswered-dismiss",
    ),
    pytest.param("GET", "/api/v1/evaluation", {}, "admin", id="jev-evaluation"),
    pytest.param(
        "POST",
        "/api/v1/eval/questions",
        {"json": {"question": "What changed?", "expect_abstain": True}},
        "admin",
        id="eval-question-create",
    ),
    pytest.param(
        "DELETE",
        "/api/v1/eval/questions/missing-question",
        {},
        "admin",
        id="eval-question-delete",
    ),
    pytest.param(
        "POST",
        "/api/v1/eval/run",
        {"json": {}},
        "admin",
        id="eval-run",
    ),
    pytest.param(
        "POST",
        "/v1/memories",
        {"json": {"text": "A private memory created through the Mem0 API."}},
        "memory:write",
        id="mem0-create",
    ),
    pytest.param(
        "DELETE",
        "/v1/memories/missing-memory",
        {},
        "memory:write",
        id="mem0-delete",
    ),
    pytest.param(
        "POST",
        "/api/v1/connections/link",
        {"json": {}},
        "connectors:manage",
        id="connection-link",
    ),
    pytest.param(
        "PUT",
        "/api/v1/connections/app-credentials",
        {"json": {"toolkit_slug": "x", "client_id": "client-id"}},
        "admin",
        id="connection-app-credentials",
    ),
    pytest.param(
        "PATCH",
        "/api/v1/connections/missing-account",
        {"json": {"alias": "account"}},
        "connectors:manage",
        id="connection-rename",
    ),
    pytest.param(
        "POST",
        "/api/v1/oauth/verify",
        {"json": {"session_uri": "single-use-session"}},
        "connectors:manage",
        id="oauth-verify",
    ),
    pytest.param(
        "POST",
        "/api/v1/staged-actions",
        {"json": {"tool_name": "X_CREATE_POST", "account_alias": "account"}},
        "reviews:write",
        id="stage-connection-action",
    ),
    pytest.param(
        "POST",
        "/api/v1/staged-actions/missing-action/approve",
        {},
        "reviews:write",
        id="approve-connection-action",
    ),
    pytest.param(
        "POST",
        "/api/v1/staged-actions/missing-action/reject",
        {},
        "reviews:write",
        id="reject-connection-action",
    ),
]


@pytest.mark.parametrize(("method", "path", "kwargs", "needed_scope"), _RESTRICTED_REQUESTS)
def test_scoped_admin_cannot_run_ungranted_operations(
    client, scoped_admin, method, path, kwargs, needed_scope
):
    response = client.request(method, path, headers=scoped_admin["headers"], **kwargs)

    assert response.status_code == 403, response.text
    assert response.json()["detail"] == f"This credential lacks scope {needed_scope}"


def test_scoped_admin_can_read_private_records(client, headers, scoped_admin):
    source_response = client.post(
        "/api/v1/sources",
        headers=headers,
        json={
            "title": "Private scope fixture",
            "kind": "note",
            "sensitivity": "private",
            "content": (
                "The private acquisition code is vault-731 and must remain confidential "
                "to the leadership board."
            ),
        },
    )
    assert source_response.status_code == 201, source_response.text
    source = source_response.json()
    proposals = client.get("/api/v1/proposals", headers=headers).json()
    proposal = next(row for row in proposals if row["source_id"] == source["id"])
    approved = client.post(
        f"/api/v1/proposals/{proposal['id']}/approve",
        headers=headers,
        json={},
    )
    assert approved.status_code == 200, approved.text
    knowledge = approved.json()

    listed_sources = client.get("/api/v1/sources", headers=scoped_admin["headers"])
    assert listed_sources.status_code == 200, listed_sources.text
    assert any(
        row["id"] == source["id"] and row["sensitivity"] == "private"
        for row in listed_sources.json()
    )

    listed_knowledge = client.get("/api/v1/knowledge", headers=scoped_admin["headers"])
    assert listed_knowledge.status_code == 200, listed_knowledge.text
    assert any(
        row["id"] == knowledge["id"] and "vault-731" in row["statement"]
        for row in listed_knowledge.json()
    )

    search = client.get(
        "/api/v1/search",
        headers=scoped_admin["headers"],
        params={"q": "vault-731"},
    )
    assert search.status_code == 200, search.text
    assert any(row["id"] == knowledge["id"] for row in search.json())

    answer = client.post(
        "/api/v1/chat",
        headers=scoped_admin["headers"],
        json={"question": "What is the private acquisition code?"},
    )
    assert answer.status_code == 200, answer.text
    assert any(
        citation["knowledge_id"] == knowledge["id"] for citation in answer.json()["citations"]
    )


def test_unrestricted_admin_key_passes_a_guarded_endpoint(client, headers):
    created = client.post(
        "/api/v1/workspaces/default/tokens",
        headers=headers,
        json={"name": "unrestricted admin", "role": "admin"},
    )
    assert created.status_code == 201, created.text

    response = client.post(
        "/api/v1/workspaces",
        headers={"X-Brain-Token": created.json()["principal"]},
        json={"slug": "unrestricted-workspace", "name": "Unrestricted Workspace"},
    )
    assert response.status_code == 201, response.text


@pytest.mark.parametrize(
    ("tool_name", "needed_scope", "write"),
    [
        pytest.param(
            "capture_source",
            "sources:write",
            lambda scope, scopes: capture_source_scoped(
                scope,
                title="MCP source",
                content="A source captured by the hosted MCP integration.",
                scopes_ops=scopes,
            ),
            id="capture-source",
        ),
        pytest.param(
            "propose_update",
            "sources:write",
            lambda scope, scopes: propose_update_scoped(
                scope,
                knowledge_id="missing-knowledge",
                statement="A corrected statement for review.",
                reason="The evidence changed.",
                evidence="This evidence is long enough to pass request validation.",
                scopes_ops=scopes,
            ),
            id="propose-update",
        ),
        pytest.param(
            "scratch_write",
            "memory:write",
            lambda scope, scopes: scratch_write_scoped(
                scope,
                content="A working note for the hosted agent.",
                scopes_ops=scopes,
            ),
            id="scratch-write",
        ),
        pytest.param(
            "scratch_promote",
            "sources:write",
            lambda scope, scopes: scratch_promote_scoped(
                scope,
                note_id="missing-note",
                scopes_ops=scopes,
            ),
            id="scratch-promote",
        ),
    ],
)
def test_hosted_mcp_write_tools_require_operation_scopes(
    client, scoped_admin, tool_name, needed_scope, write
):
    scope = ReadScope(DEFAULT_WORKSPACE_ID, "admin", "private")

    with pytest.raises(
        PermissionError,
        match=re.escape(f"This credential lacks scope {needed_scope}"),
    ):
        write(scope, scoped_admin["scopes"])


def test_hosted_mcp_server_info_uses_brain_version(client):
    assert build_hosted_mcp().version == __version__
