import json

import pytest
from mcp import Client
from sqlalchemy import func, select

from brain.database import SessionLocal
from brain.mcp_server import mcp
from brain.models import Knowledge, Proposal


@pytest.mark.asyncio
async def test_agent_list_mcp_returns_one_json_object(client):
    async with Client(mcp, raise_exceptions=True) as mcp_client:
        result = await mcp_client.call_tool("agent_list", {})
    assert not result.is_error
    [block] = result.content
    assert block.type == "text"
    assert json.loads(block.text) == result.structured_content
    assert {agent["key"] for agent in result.structured_content["agents"]} == {
        "researcher",
        "summarizer",
        "verifier",
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("name", "arguments", "error"),
    [
        ("related_knowledge", {"knowledge_id": "know_missing"}, "Knowledge not found"),
        (
            "propose_update",
            {
                "knowledge_id": "know_missing",
                "statement": "The launch is scheduled for the next quarter.",
                "reason": "The schedule changed.",
                "evidence": "The revised schedule shows a launch in the next quarter.",
            },
            "Knowledge not found",
        ),
        ("scratch_promote", {"note_id": "note_missing"}, "Note not found"),
    ],
)
async def test_local_mcp_not_found_error_is_informative(client, name, arguments, error):
    async with Client(mcp) as mcp_client:
        result = await mcp_client.call_tool(name, arguments)
    assert result.is_error
    [block] = result.content
    assert block.type == "text"
    assert error in block.text


@pytest.mark.asyncio
async def test_mcp_query_tools_read_only_and_capture_non_approving(client, headers):
    client.post(
        "/api/v1/sources",
        headers=headers,
        json={
            "title": "Agent context",
            "kind": "decision",
            "sensitivity": "private",
            "content": (
                "We decided that coding agents may retrieve approved project context, "
                "but only a person can approve new canonical knowledge."
            ),
        },
    )
    proposal = client.get("/api/v1/proposals", headers=headers).json()[0]
    client.post(
        f"/api/v1/proposals/{proposal['id']}/approve",
        headers=headers,
        json={},
    )

    async with Client(mcp, raise_exceptions=True) as mcp_client:
        listed = await mcp_client.list_tools()
        names = {tool.name for tool in listed.tools}
        assert names == {
            "agent_list",
            "agent_run_cancel",
            "agent_run_dispatch",
            "agent_run_inspect",
            "agent_run_list",
            "agent_work_claim",
            "agent_work_heartbeat",
            "agent_work_list",
            "agent_work_release",
            "agent_work_result",
            "ask_brain",
            "brain_status",
            "capture_source",
            "cleanup_report",
            "context_pack",
            "entity_profile",
            "get_knowledge",
            "get_profile",
            "inspect_brain_integrity",
            "job_checkpoint",
            "job_create",
            "job_inspect",
            "job_list",
            "job_resume",
            "list_entities",
            "list_pending_reviews",
            "persona_get",
            "persona_list",
            "propose_update",
            "related_knowledge",
            "scratch_promote",
            "scratch_read",
            "scratch_write",
            "search_brain",
            "search_sources",
            "timeline_query",
        }
        by_name = {tool.name: tool for tool in listed.tools}
        # Query tools are read-only.
        for read_only_name in (
            "ask_brain",
            "brain_status",
            "cleanup_report",
            "context_pack",
            "entity_profile",
            "get_knowledge",
            "get_profile",
            "inspect_brain_integrity",
            "job_inspect",
            "job_list",
            "job_resume",
            "list_entities",
            "list_pending_reviews",
            "persona_get",
            "persona_list",
            "related_knowledge",
            "scratch_read",
            "search_brain",
            "search_sources",
            "timeline_query",
        ):
            assert by_name[read_only_name].annotations.read_only_hint is True
        # Capture and suggestions are intake (write proposal rows) but cannot approve.
        assert by_name["capture_source"].annotations.read_only_hint is False
        assert by_name["propose_update"].annotations.read_only_hint is False
        assert by_name["scratch_write"].annotations.read_only_hint is False
        assert by_name["scratch_promote"].annotations.read_only_hint is False
        assert by_name["job_create"].annotations.read_only_hint is False
        assert by_name["job_checkpoint"].annotations.read_only_hint is False
        # The approval boundary holds: no tool can approve, reject, or mint truth.
        assert not any("approve" in n or "reject" in n or "canonical" in n for n in names)

        result = await mcp_client.call_tool("search_brain", {"query": "coding agents"})
        filtered = await mcp_client.call_tool(
            "search_brain", {"query": "coding agents", "type": "decision", "limit": None}
        )
        invalid = await mcp_client.call_tool(
            "search_brain", {"query": "coding agents", "type": "unknown"}
        )

    assert result.is_error is False
    assert result.structured_content["count"] == 1
    assert "only a person" in result.structured_content["items"][0]["statement"]
    assert not filtered.is_error
    assert filtered.structured_content == result.structured_content
    assert invalid.is_error
    assert "Input should be" in invalid.content[0].text


@pytest.mark.asyncio
async def test_capture_files_proposals_but_never_canonical(client):
    content = (
        "We decided that coding agents capture raw session context into the review "
        "queue as candidate knowledge. A person must still approve each candidate "
        "before it becomes canonical truth that other agents may retrieve and cite."
    )
    async with Client(mcp, raise_exceptions=True) as mcp_client:
        result = await mcp_client.call_tool(
            "capture_source",
            {"title": "Agent session capture", "content": content},
        )
    assert result.is_error is False
    data = result.structured_content
    assert data["status"] == "awaiting_review"
    assert data["proposal_count"] >= 1
    source_id = data["source_id"]
    with SessionLocal() as db:
        canonical = (
            db.scalar(select(func.count(Knowledge.id)).where(Knowledge.source_id == source_id)) or 0
        )
        proposals = (
            db.scalar(select(func.count(Proposal.id)).where(Proposal.source_id == source_id)) or 0
        )
    assert canonical == 0  # capture NEVER writes canonical knowledge
    assert proposals >= 1  # it filed candidates for human review
