import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from mcp import Client
from mcp.server.auth.middleware.auth_context import auth_context_var
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from sqlalchemy import func, select

from brain.access import resolve_workspace
from brain.database import SessionLocal
from brain.mcp_hosted import build_hosted_mcp
from brain.mcp_oauth import BrainTokenVerifier
from brain.mcp_server import mcp
from brain.models import (
    Job,
    JobArtifact,
    JobCheckpoint,
    Knowledge,
    KnowledgeRevision,
    Proposal,
    Source,
    SourceVersion,
)
from brain.services import propose_knowledge_update
from brain.usage import UsageEvent

JOBS = "/api/v1/jobs"
GOAL = "Prepare the Quartz rollout checklist"
SUMMARY = "Mapped the Quartz rollout dependencies."
OPEN_QUESTION = "Who signs off the Quartz rollout?"
DRAFT = "Draft a staged Quartz rollout."
HANDOFF_SCOPES = ["brain:read", "memory:read", "memory:write"]


def _create(client, headers, **overrides):
    response = client.post(
        JOBS,
        headers=headers,
        json={"title": "Quartz", "goal": GOAL, "client": "claude-code", **overrides},
    )
    assert response.status_code == 201, response.text
    return response.json()


def _checkpoint(client, headers, job_id, **overrides):
    return client.post(
        f"{JOBS}/{job_id}/checkpoint",
        headers=headers,
        json={
            "expected_version": 1,
            "summary": SUMMARY,
            "client": "codex",
            "next_steps": ["Review the rollout plan"],
            "open_questions": [OPEN_QUESTION],
            "decisions": ["Do not publish yet"],
            "unreviewed_drafts": [DRAFT],
            "metadata": {"remaining": 2},
            **overrides,
        },
    )


def _mint(client, headers, **overrides):
    response = client.post(
        "/api/v1/workspaces/default/tokens",
        headers=headers,
        json={"name": "Handoff client", "role": "admin", "scopes": HANDOFF_SCOPES, **overrides},
    )
    assert response.status_code == 201, response.text
    key = response.json()
    return key, {"X-Brain-Token": key["principal"]}


def _approved(client, headers, sensitivity, content, title="Quartz rollout"):
    response = client.post(
        "/api/v1/sources",
        headers=headers,
        json={
            "title": title,
            "kind": "decision",
            "sensitivity": sensitivity,
            "content": content,
        },
    )
    assert response.status_code == 201, response.text
    source = response.json()
    proposals = client.get("/api/v1/proposals", headers=headers).json()
    proposal = next(proposal for proposal in proposals if proposal["source_id"] == source["id"])
    approved = client.post(f"/api/v1/proposals/{proposal['id']}/approve", headers=headers, json={})
    assert approved.status_code == 200, approved.text
    return approved.json()["id"]


def _rpc(transport, token, name=None, **arguments):
    return transport.post(
        "/mcp",
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/json, text/event-stream",
        },
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call" if name else "tools/list",
            "params": {"name": name, "arguments": arguments} if name else {},
        },
    )


def _mcp_result(response):
    assert response.status_code == 200, response.text
    result = response.json()["result"]
    assert not result.get("isError"), result
    return result["structuredContent"]


def test_timeline_mcp_returns_one_json_object(client, headers):
    key, _ = _mint(client, headers)
    token = key["principal"]
    job = _create(client, headers)
    assert _checkpoint(client, headers, job["id"]).status_code == 200
    response = _rpc(client, token, "timeline_query", job_id=job["id"])
    timeline = _mcp_result(response)
    assert len(timeline["events"]) == 2
    assert {event["event_type"] for event in timeline["events"]} == {"job_created", "checkpoint"}
    [block] = response.json()["result"]["content"]
    assert block["type"] == "text"
    assert json.loads(block["text"]) == timeline

    response = _rpc(client, token, "timeline_query", job_id=job["id"], event_type="transcript")
    assert _mcp_result(response) == {"events": []}
    [block] = response.json()["result"]["content"]
    assert json.loads(block["text"]) == {"events": []}

    error = _rpc(
        client,
        token,
        "timeline_query",
        since="2026-03-02T00:00:00Z",
        until="2026-03-01T00:00:00Z",
    ).json()["result"]
    assert error["isError"]
    assert "since must precede until" in error["content"][0]["text"]


