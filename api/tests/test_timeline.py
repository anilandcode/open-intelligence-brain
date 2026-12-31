import json
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, text

from brain.access import ReadScope
from brain.database import SessionLocal
from brain.mcp_server import search_brain_scoped
from brain.models import DEFAULT_WORKSPACE_ID, Knowledge, KnowledgeRevision, Source, SourceVersion
from brain.services import propose_knowledge_update

SEARCH = "/api/v1/knowledge/search"
JOBS = "/api/v1/jobs"
TITLE = "Quartz rollout"
FIRST = "The Quartz rollout uses the amber deployment ring."
CORRECTION = "The Quartz rollout uses the violet deployment ring."


def create_job(http, headers, **options):
    result = http.post(JOBS, headers=headers, json={"title": TITLE, "goal": FIRST, **options})
    assert result.status_code == 201, result.text
    return f"{JOBS}/{result.json()['id']}"


def capture(client, headers, text, path="/api/v1/sources", **options):
    result = client.post(path, headers=headers, json={"title": TITLE, "content": text, **options})
    assert result.status_code == 201, result.text
    data = result.json()
    return data.get("source_id") or data["id"]


def approve(client, headers, source, **options):
    proposals = client.get("/api/v1/proposals", headers=headers).json()
    proposal = next(row for row in proposals if row["source_id"] == source)
    result = client.post(
        f"/api/v1/proposals/{proposal['id']}/approve",
        headers=headers,
        json=options,
    )
    assert result.status_code == 200, result.text
    return result.json()


def search(client, headers, **params):
    result = client.get(SEARCH, headers=headers, params={"q": "Quartz rollout", **params})
    assert result.status_code == 200, result.text
    return result.json()


def timeline(client, headers, path, **params):
    result = client.get(path, headers=headers, params=params)
    assert result.status_code == 200, result.text
    return result.json()


def hosted_tool(client, headers, name, **arguments):
    result = client.post(
        "/mcp",
        headers={
            "Authorization": f"Bearer {headers['X-Brain-Token']}",
            "Accept": "application/json, text/event-stream",
        },
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        },
    )
    assert result.status_code == 200, result.text
    data = result.json()["result"]
    assert not data.get("isError"), data
    return json.loads(data["content"][0]["text"])


def assert_evidence(hit, source_id, excerpt):
    assert hit["source_id"] == source_id
    assert hit["source_excerpt"] == excerpt
    assert hit["revision_id"] and hit["source_span_id"]
    with SessionLocal() as db:
        version = db.get(SourceVersion, hit["source_version_id"])
        assert version.source_id == source_id
        assert version.content[hit["span_start"] : hit["span_end"]] == excerpt


@pytest.mark.parametrize("field", ["as_of", "known_at"])
def test_mcp_rejects_invalid_dates(client, headers, field):
    params = {"query": "Quartz rollout", field: "not-a-date"}
    with pytest.raises(ValueError, match=f"{field} must be an ISO-8601 date or datetime"):
        search_brain_scoped(limit=10, scope=ReadScope(DEFAULT_WORKSPACE_ID, "owner"), **params)
    response = client.post(
        "/api/v1/mcp/call", headers=headers, json={"tool": "search_brain", "params": params}
    )
    assert response.json() == {
        "tool": "search_brain",
        "error": f"{field} must be an ISO-8601 date or datetime",
    }
    hosted = client.post(
        "/mcp",
        headers={
            "Authorization": f"Bearer {headers['X-Brain-Token']}",
            "Accept": "application/json, text/event-stream",
        },
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "search_brain", "arguments": params},
        },
    )
    assert hosted.status_code == 200, hosted.text
    assert hosted.json()["result"]["isError"]


def test_null_valid_from_matches_in_both_temporal_searches(client, headers):
    item = approve(client, headers, capture(client, headers, FIRST))
    with SessionLocal() as db:
        # Legacy schemas added valid_from as a nullable column.
        db.execute(text("CREATE TEMP TABLE knowledge AS SELECT * FROM main.knowledge"))
        try:
            db.execute(text("UPDATE temp.knowledge SET valid_from = NULL"))
            args = {
                "query": "Quartz rollout",
                "limit": 10,
                "scope": ReadScope(DEFAULT_WORKSPACE_ID, "owner"),
                "as_of": "2024-01-01T00:00:00Z",
                "activity_context": None,
                "db": db,
            }
            live = search_brain_scoped(**args)
            historical = search_brain_scoped(**args, known_at=item["approved_at"])
            assert [hit.knowledge_id for hit in live.items] == [item["id"]]
            assert [hit.knowledge_id for hit in historical.items] == [item["id"]]
        finally:
            db.execute(text("DROP TABLE temp.knowledge"))
            db.commit()


