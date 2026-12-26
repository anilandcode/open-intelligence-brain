from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from openbrain.client import Brain, BrainError
from sqlalchemy import create_engine, func, inspect, select, text

from brain.access import (
    ReadScope,
    allowed_sensitivities,
    grant_workspace,
    resolve_workspace,
    token_preview,
)
from brain.database import SessionLocal
from brain.mcp_oauth import (
    ACCESS_TOKEN_TTL_SECONDS,
    SCOPE_DEFAULT,
    BrainOAuthProvider,
    BrainTokenVerifier,
    McpOAuthCode,
    McpOAuthPending,
    McpOAuthTokenRow,
    TokenError,
    _hash_secret,
    resolve_brain_principal,
)
from brain.models import (
    DEFAULT_WORKSPACE_ID,
    ApiCredential,
    KnowledgeRevision,
    Proposal,
    UnansweredQuestion,
    Workspace,
    new_id,
)
from brain.usage import UsageEvent

OWNER = {"X-Brain-Token": "test-token"}
PUBLIC_BODY = (
    "The public launch schedule is lighthouse-2030 and the company shares this plan openly."
)
INTERNAL_BODY = (
    "The internal billing migration is scheduled for the third quarter after dependency review."
)
PRIVATE_BODY = "The private acquisition code is vault-731 and must remain confidential to the leadership board."