def test_cross_client_exit_gate(client, headers):
    _, claude = _mint(client, headers, name="Claude Code")
    _, codex = _mint(client, headers, name="Codex")
    hermes_key, mobile = _mint(client, headers, name="Hermes")
    # Claude Code uses hosted MCP, Codex checkpoints over REST, and Hermes resumes over MCP.
    job = _mcp_result(
        _rpc(
            client,
            claude["X-Brain-Token"],
            "job_create",
            title="Quartz",
            goal=GOAL,
            client="claude-code",
        )
    )
    assert job["id"].startswith("job_")
    assert job["version"] == 1
    assert job["status"] == "active"
    assert job["created_by_client"] == "claude-code"
    checkpointed = _checkpoint(client, codex, job["id"])
    assert checkpointed.status_code == 200, checkpointed.text
    saved = checkpointed.json()
    assert saved["job"]["version"] == 2
    assert saved["job"]["last_client"] == "codex"
    assert saved["job"]["last_actor"] != job["created_by_actor"]
    assert codex["X-Brain-Token"] not in checkpointed.text
    assert saved["latest_checkpoint"]["id"].startswith("jcp_")
    assert saved["latest_checkpoint"]["metadata"] == {"remaining": 2}
    resumed = _mcp_result(_rpc(client, hermes_key["principal"], "job_resume", job_id=job["id"]))
    assert resumed["job"]["goal"] == GOAL
    assert resumed["latest_checkpoint"]["summary"] == SUMMARY
    assert resumed["latest_checkpoint"]["version"] == 2
    assert resumed["unreviewed_drafts"] == [DRAFT]
    assert OPEN_QUESTION in resumed["brief"]
    assert "## Approved canonical knowledge" in resumed["brief"]
    assert resumed["brief"].split("## Unreviewed drafts")[1].strip() == f"- {DRAFT}"
    rest = client.get(f"{JOBS}/{job['id']}/resume", headers=mobile)
    assert rest.status_code == 200, rest.text
    assert rest.json()["brief"] == resumed["brief"]
    with SessionLocal() as db:
        for model in (Knowledge, Proposal, Source):
            assert db.scalar(select(func.count()).select_from(model)) == 0


def test_empty_resume_and_version_one_conflict(client, headers):
    job = _create(client, headers)
    response = client.post(f"{JOBS}/{job['id']}/resume", headers=headers)
    assert response.status_code == 200, response.text
    pack = response.json()
    assert pack["latest_checkpoint"] is None
    assert pack["artifacts"] == pack["canonical_knowledge"] == pack["unreviewed_drafts"] == []
    assert pack["owner_profile"] is None
    assert "No checkpoint yet." in pack["brief"]
    conflict = _checkpoint(client, headers, job["id"], expected_version=2)
    assert conflict.status_code == 409, conflict.text
    assert conflict.json()["detail"]["current_version"] == 1
    assert conflict.json()["detail"]["latest_checkpoint"] is None


def test_stale_checkpoint_reports_winner_and_does_not_write(client, headers):
    job = _create(client, headers)
    saved = _checkpoint(client, headers, job["id"], status="paused")
    assert saved.status_code == 200, saved.text
    assert saved.json()["job"]["status"] == "paused"
    conflict = _checkpoint(
        client,
        headers,
        job["id"],
        summary="Must not overwrite",
        status="completed",
        artifacts=[
            {"title": "Stale draft", "kind": "draft"},
        ],
    )
    assert conflict.status_code == 409, conflict.text
    detail = conflict.json()["detail"]
    assert detail["current_version"] == 2
    assert detail["latest_checkpoint"] == saved.json()["latest_checkpoint"]
    with SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(JobCheckpoint)) == 1
        assert db.scalar(select(func.count()).select_from(JobArtifact)) == 0
    assert (
        client.get(f"/api/v1/jobs/{job['id']}", headers=headers).json()["job"]["status"] == "paused"
    )