def test_known_at_matches_source_title_and_revision_excerpt(client, headers):
    excerpt = "Infrared radiometers capture surface temperatures after dark."
    source = capture(client, headers, excerpt)
    item = approve(client, headers, source, statement="The weather station monitors heat at night.")

    for query in ("Quartz rollout", "radiometers"):
        live = search(client, headers, q=query)
        historical = search(client, headers, q=query, known_at=item["approved_at"])
        assert [hit["id"] for hit in live] == [item["id"]]
        assert [hit["id"] for hit in historical] == [item["id"]]
        assert historical[0]["source_excerpt"] == excerpt
        assert search(client, headers, q=query, known_at="2000-01-01") == []


def test_late_correction_exit_gate(client, headers):
    original_source = capture(client, headers, FIRST)
    original = approve(client, headers, original_source, valid_from="2024-01-01T00:00:00Z")
    assert search(client, headers, known_at="2024-01-01T00:00:00Z") == []
    between = datetime.now(UTC).isoformat()
    corrected_source = capture(client, headers, CORRECTION)
    corrected = approve(
        client,
        headers,
        corrected_source,
        valid_from="2024-01-02T00:00:00Z",
        supersedes_knowledge_id=original["id"],
    )
    [valid] = search(client, headers, as_of=between)
    [known] = search(client, headers, known_at=between)
    assert valid["id"] == corrected["id"]
    assert known["id"] == original["id"]
    assert "violet" in valid["statement"] and "amber" in known["statement"]
    assert known["valid_to"] is None
    assert_evidence(valid, corrected_source, CORRECTION)
    assert_evidence(known, original_source, FIRST)
    assert search(client, headers, as_of=between, known_at=between)[0]["id"] == original["id"]
    assert search(client, headers, known_at=corrected["approved_at"])[0]["id"] == corrected["id"]
    mcp = hosted_tool(client, headers, "search_brain", query="Quartz rollout", known_at=between)
    legacy_mcp = client.post(
        "/api/v1/mcp/call",
        headers=headers,
        json={
            "tool": "search_brain",
            "params": {"query": "Quartz rollout", "known_at": between},
        },
    )
    assert legacy_mcp.json()["result"]["items"][0]["knowledge_id"] == original["id"]
    assert_evidence(mcp["items"][0], original_source, FIRST)
    assert client.get(SEARCH, headers=headers, params={"known_at": "not-a-date"}).status_code == 422


def test_system_time_reconstructs_in_place_revision(client, headers):
    original_source = capture(client, headers, FIRST)
    original = approve(client, headers, original_source)
    between = datetime.now(UTC).isoformat()
    with SessionLocal() as db:
        corrected_source = propose_knowledge_update(
            db, db.get(Knowledge, original["id"]), CORRECTION, "Correct the ring", CORRECTION
        ).source_id
    corrected = approve(client, headers, corrected_source)
    assert corrected["id"] == original["id"]
    assert_evidence(search(client, headers, as_of=between)[0], corrected_source, CORRECTION)
    assert_evidence(search(client, headers, known_at=between)[0], original_source, FIRST)