def _mint(client, *, role="member", max_sensitivity="public", scopes=None, name="reader"):
    response = client.post(
        "/api/v1/workspaces/default/tokens",
        headers=OWNER,
        json={
            "role": role,
            "name": name,
            "max_sensitivity": max_sensitivity,
            "scopes": scopes or ["brain:read", "brain:ask", "sources:read", "reviews:read"],
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def _source(client, title: str, body: str, sensitivity: str) -> tuple[str, str, str]:
    response = client.post(
        "/api/v1/sources",
        headers=OWNER,
        json={
            "title": title,
            "kind": "note",
            "sensitivity": sensitivity,
            "content": body,
        },
    )
    assert response.status_code == 201, response.text
    source_id = response.json()["id"]
    proposals = client.get("/api/v1/proposals", headers=OWNER).json()
    matching = [p for p in proposals if p["source_id"] == source_id and p["status"] == "proposed"]
    assert matching
    approved = client.post(f"/api/v1/proposals/{matching[0]['id']}/approve", headers=OWNER, json={})
    assert approved.status_code == 200, approved.text
    item = approved.json()
    return source_id, item["id"], item["statement"]


def test_hashed_admin_workspace_discovery_stays_bound_to_credential(client, monkeypatch):
    created = client.post(
        "/api/v1/workspaces/default/tokens",
        headers=OWNER,
        json={"name": "workspace manager", "role": "admin", "scopes": ["admin"]},
    )
    assert created.status_code == 201, created.text
    principal = created.json()["principal"]
    headers = {"X-Brain-Token": principal}

    workspace = client.post(
        "/api/v1/workspaces",
        headers=headers,
        json={"slug": "review-boundary", "name": "Review Boundary"},
    )
    assert workspace.status_code == 201, workspace.text

    listed_workspaces = client.get("/api/v1/workspaces", headers=headers)
    assert listed_workspaces.status_code == 200, listed_workspaces.text
    assert [row["slug"] for row in listed_workspaces.json()] == ["default"]

    brain = Brain(api_key=principal)
    calls = []

    def request(method, path, data=None, params=None, headers=None):
        calls.append((method, path))
        request_headers = {"X-Brain-Token": principal}
        request_headers.update(headers or {})
        kwargs = {"headers": request_headers}
        if params is not None:
            kwargs["params"] = params
        if data is not None:
            kwargs["json"] = data
        response = client.request(method, path, **kwargs)
        if response.status_code >= 400:
            raise BrainError(
                f"HTTP {response.status_code}: {response.text}",
                status_code=response.status_code,
                detail=response.json(),
            )
        return response.json() if response.content else None

    monkeypatch.setattr(brain, "_request", request)
    listed_tokens = brain.list_tokens()
    assert any(row["name"] == "workspace manager" for row in listed_tokens)
    assert calls == [
        ("GET", "/api/v1/workspaces"),
        ("GET", "/api/v1/workspaces/default/tokens"),
    ]


def _oauth_row(
    *,
    credential_id: str | None,
    token: str,
    refresh: str,
    workspace_id: str,
    principal_preview: str = "brn_live_preview",
    max_sensitivity: str | None = "public",
) -> McpOAuthTokenRow:
    expires = datetime.now(UTC) + timedelta(seconds=ACCESS_TOKEN_TTL_SECONDS)
    return McpOAuthTokenRow(
        token_hash=_hash_secret(token),
        refresh_hash=_hash_secret(refresh),
        client_id="test-mcp-client",
        scopes_json=json.dumps([SCOPE_DEFAULT]),
        resource="http://127.0.0.1:8000/mcp",
        workspace_id=workspace_id,
        role="member",
        principal_preview=principal_preview,
        scopes_ops_json=json.dumps(["brain:read"]),
        credential_id=credential_id,
        max_sensitivity=max_sensitivity,
        expires_at=expires,
        refresh_expires_at=expires + timedelta(days=30),
    )


def test_role_and_credential_sensitivity_ceilings_intersect():
    assert allowed_sensitivities("owner", "public") == {"public"}
    assert allowed_sensitivities("member", "private") == {"public", "internal"}
    assert allowed_sensitivities("member", None) == {"public", "internal"}
    assert allowed_sensitivities("owner", "invalid") == set()


def test_public_credential_ceiling_covers_rest_mem0_mcp_chat_and_export(client):
    public_source, public_id, _ = _source(client, "Public launch", PUBLIC_BODY, "public")
    internal_source, internal_id, _ = _source(client, "Internal plan", INTERNAL_BODY, "internal")
    private_source, private_id, private_statement = _source(
        client, "PRIVATE_TITLE_DO_NOT_EXPOSE", PRIVATE_BODY, "private"
    )
    created = _mint(
        client,
        max_sensitivity="public",
        scopes=[
            "brain:read",
            "brain:ask",
            "sources:read",
            "reviews:read",
            "memory:read",
            "memory:write",
            "graph:read",
            "admin",
        ],
    )
    public_key = created["principal"]
    agent_headers = {"X-Brain-Token": public_key}

    assert created["max_sensitivity"] == "public"
    listed = client.get("/api/v1/workspaces/default/tokens", headers=OWNER).json()
    row = next(item for item in listed if item["id"] == created["id"])
    assert row["max_sensitivity"] == "public"
    with SessionLocal() as db:
        credential = db.get(ApiCredential, created["id"])
        assert credential is not None
        assert credential.max_sensitivity == "public"

    sources = client.get("/api/v1/sources", headers=agent_headers)
    assert sources.status_code == 200
    assert {item["id"] for item in sources.json()} == {public_source}

    knowledge = client.get("/api/v1/knowledge", headers=agent_headers)
    assert knowledge.status_code == 200
    assert {item["id"] for item in knowledge.json()} == {public_id}
    private_search = client.get(
        "/api/v1/search", headers=agent_headers, params={"q": private_statement}
    )
    assert private_search.status_code == 200
    assert all(item["id"] != private_id for item in private_search.json())
    assert private_statement not in private_search.text

    private_revisions = client.get(
        f"/api/v1/knowledge/{private_id}/revisions", headers=agent_headers
    )
    assert private_revisions.status_code == 404
    assert client.get(f"/v1/memories/{private_id}", headers=agent_headers).status_code == 404
    assert client.delete(f"/v1/memories/{private_id}", headers=agent_headers).status_code == 404
    mem0_list = client.get("/v1/memories", headers=agent_headers)
    assert mem0_list.status_code == 200
    assert {item["id"] for item in mem0_list.json()} == {public_id}

    chat = client.post(
        "/api/v1/chat",
        headers=agent_headers,
        json={"question": f"What is the {private_statement}"},
    )
    assert chat.status_code == 200, chat.text
    assert all(citation["knowledge_id"] != private_id for citation in chat.json()["citations"])

    mcp = client.post(
        "/api/v1/mcp/call",
        headers=agent_headers,
        json={"tool": "search_brain", "params": {"query": "vault-731"}},
    )
    assert mcp.status_code == 200, mcp.text
    assert all(item["knowledge_id"] != private_id for item in mcp.json()["result"]["items"])
    assert private_id not in mcp.text
    assert PRIVATE_BODY not in mcp.text

    conflict_source = client.post(
        "/api/v1/sources",
        headers=OWNER,
        json={
            "title": "Public proposal",
            "kind": "note",
            "sensitivity": "public",
            "content": "The public lighthouse team shares its quarterly schedule with participating departments.",
        },
    )
    assert conflict_source.status_code == 201, conflict_source.text
    conflict_source_id = conflict_source.json()["id"]
    with SessionLocal() as db:
        public_proposal = db.scalar(
            select(Proposal).where(Proposal.source_id == conflict_source_id)
        )
        assert public_proposal is not None
        public_proposal.conflict_with_id = private_id
        public_proposal.conflict_note = f"Conflicts with {private_id}: PRIVATE_TITLE_DO_NOT_EXPOSE"
        public_proposal_id = public_proposal.id
        db.commit()
    proposals = client.get("/api/v1/proposals", headers=agent_headers).json()
    proposal_view = next(item for item in proposals if item["id"] == public_proposal_id)
    assert proposal_view["conflict_with_id"] is None
    assert proposal_view["conflict_note"] is None
    assert private_id not in str(proposal_view)

    with SessionLocal() as db:
        access = resolve_workspace(db, public_key)
        scope = ReadScope.of(access)
    from brain.mcp_server import list_pending_reviews_scoped

    mcp_reviews = list_pending_reviews_scoped(100, scope)
    mcp_proposal = next(
        item for item in mcp_reviews.items if item.proposal_id == public_proposal_id
    )
    assert mcp_proposal.conflict_with_id is None
    assert mcp_proposal.conflict_note is None

    writer_key = _mint(
        client,
        max_sensitivity="public",
        scopes=["brain:read", "sources:write", "sources:read", "reviews:read"],
    )["principal"]
    limited_source = client.post(
        "/api/v1/sources",
        headers={"X-Brain-Token": writer_key},
        json={
            "title": "Public conflict probe",
            "kind": "note",
            "sensitivity": "public",
            "content": "The private acquisition code is not vault-731 and will be changed by the public committee.",
        },
    )
    assert limited_source.status_code == 201, limited_source.text
    with SessionLocal() as db:
        generated_proposal = db.scalar(
            select(Proposal).where(Proposal.source_id == limited_source.json()["id"])
        )
        assert generated_proposal is not None
        assert generated_proposal.conflict_with_id is None

    overview = client.get("/api/v1/overview", headers=agent_headers)
    assert overview.status_code == 200
    assert "PRIVATE_TITLE_DO_NOT_EXPOSE" not in overview.text
    export = client.get("/api/v1/export", headers=agent_headers)
    assert export.status_code == 200, export.text
    body = export.json()
    assert {item["id"] for item in body["sources"]} == {
        public_source,
        conflict_source_id,
        limited_source.json()["id"],
    }
    exported_proposal = next(item for item in body["proposals"] if item["id"] == public_proposal_id)
    assert exported_proposal["conflict_with_id"] is None
    assert exported_proposal["conflict_note"] is None
    assert "PRIVATE_TITLE_DO_NOT_EXPOSE" not in export.text
    assert private_source not in export.text
    assert internal_source not in export.text
    assert internal_id not in export.text

    with SessionLocal() as db:
        principal = resolve_brain_principal(db, public_key)
    assert principal.max_sensitivity == "public"
    assert principal.credential_id == created["id"]

    from mcp.server.auth.middleware.auth_context import auth_context_var
    from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser

    from brain.mcp_hosted import _caller_identity
    from brain.mcp_oauth import access_token_from_principal
    from brain.mcp_server import search_brain_scoped

    access_token = access_token_from_principal(
        token=public_key,
        client_id="brain-api-key",
        principal=principal,
        scopes=[SCOPE_DEFAULT],
        expires_at=None,
        resource="http://127.0.0.1:8000/mcp",
    )
    context_token = auth_context_var.set(AuthenticatedUser(access_token))
    try:
        hosted_scope, _, hosted_actor = _caller_identity()
        assert hosted_scope.max_sensitivity == "public"
        assert hosted_actor == principal.principal_preview
        hosted_result = search_brain_scoped(
            private_statement,
            8,
            hosted_scope,
            actor=hosted_actor,
        )
        assert all(item.knowledge_id != private_id for item in hosted_result.items)
        assert all(PRIVATE_BODY not in str(item) for item in hosted_result.items)
    finally:
        auth_context_var.reset(context_token)

    member_wide_ceiling = _mint(
        client,
        role="member",
        max_sensitivity="private",
        scopes=["brain:read", "sources:read"],
    )
    capped_sources = client.get(
        "/api/v1/sources", headers={"X-Brain-Token": member_wide_ceiling["principal"]}
    )
    assert capped_sources.status_code == 200
    assert {item["id"] for item in capped_sources.json()} == {
        public_source,
        internal_source,
        conflict_source_id,
        limited_source.json()["id"],
    }


def _enable_zero_conflict_auto_approval(client):
    from brain.services import get_or_create_workspace_policy

    with SessionLocal() as db:
        policy = get_or_create_workspace_policy(db, "ws_default")
        policy.capture_approval_mode = "auto_approve_all"
        policy.auto_approve_enabled = True
        policy.auto_approve_types = "belief,lesson,fact,decision"
        policy.auto_approve_max_sensitivity = "private"
        policy.require_clean_critic = False
        policy.require_zero_conflicts = True
        db.commit()


def test_public_ceiling_capture_cannot_auto_approve_with_partial_conflict_view(client):
    _source(
        client,
        "Internal monorepo decision",
        "We should always use a monorepo for our core backend services and shared libraries.",
        "internal",
    )
    _enable_zero_conflict_auto_approval(client)
    writer = _mint(
        client,
        role="admin",
        max_sensitivity="public",
        scopes=["sources:write"],
    )
    capture = client.post(
        "/api/v1/sources",
        headers={"X-Brain-Token": writer["principal"]},
        json={
            "title": "Public monorepo disagreement",
            "kind": "note",
            "sensitivity": "public",
            "content": "We should not use a monorepo for our core backend services and shared libraries.",
        },
    )
    assert capture.status_code == 201, capture.text
    proposals = client.get("/api/v1/proposals", headers=OWNER).json()
    proposal = next(item for item in proposals if item["source_id"] == capture.json()["id"])
    assert proposal["status"] == "proposed"
    assert proposal["conflict_with_id"] is None


def test_owner_capture_detects_internal_conflict_before_auto_approval(client):
    _, canonical_id, _ = _source(
        client,
        "Internal monorepo decision",
        "We should always use a monorepo for our core backend services and shared libraries.",
        "internal",
    )
    _enable_zero_conflict_auto_approval(client)
    capture = client.post(
        "/api/v1/sources",
        headers=OWNER,
        json={
            "title": "Owner monorepo disagreement",
            "kind": "note",
            "sensitivity": "internal",
            "content": "We should not use a monorepo for our core backend services and shared libraries.",
        },
    )
    assert capture.status_code == 201, capture.text
    proposals = client.get("/api/v1/proposals", headers=OWNER).json()
    proposal = next(item for item in proposals if item["source_id"] == capture.json()["id"])
    assert proposal["status"] == "proposed"
    assert proposal["conflict_with_id"] == canonical_id


def test_private_draft_data_is_not_visible_to_a_limited_key(client):
    _, private_id, _ = _source(client, "Private note", PRIVATE_BODY, "private")
    created = client.post("/api/v1/studio/drafts", headers=OWNER, json={"title": "Private brief"})
    assert created.status_code == 201, created.text
    draft_id = created.json()["id"]
    section = client.post(
        f"/api/v1/studio/drafts/{draft_id}/sections",
        headers=OWNER,
        json={"title": "Leadership", "content": "vault-731", "knowledge_ids": [private_id]},
    )
    assert section.status_code == 201, section.text

    public_key = _mint(client)["principal"]
    agent_headers = {"X-Brain-Token": public_key}
    assert client.get("/api/v1/studio/drafts", headers=agent_headers).json() == []
    assert client.get(f"/api/v1/studio/drafts/{draft_id}", headers=agent_headers).status_code == 404
    assemble = client.post(
        "/api/v1/studio/drafts/assemble",
        headers=agent_headers,
        json={"title": "Agent brief", "knowledge_ids": [private_id]},
    )
    assert assemble.status_code == 403


def test_revision_reads_filter_each_revision_source(client):
    _, public_id, _ = _source(client, "Public revision", PUBLIC_BODY, "public")
    private_source, _, _ = _source(client, "Private revision", PRIVATE_BODY, "private")
    with SessionLocal() as db:
        revision = db.scalar(
            select(KnowledgeRevision).where(KnowledgeRevision.knowledge_id == public_id)
        )
        assert revision is not None
        revision.source_id = private_source
        db.commit()

    public_key = _mint(
        client,
        scopes=["brain:read", "sources:read", "reviews:read", "admin"],
    )["principal"]
    headers = {"X-Brain-Token": public_key}
    revisions = client.get(f"/api/v1/knowledge/{public_id}/revisions", headers=headers)
    assert revisions.status_code == 200
    assert revisions.json() == []

    export = client.get("/api/v1/export", headers=headers)
    assert export.status_code == 200
    assert export.json()["knowledge_revisions"] == []

    from brain.mcp_server import get_knowledge_scoped

    with SessionLocal() as db:
        scope = ReadScope.of(resolve_workspace(db, public_key))
    item = get_knowledge_scoped(public_id, scope)
    assert item.revisions == []


def test_agent_activity_is_attributed_filterable_and_scope_limited(client):
    _, public_id, public_statement = _source(client, "Public activity", PUBLIC_BODY, "public")
    _, private_id, private_statement = _source(client, "Private activity", PRIVATE_BODY, "private")
    member_key = _mint(
        client,
        max_sensitivity="public",
        scopes=[
            "brain:read",
            "brain:ask",
            "sources:read",
            "reviews:read",
            "memory:read",
            "graph:read",
        ],
        name="activity-reader",
    )["principal"]
    member_headers = {"X-Brain-Token": member_key}
    with SessionLocal() as db:
        before = db.scalar(select(func.count(UsageEvent.id))) or 0

    listed = client.get("/api/v1/knowledge", headers=member_headers)
    assert listed.status_code == 200
    with SessionLocal() as db:
        assert (db.scalar(select(func.count(UsageEvent.id))) or 0) == before

    query = " ".join(public_statement.split()[:6])
    search = client.get("/api/v1/search", headers=member_headers, params={"q": query})
    assert search.status_code == 200
    knowledge_search = client.get("/api/v1/knowledge", headers=member_headers, params={"q": query})
    assert knowledge_search.status_code == 200
    answer = client.post(
        "/api/v1/chat",
        headers=member_headers,
        json={"question": f"What do we know about {query}?"},
    )
    assert answer.status_code == 200
    mcp = client.post(
        "/api/v1/mcp/call",
        headers=member_headers,
        json={"tool": "search_brain", "params": {"query": query}},
    )
    assert mcp.status_code == 200

    with SessionLocal() as db:
        resolved = resolve_workspace(db, member_key)
        safe_actor = resolved.actor_id
        assert safe_actor and member_key not in safe_actor
        scope = ReadScope.of(resolved)
    from brain.mcp_server import search_brain_scoped

    stdio_result = search_brain_scoped(query, 8, scope)
    assert stdio_result.items
    hosted_result = search_brain_scoped(query, 8, scope, actor="hosted-agent-preview")
    assert hosted_result.items

    owner_private_search = client.get(
        "/api/v1/search", headers=OWNER, params={"q": private_statement}
    )
    assert owner_private_search.status_code == 200
    owner_public_search = client.get("/api/v1/search", headers=OWNER, params={"q": query})
    assert owner_public_search.status_code == 200
    assert public_id in {item["id"] for item in owner_public_search.json()}
    member_activity = client.get("/api/v1/agents/activity", headers=member_headers)
    assert member_activity.status_code == 403

    admin_key = _mint(
        client,
        role="admin",
        max_sensitivity="public",
        scopes=["admin", "brain:read"],
    )["principal"]
    activity_headers = {"X-Brain-Token": admin_key}
    response = client.get(
        "/api/v1/agents/activity", headers=activity_headers, params={"limit": 500}
    )
    assert response.status_code == 200, response.text
    events = response.json()
    assert events
    assert all(item["knowledge_id"] == public_id for item in events)
    assert all(item["statement"] == public_statement for item in events)
    assert all(item["query"] is None for item in events)
    actors = {item["actor"] for item in events}
    assert safe_actor in actors
    assert "local-mcp" in actors
    assert "hosted-agent-preview" in actors
    assert "owner" in actors
    assert member_key not in str(events)
    listed_tokens = client.get("/api/v1/workspaces/default/tokens", headers=OWNER).json()
    key_row = next(row for row in listed_tokens if row["name"] == "activity-reader")
    assert key_row["principal_preview"] == safe_actor
    assert any(item["actor"] == key_row["principal_preview"] for item in events)

    filtered = client.get(
        "/api/v1/agents/activity",
        headers=activity_headers,
        params={"actor": "hosted-agent-preview"},
    )
    assert filtered.status_code == 200
    assert filtered.json()
    assert {item["actor"] for item in filtered.json()} == {"hosted-agent-preview"}

    unrestricted = client.get("/api/v1/agents/activity", headers=OWNER)
    assert unrestricted.status_code == 200
    assert any(
        item["actor"] == "owner" and item["knowledge_id"] == private_id
        for item in unrestricted.json()
    )
    assert any(item["query"] for item in unrestricted.json())
    invalid_limit = client.get("/api/v1/agents/activity", headers=OWNER, params={"limit": 501})
    assert invalid_limit.status_code == 422


def test_token_minting_cannot_exceed_callers_role_ceiling_or_scopes(client):
    admin = client.post(
        "/api/v1/workspaces/default/tokens",
        headers=OWNER,
        json={
            "name": "limited administrator",
            "role": "admin",
            "max_sensitivity": "public",
            "scopes": ["admin", "brain:read"],
        },
    )
    assert admin.status_code == 201, admin.text
    headers = {"X-Brain-Token": admin.json()["principal"]}
    token_url = "/api/v1/workspaces/default/tokens"

    role_escalation = client.post(
        token_url,
        headers=headers,
        json={"name": "owner escalation", "role": "owner", "scopes": ["brain:read"]},
    )
    assert role_escalation.status_code == 403
    assert role_escalation.json()["detail"] == "Requested role exceeds your role"

    sensitivity_escalation = client.post(
        token_url,
        headers=headers,
        json={
            "name": "internal escalation",
            "role": "member",
            "max_sensitivity": "internal",
            "scopes": ["brain:read"],
        },
    )
    assert sensitivity_escalation.status_code == 403
    assert sensitivity_escalation.json()["detail"] == (
        "Requested sensitivity exceeds your effective ceiling"
    )

    inherited_ceiling = client.post(
        token_url,
        headers=headers,
        json={"name": "inherited ceiling", "role": "member", "scopes": ["brain:read"]},
    )
    assert inherited_ceiling.status_code == 201, inherited_ceiling.text
    assert inherited_ceiling.json()["max_sensitivity"] == "public"

    unrestricted_scopes = client.post(
        token_url,
        headers=headers,
        json={"name": "unrestricted child", "role": "member"},
    )
    assert unrestricted_scopes.status_code == 403
    assert unrestricted_scopes.json()["detail"] == (
        "Requested scopes must be a non-null subset of your credential scopes"
    )

    broader_scopes = client.post(
        token_url,
        headers=headers,
        json={
            "name": "broader child",
            "role": "member",
            "scopes": ["brain:read", "sources:write"],
        },
    )
    assert broader_scopes.status_code == 403
    assert broader_scopes.json()["detail"] == (
        "Requested scopes must be a non-null subset of your credential scopes"
    )


def test_ambiguous_oauth_backfill_deletes_unlinked_rows(client):
    from brain.migrate import backfill_mcp_oauth_credential_links

    first = _mint(client, max_sensitivity="public")
    second = _mint(client, max_sensitivity="internal")
    token = "ambiguous-legacy-access"
    preview = ""
    with SessionLocal() as db:
        first_credential = db.get(ApiCredential, first["id"])
        second_credential = db.get(ApiCredential, second["id"])
        assert first_credential is not None
        assert second_credential is not None
        second_credential.key_prefix = first_credential.key_prefix
        preview = token_preview(first_credential.key_prefix)
        db.add(
            _oauth_row(
                credential_id=None,
                token=token,
                refresh="ambiguous-legacy-refresh",
                workspace_id=first["workspace_id"],
                principal_preview=preview,
                max_sensitivity=None,
            )
        )
        db.add(
            McpOAuthCode(
                code="ambiguous-legacy-code",
                client_id="test-mcp-client",
                code_challenge="challenge",
                redirect_uri="http://127.0.0.1/callback",
                redirect_uri_provided_explicitly=1,
                scopes_json=json.dumps([SCOPE_DEFAULT]),
                resource="http://127.0.0.1:8000/mcp",
                workspace_id=first["workspace_id"],
                role="member",
                principal_preview=preview,
                scopes_ops_json=json.dumps(["brain:read"]),
                credential_id=None,
                max_sensitivity=None,
                expires_at=datetime.now(UTC) + timedelta(minutes=5),
            )
        )
        db.commit()

    assert backfill_mcp_oauth_credential_links() == 0
    with SessionLocal() as db:
        assert db.get(McpOAuthTokenRow, _hash_secret(token)) is None
        assert db.get(McpOAuthCode, "ambiguous-legacy-code") is None
    verifier = BrainTokenVerifier(resource_url="http://127.0.0.1:8000/mcp")
    assert asyncio.run(verifier.verify_token(token)) is None


def test_admin_ceiling_does_not_reveal_unscoped_evaluation_data(client):
    key = _mint(
        client,
        role="admin",
        max_sensitivity="public",
        scopes=["admin", "brain:read"],
    )["principal"]
    response = client.get("/api/v1/eval/questions", headers={"X-Brain-Token": key})
    assert response.status_code == 403
    assert "sensitivity ceiling" in response.json()["detail"]


def test_admin_public_ceiling_hides_unanswered_data_from_today(client):
    question = "PRIVATE_UNANSWERED_DO_NOT_EXPOSE"
    with SessionLocal() as db:
        db.add(
            UnansweredQuestion(
                id=new_id("unq"),
                workspace_id=DEFAULT_WORKSPACE_ID,
                key=question.lower(),
                question=question,
            )
        )
        db.commit()

    key = _mint(
        client,
        role="admin",
        max_sensitivity="public",
        scopes=["admin", "brain:read"],
    )["principal"]
    today = client.get("/api/v1/today", headers={"X-Brain-Token": key})
    assert today.status_code == 200
    assert question not in today.text
    assert "unanswered" not in {item["key"] for item in today.json()["items"]}
    assert today.json()["top_unanswered"] == []


@pytest.mark.parametrize("state", ["missing", "revoked", "expired"])
def test_oauth_access_and_refresh_reject_inactive_credentials(client, state):
    key = _mint(client)
    credential_id = key["id"] if state != "missing" else "key_does_not_exist"
    with SessionLocal() as db:
        if state in ("revoked", "expired"):
            credential = db.get(ApiCredential, credential_id)
            assert credential is not None
            if state == "revoked":
                credential.revoked_at = datetime.now(UTC)
            else:
                credential.expires_at = datetime.now(UTC) - timedelta(hours=1)
        db.add(
            _oauth_row(
                credential_id=credential_id,
                token=f"access-{state}",
                refresh=f"refresh-{state}",
                workspace_id=key["workspace_id"],
            )
        )
        db.commit()

    verifier = BrainTokenVerifier(resource_url="http://127.0.0.1:8000/mcp")
    assert asyncio.run(verifier.verify_token(f"access-{state}")) is None

    provider = BrainOAuthProvider(
        public_base_url="http://127.0.0.1:8000",
        resource_url="http://127.0.0.1:8000/mcp",
    )
    with pytest.raises(TokenError):
        asyncio.run(
            provider.exchange_refresh_token(
                SimpleNamespace(client_id="test-mcp-client"),
                SimpleNamespace(token=f"refresh-{state}"),
                [],
            )
        )


def test_revoking_a_key_deletes_linked_oauth_rows_and_invalidates_access(client, headers):
    key = _mint(client)
    access_secret = "linked-access-secret"
    refresh_secret = "linked-refresh-secret"
    with SessionLocal() as db:
        db.add(
            _oauth_row(
                credential_id=key["id"],
                token=access_secret,
                refresh=refresh_secret,
                workspace_id=key["workspace_id"],
            )
        )
        db.add(
            McpOAuthCode(
                code="linked-code",
                client_id="test-mcp-client",
                code_challenge="challenge",
                redirect_uri="http://127.0.0.1/callback",
                redirect_uri_provided_explicitly=1,
                scopes_json=json.dumps([SCOPE_DEFAULT]),
                resource="http://127.0.0.1:8000/mcp",
                workspace_id=key["workspace_id"],
                role="member",
                principal_preview="brn_live_preview",
                scopes_ops_json=json.dumps(["brain:read"]),
                credential_id=key["id"],
                max_sensitivity="public",
                expires_at=datetime.now(UTC) + timedelta(minutes=5),
            )
        )
        db.add(
            McpOAuthPending(
                id="linked-pending",
                client_id="test-mcp-client",
                params_json="{}",
                credential_id=key["id"],
                max_sensitivity="public",
                expires_at=datetime.now(UTC) + timedelta(minutes=5),
            )
        )
        db.commit()

    verifier = BrainTokenVerifier(resource_url="http://127.0.0.1:8000/mcp")
    access = asyncio.run(verifier.verify_token(access_secret))
    assert access is not None
    assert access.claims["max_sensitivity"] == "public"
    assert access.claims["credential_id"] == key["id"]

    revoked = client.delete(f"/api/v1/workspaces/default/tokens/{key['id']}", headers=headers)
    assert revoked.status_code == 204, revoked.text
    assert asyncio.run(verifier.verify_token(access_secret)) is None
    with SessionLocal() as db:
        assert db.get(McpOAuthTokenRow, _hash_secret(access_secret)) is None
        assert db.scalar(select(McpOAuthCode).where(McpOAuthCode.code == "linked-code")) is None
        assert (
            db.scalar(select(McpOAuthPending).where(McpOAuthPending.id == "linked-pending")) is None
        )


def test_legacy_oauth_rows_backfill_credential_links_and_revoke(client, headers):
    from brain.migrate import backfill_mcp_oauth_credential_links, backfill_mcp_oauth_grant_links

    key = _mint(client, max_sensitivity="public")
    linked_access = "legacy-linked-access"
    legacy_access = "legacy-grant-access"
    legacy_principal = "legacy-grant-principal"
    with SessionLocal() as db:
        credential = db.get(ApiCredential, key["id"])
        workspace = db.get(Workspace, key["workspace_id"])
        assert credential is not None
        assert workspace is not None
        hashed_preview = token_preview(credential.key_prefix)
        legacy_grant = grant_workspace(db, workspace, legacy_principal, role="member")
        assert legacy_grant is not None
        legacy_grant_id = legacy_grant.id
        legacy_preview = token_preview(legacy_principal)
        db.add(
            _oauth_row(
                credential_id=None,
                token=linked_access,
                refresh="legacy-linked-refresh",
                workspace_id=key["workspace_id"],
                principal_preview=hashed_preview,
                max_sensitivity=None,
            )
        )
        db.add(
            _oauth_row(
                credential_id=None,
                token=legacy_access,
                refresh="legacy-grant-refresh",
                workspace_id=key["workspace_id"],
                principal_preview=legacy_preview,
                max_sensitivity=None,
            )
        )
        for code, preview in (
            ("legacy-linked-code", hashed_preview),
            ("legacy-grant-code", legacy_preview),
        ):
            db.add(
                McpOAuthCode(
                    code=code,
                    client_id="test-mcp-client",
                    code_challenge="challenge",
                    redirect_uri="http://127.0.0.1/callback",
                    redirect_uri_provided_explicitly=1,
                    scopes_json=json.dumps([SCOPE_DEFAULT]),
                    resource="http://127.0.0.1:8000/mcp",
                    workspace_id=key["workspace_id"],
                    role="member",
                    principal_preview=preview,
                    scopes_ops_json=json.dumps(["brain:read"]),
                    credential_id=None,
                    max_sensitivity=None,
                    expires_at=datetime.now(UTC) + timedelta(minutes=5),
                )
            )
        db.commit()

    assert backfill_mcp_oauth_credential_links() == 2
    assert backfill_mcp_oauth_credential_links() == 0
    with SessionLocal() as db:
        linked = db.get(McpOAuthTokenRow, _hash_secret(linked_access))
        legacy = db.get(McpOAuthTokenRow, _hash_secret(legacy_access))
        linked_code = db.get(McpOAuthCode, "legacy-linked-code")
        legacy_code = db.get(McpOAuthCode, "legacy-grant-code")
        assert linked is not None
        assert linked.credential_id == key["id"]
        assert linked.max_sensitivity == "public"
        assert legacy is not None
        assert legacy.credential_id is None
        assert linked_code is not None
        assert linked_code.credential_id == key["id"]
        assert linked_code.max_sensitivity == "public"
        assert legacy_code is not None
        assert legacy_code.credential_id is None

    verifier = BrainTokenVerifier(resource_url="http://127.0.0.1:8000/mcp")
    assert asyncio.run(verifier.verify_token(linked_access)) is not None
    # Unlinked legacy-grant rows are refused until linked to their live grant.
    assert asyncio.run(verifier.verify_token(legacy_access)) is None
    assert backfill_mcp_oauth_grant_links() == 2
    assert asyncio.run(verifier.verify_token(legacy_access)) is not None
    revoked = client.delete(f"/api/v1/workspaces/default/tokens/{key['id']}", headers=headers)
    assert revoked.status_code == 204, revoked.text
    assert asyncio.run(verifier.verify_token(linked_access)) is None
    assert asyncio.run(verifier.verify_token(legacy_access)) is not None
    revoked = client.delete(f"/api/v1/workspaces/default/tokens/{legacy_grant_id}", headers=headers)
    assert revoked.status_code == 204, revoked.text
    assert asyncio.run(verifier.verify_token(legacy_access)) is None
    with SessionLocal() as db:
        assert db.get(McpOAuthTokenRow, _hash_secret(legacy_access)) is None
        assert db.get(McpOAuthCode, "legacy-grant-code") is None


def test_agent_access_migration_is_additive_and_idempotent(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'legacy-agent-access.db'}")
    with engine.begin() as connection:
        for table, primary_key in (
            ("api_credentials", "id"),
            ("mcp_oauth_pending", "id"),
            ("mcp_oauth_codes", "code"),
            ("mcp_oauth_tokens", "token_hash"),
            ("usage_events", "id"),
        ):
            connection.execute(
                text(f"CREATE TABLE {table} ({primary_key} VARCHAR(64) PRIMARY KEY)")
            )
            connection.execute(text(f"INSERT INTO {table} ({primary_key}) VALUES ('kept')"))
    import brain.migrate as migrate_module

    monkeypatch.setattr(migrate_module, "engine", engine)
    first = migrate_module.add_agent_access_columns()
    assert set(first) == {
        "api_credentials.max_sensitivity",
        "mcp_oauth_pending.credential_id",
        "mcp_oauth_pending.max_sensitivity",
        "mcp_oauth_codes.credential_id",
        "mcp_oauth_codes.grant_id",
        "mcp_oauth_codes.max_sensitivity",
        "mcp_oauth_tokens.credential_id",
        "mcp_oauth_tokens.grant_id",
        "mcp_oauth_tokens.max_sensitivity",
        "usage_events.actor",
    }
    assert migrate_module.add_agent_access_columns() == []
    columns = {
        table: {column["name"] for column in inspect(engine).get_columns(table)}
        for table in inspect(engine).get_table_names()
    }
    assert "max_sensitivity" in columns["api_credentials"]
    assert "credential_id" in columns["mcp_oauth_codes"]
    assert "actor" in columns["usage_events"]
    with engine.connect() as connection:
        for table, primary_key in (
            ("api_credentials", "id"),
            ("mcp_oauth_pending", "id"),
            ("mcp_oauth_codes", "code"),
            ("mcp_oauth_tokens", "token_hash"),
            ("usage_events", "id"),
        ):
            assert connection.scalar(text(f"SELECT {primary_key} FROM {table}")) == "kept"
    engine.dispose()


def test_max_sensitivity_rejects_unknown_values(client):
    response = client.post(
        "/api/v1/workspaces/default/tokens",
        headers=OWNER,
        json={"max_sensitivity": "top-secret"},
    )
    assert response.status_code == 422