def test_simultaneous_checkpoint_requests_have_one_winner(client, headers):
    job = _create(client, headers)
    barrier = Barrier(2)

    def submit(summary):
        barrier.wait(timeout=10)
        return _checkpoint(client, headers, job["id"], summary=summary)

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(submit, ("One", "Two")))
    winner, conflict = sorted(responses, key=lambda response: response.status_code)
    assert (winner.status_code, conflict.status_code) == (200, 409)
    assert conflict.json()["detail"]["latest_checkpoint"] == winner.json()["latest_checkpoint"]


def test_wrong_workspace_is_not_found_or_listed(client, headers):
    job = _create(client, headers)
    response = client.post(
        "/api/v1/workspaces", headers=headers, json={"name": "Other", "slug": "other"}
    )
    assert response.status_code == 201, response.text
    other = {**headers, "X-Brain-Workspace": "other"}
    job_url = f"{JOBS}/{job['id']}"
    assert client.get(JOBS, headers=other).json() == []
    for response in (
        client.get(job_url, headers=other),
        client.get(f"{job_url}/resume", headers=other),
        client.post(f"{job_url}/resume", headers=other),
        _checkpoint(client, other, job["id"]),
    ):
        assert response.status_code == 404, response.text


@pytest.mark.parametrize("lower_role", [True, False])
def test_lower_ceiling_filters_job_artifact_canon_and_profile(client, headers, lower_role):
    role_and_ceiling = {"role": "member"} if lower_role else {"max_sensitivity": "internal"}
    lower_key, lower = _mint(client, headers, **role_and_ceiling)
    visible_id = _approved(
        client, headers, "internal", "The Quartz rollout checklist requires a test environment."
    )
    private_id = _approved(
        client, headers, "private", "A confidential budget funds Quartz through the finance team."
    )
    assert private_id != visible_id
    private_job = _create(client, headers, sensitivity="private")
    job = _create(client, headers)
    saved = _checkpoint(
        client,
        headers,
        job["id"],
        artifacts=[
            {"title": "Rollout document", "kind": "link", "uri": "https://example.test/rollout"},
            {
                "title": "Confidential budget",
                "kind": "draft",
                "sensitivity": "private",
                "content": "Secret budget",
            },
        ],
    )
    assert saved.status_code == 200, saved.text
    assert len(saved.json()["artifacts"]) == 2
    assert all(item["id"].startswith("jart_") for item in saved.json()["artifacts"])
    private_url = f"{JOBS}/{private_job['id']}"
    for response in (
        client.get(private_url, headers=lower),
        client.post(f"{private_url}/resume", headers=lower),
        _checkpoint(client, lower, private_job["id"]),
    ):
        assert response.status_code == 404, response.text
    assert [row["id"] for row in client.get(JOBS, headers=lower).json()] == [job["id"]]

    unrestricted = client.get(f"{JOBS}/{job['id']}/resume", headers=headers).json()
    assert {fact["knowledge_id"] for fact in unrestricted["canonical_knowledge"]} == {
        visible_id,
        private_id,
    }
    for pack in (
        client.get(f"{JOBS}/{job['id']}/resume", headers=lower).json(),
        _mcp_result(_rpc(client, lower_key["principal"], "job_resume", job_id=job["id"])),
    ):
        assert [artifact["title"] for artifact in pack["artifacts"]] == ["Rollout document"]
        assert [fact["knowledge_id"] for fact in pack["canonical_knowledge"]] == [visible_id]
        assert "requires a test environment" in pack["canonical_knowledge"][0]["source_excerpt"]
        assert [
            entry["knowledge_id"]
            for section in ("static", "dynamic")
            for entry in pack["owner_profile"][section]
        ] == [visible_id]
        assert private_id not in json.dumps(pack)
        assert "Confidential budget" not in pack["brief"]
    assert (
        _checkpoint(
            client,
            lower,
            job["id"],
            expected_version=2,
            artifacts=[
                {"title": "Cannot write", "kind": "draft", "sensitivity": "private"},
            ],
        ).status_code
        == 404
    )