def test_timeline_projects_handoff_source_and_approval_on_both_clocks(client, headers):
    job = create_job(client, headers, client="claude-code")
    assert (
        client.post(
            f"{job}/checkpoint",
            headers=headers,
            json={"expected_version": 1, "client": "codex", "summary": "Prepared rollout."},
        ).status_code
        == 200
    )
    assert (
        client.get(f"{job}/resume", headers=headers, params={"client": "hermes"}).status_code == 200
    )
    source = capture(client, headers, FIRST, f"{job}/sources", occurred_at="2024-01-02T00:00:00Z")
    item = approve(client, headers, source)
    events = timeline(client, headers, f"{job}/timeline")
    assert [event["event_type"] for event in events] == [
        "source",
        "job_created",
        "checkpoint",
        "handoff",
        "approval",
    ]
    assert [event["client"] for event in events[1:4]] == ["claude-code", "codex", "hermes"]
    assert events[0]["occurred_at"] < events[0]["recorded_at"]
    assert events[0]["source_version_id"]
    assert events[-1]["knowledge_id"] == item["id"]
    assert_evidence(events[-1], source, FIRST)
    params = {"event_type": "source", "until": "2024-02-01T00:00:00Z"}
    assert len(timeline(client, headers, "/api/v1/timeline", **params)) == 1
    assert timeline(client, headers, "/api/v1/timeline", clock="recorded_at", **params) == []
    response = client.get(f"{job}/timeline", headers=headers, params={"clock": "invalid"})
    assert response.status_code == 422


def test_private_history_workspace_isolation_and_revoked_keys(client, headers):
    job = create_job(client, headers)
    source = capture(client, headers, FIRST, f"{job}/sources", sensitivity="private")
    approve(client, headers, source)
    now = datetime.now(UTC).isoformat()
    key = client.post(
        "/api/v1/workspaces/default/tokens",
        headers=headers,
        json={
            "name": "Timeline reader",
            "role": "admin",
            "max_sensitivity": "internal",
            "scopes": ["memory:read", "sources:read", "brain:read"],
        },
    ).json()
    reader = {"X-Brain-Token": key["principal"]}
    assert search(client, reader, known_at=now) == []
    assert search(client, reader, as_of=now) == []
    assert [item["event_type"] for item in timeline(client, reader, f"{job}/timeline")] == [
        "job_created"
    ]
    other = client.post(
        "/api/v1/workspaces", headers=headers, json={"name": "Other", "slug": "other"}
    )
    assert other.status_code == 201, other.text
    other_headers = {**headers, "X-Brain-Workspace": "other"}
    assert client.get(f"{job}/timeline", headers=other_headers).status_code == 404
    assert search(client, other_headers, known_at=now) == []
    assert timeline(client, other_headers, "/api/v1/timeline") == []
    revoked = client.delete(
        f"/api/v1/workspaces/default/tokens/{key['id']}",
        headers={**headers, "X-Brain-Workspace": "default"},
    )
    assert revoked.status_code in (200, 204), revoked.text
    assert client.get(f"{job}/timeline", headers=reader).status_code == 404
    assert client.get(SEARCH, headers=reader, params={"known_at": now}).status_code == 401


@pytest.mark.parametrize("action", ["redact", "delete", "expire"])
def test_transcript_opt_in_and_removal(client, headers, action):
    off = create_job(client, headers)
    on = create_job(client, headers, capture_transcripts=True)
    payload = {"title": TITLE, "content": FIRST, "retention_days": 7}
    assert client.post(f"{off}/transcripts", headers=headers, json=payload).status_code == 409
    source = capture(client, headers, FIRST, f"{on}/transcripts", retention_days=7)
    assert (
        timeline(client, headers, f"{on}/timeline", event_type="transcript")[0]["source_id"]
        == source
    )
    if action == "delete":
        assert client.delete(f"/api/v1/sources/{source}", headers=headers).status_code == 200
    else:
        item = approve(client, headers, source)
        assert search(client, headers)[0]["id"] == item["id"]
        if action == "redact":
            assert (
                client.post(f"/api/v1/sources/{source}/redact", headers=headers).status_code == 204
            )
            assert client.delete(f"/api/v1/sources/{source}", headers=headers).status_code == 409
        else:
            with SessionLocal() as db:
                db.get(Source, source).expires_at = datetime.now(UTC) - timedelta(seconds=1)
                db.commit()
        assert search(client, headers, known_at=item["approved_at"]) == []
        with SessionLocal() as db:
            assert db.scalar(select(KnowledgeRevision).where(KnowledgeRevision.source_id == source))
    assert search(client, headers) == []
    assert client.get(f"/api/v1/sources/{source}/versions", headers=headers).status_code == 404
    assert timeline(client, headers, f"{on}/timeline", event_type="transcript") == []
    assert timeline(client, headers, f"{on}/timeline", event_type="approval") == []