def test_resume_limits_and_operation_scope(client, headers):
    visible = _approved(
        client, headers, "internal", "The Quartz rollout checklist requires a test environment."
    )
    _, memory_only = _mint(client, headers, scopes=["memory:read"])
    long_job = _create(client, headers, goal=GOAL + " " + "x" * 2_000)
    job_url = f"{JOBS}/{long_job['id']}"
    pack = client.get(f"{job_url}/resume?max_chars=500", headers=memory_only).json()
    assert len(pack["brief"]) <= 500
    assert "## Approved canonical knowledge" in pack["brief"]
    assert "## Unreviewed drafts" in pack["brief"]
    assert pack["job"]["goal"].startswith(GOAL)
    assert pack["canonical_knowledge"] == []
    assert pack["owner_profile"] is None
    assert visible not in json.dumps(pack)
    assert _checkpoint(client, memory_only, long_job["id"]).status_code == 403
    assert client.get(f"{job_url}/resume?max_chars=499", headers=headers).status_code == 422
    assert (
        client.post(
            JOBS,
            headers=headers,
            json={
                "title": "Quartz",
                "goal": GOAL,
                "actor": "spoofed",
            },
        ).status_code
        == 422
    )


def test_resume_hydrates_distinct_sources_with_current_citations_and_tracks_usage(client, headers):
    first = _approved(
        client,
        headers,
        "internal",
        "The Quartz rollout uses the amber deployment ring.",
        title="Deployment rings",
    )
    second = _approved(
        client,
        headers,
        "public",
        "The Quartz project stores rollback instructions in the operator handbook.",
        title="Operator handbook",
    )
    correction = "The Quartz rollout uses the violet deployment ring."
    with SessionLocal() as db:
        proposal_id = propose_knowledge_update(
            db, db.get(Knowledge, first), correction, "Correct the ring", correction
        ).id
    approved = client.post(f"/api/v1/proposals/{proposal_id}/approve", headers=headers, json={})
    assert approved.status_code == 200, approved.text
    assert approved.json()["id"] == first

    job = _create(client, headers, goal="Quartz")
    key, _ = _mint(client, headers, max_sensitivity="internal")
    pack = _mcp_result(_rpc(client, key["principal"], "job_resume", job_id=job["id"]))
    hits = {hit["knowledge_id"]: hit for hit in pack["canonical_knowledge"]}
    assert set(hits) == {first, second}
    assert len({hit["source_id"] for hit in hits.values()}) == 2
    assert hits[first]["source_title"] == f"Suggested correction: {correction}"
    assert hits[second]["source_title"] == "Operator handbook"
    assert hits[first]["revision_count"] == 2
    assert hits[first]["source_excerpt"] == correction
    with SessionLocal() as db:
        for knowledge_id, hit in hits.items():
            revision = db.get(KnowledgeRevision, hit["revision_id"])
            version = db.get(SourceVersion, hit["source_version_id"])
            assert revision.knowledge_id == knowledge_id
            assert revision.revision == hit["revision_count"]
            assert revision.source_span_id == hit["source_span_id"]
            assert version.source_id == hit["source_id"]
            assert version.content[hit["span_start"] : hit["span_end"]] == hit["source_excerpt"]
        usage = db.scalars(select(UsageEvent)).all()
        assert sorted(event.knowledge_id for event in usage) == sorted(hits)
        assert {(event.context, event.query) for event in usage} == {("context_pack", "Quartz")}
        assert {event.workspace_id for event in usage} == {db.get(Knowledge, first).workspace_id}
        assert all(event.actor for event in usage)


def test_resume_abstains_when_only_private_or_other_workspace_evidence_matches(client, headers):
    keyword = "Molybdenumlattice"
    private = _approved(
        client, headers, "private", f"{keyword} budgets require controller signoff."
    )
    response = client.post(
        "/api/v1/workspaces", headers=headers, json={"name": "Other", "slug": "other"}
    )
    assert response.status_code == 201, response.text
    foreign = _approved(
        client,
        {**headers, "X-Brain-Workspace": "other"},
        "public",
        f"{keyword} alerts are configured by the communications team.",
    )
    _, limited = _mint(
        client, {**headers, "X-Brain-Workspace": "default"}, max_sensitivity="internal"
    )
    job = _create(client, {**headers, "X-Brain-Workspace": "default"}, goal=keyword)
    response = client.get(f"{JOBS}/{job['id']}/resume", headers=limited)
    assert response.status_code == 200, response.text
    pack = response.json()
    assert pack["canonical_knowledge"] == []
    assert pack["owner_profile"] is None
    assert "Nothing approved matches this task. Do not invent positions." in pack["brief"]
    assert private not in response.text and foreign not in response.text
    with SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(UsageEvent)) == 0


def test_hosted_jobs_tools_list_inspect_checkpoint_and_conflict(client, headers):
    token = headers["X-Brain-Token"]
    listed = _rpc(client, token)
    assert listed.status_code == 200, listed.text
    tools = {tool["name"]: tool for tool in listed.json()["result"]["tools"]}
    for name in ("job_list", "job_inspect", "job_resume"):
        assert tools[name]["annotations"]["readOnlyHint"]
    for name in ("job_checkpoint", "job_create"):
        assert not tools[name]["annotations"]["readOnlyHint"]
    job = _create(client, headers)
    job_id = job["id"]
    saved = _mcp_result(
        _rpc(
            client,
            token,
            "job_checkpoint",
            job_id=job_id,
            expected_version=1,
            summary=SUMMARY,
            next_steps=["Review the rollout plan"],
        )
    )
    inspected = _mcp_result(_rpc(client, token, "job_inspect", job_id=job_id))
    assert saved == inspected
    assert saved["latest_checkpoint"]["summary"] == SUMMARY
    result = _rpc(
        client,
        token,
        "job_checkpoint",
        job_id=job_id,
        expected_version=1,
        summary="Stale",
    ).json()["result"]
    assert result["isError"]
    message = result["content"][0]["text"]
    assert '"current_version": 2' in message
    assert SUMMARY in message


@pytest.mark.asyncio
async def test_revoked_key_cannot_reuse_rest_or_hosted_tool_access(client, headers):
    key, agent = _mint(client, headers)
    job = _create(client, agent)
    token = await BrainTokenVerifier().verify_token(key["principal"])
    assert token is not None
    assert (
        _mcp_result(_rpc(client, key["principal"], "job_inspect", job_id=job["id"]))["job"]["id"]
        == job["id"]
    )
    revoked = client.delete(f"/api/v1/workspaces/default/tokens/{key['id']}", headers=headers)
    assert revoked.status_code == 204
    job_url = f"{JOBS}/{job['id']}"
    for response in (
        client.get(job_url, headers=agent),
        client.post(f"{job_url}/resume", headers=agent),
        _checkpoint(client, agent, job["id"]),
    ):
        assert response.status_code == 404, response.text
    assert _rpc(client, key["principal"], "job_resume", job_id=job["id"]).status_code == 401

    # Also test the per-tool guard using an already-resolved auth context.
    auth = auth_context_var.set(AuthenticatedUser(token))
    try:
        async with Client(build_hosted_mcp()) as transport:
            for name, args in (
                ("job_inspect", {}),
                ("job_resume", {}),
                ("job_checkpoint", {"expected_version": 1, "summary": SUMMARY}),
            ):
                result = await transport.call_tool(name, {"job_id": job["id"], **args})
                assert result.is_error
                assert "Job not found" in result.content[0].text
    finally:
        auth_context_var.reset(auth)


@pytest.mark.asyncio
async def test_local_mcp_uses_the_configured_workspace_grant(client, headers):
    async with Client(mcp, raise_exceptions=True) as transport:
        result = await transport.call_tool("job_create", {"title": "Quartz", "goal": GOAL})
        job = result.structured_content
        assert job["goal"] == GOAL
    with SessionLocal() as db:
        access = resolve_workspace(db, headers["X-Brain-Token"])
        assert db.get(Job, job["id"]).workspace_id == access.workspace_id
