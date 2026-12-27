import json
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select
from test_jobs import _approved, _create
from test_orchestrator import DEPLOY, QUESTION, RUNS, _seed, _started, _swap, _sweep

from brain.access import grant_workspace
from brain.database import SessionLocal
from brain.models import (
    DEFAULT_WORKSPACE_ID,
    Knowledge,
    Proposal,
    Source,
    Workspace,
    WorkspacePolicy,
)

TOKENS = "/api/v1/workspaces/default/tokens"
MEMORY = "The Falcon service deploys to the Frankfurt region every Tuesday."


def _key(client, headers, scopes=None, *, role="admin", ceiling="private", hours=None):
    body = {"name": "test key", "role": role, "max_sensitivity": ceiling}
    if scopes is not None:
        body["scopes"] = scopes
    if hours is not None:
        body["expires_in_hours"] = hours
    response = client.post(TOKENS, headers=headers, json=body)
    assert response.status_code == 201, response.text
    return response.json()


def _auth(token):
    return {"X-Brain-Token": token["principal"]}


def _count(model):
    with SessionLocal() as db:
        return db.scalar(select(func.count()).select_from(model))


def _remember(client, headers, **overrides):
    return client.post("/v1/memories", headers=headers, json={"text": MEMORY, **overrides})


def test_mem0_add_requires_sources_write(client, headers):
    key = _auth(_key(client, headers, ["memory:write", "reviews:write"]))
    assert _remember(client, key).status_code == 403
    assert _count(Source) == 0


def test_mem0_add_stays_within_the_sensitivity_ceiling(client, headers):
    key = _auth(_key(client, headers, ["memory:write", "sources:write"], ceiling="public"))
    response = _remember(client, key)
    assert response.status_code == 201, response.text
    with SessionLocal() as db:
        assert db.scalars(select(Source.sensitivity)).all() == ["public"]


def test_mem0_add_does_not_approve_without_review_access(client, headers):
    key = _auth(_key(client, headers, ["memory:write", "sources:write"]))
    response = _remember(client, key)
    assert response.status_code == 201, response.text
    assert [row["event"] for row in response.json()["results"]] == ["PROPOSED"]
    assert _count(Knowledge) == 0


def _policy(mode, **fields):
    with SessionLocal() as db:
        db.add(
            WorkspacePolicy(
                id="policy_mem0",
                workspace_id=DEFAULT_WORKSPACE_ID,
                capture_approval_mode=mode,
                **fields,
            )
        )
        db.commit()


def _events(response):
    assert response.status_code == 201, response.text
    return [row["event"] for row in response.json()["results"]]


@pytest.mark.parametrize("mode", [None, "always_review"])
def test_mem0_add_waits_for_review_even_for_a_reviewer(client, headers, mode):
    if mode:
        _policy(mode)
    assert _events(_remember(client, headers, auto_approve=True)) == ["PROPOSED"]
    assert _count(Knowledge) == 0
    assert _count(Proposal) == 1


@pytest.mark.parametrize("mode", ["by_sensitivity", "auto_approve_all"])
def test_mem0_add_is_approved_when_workspace_policy_allows(client, headers, mode):
    _policy(mode)
    response = _remember(client, headers)
    assert _events(response) == ["ADD"]
    with SessionLocal() as db:
        assert db.scalars(select(Knowledge.id)).all() == [response.json()["results"][0]["id"]]


def test_mem0_add_can_hold_back_from_workspace_auto_approval(client, headers):
    _policy("auto_approve_all")
    assert _events(_remember(client, headers, auto_approve=False)) == ["PROPOSED"]
    assert _count(Knowledge) == 0


def test_mem0_add_needs_review_access_under_auto_approval(client, headers):
    _policy("auto_approve_all")
    key = _auth(_key(client, headers, ["memory:write", "sources:write"]))
    assert _events(_remember(client, key)) == ["PROPOSED"]
    assert _count(Knowledge) == 0


@pytest.mark.parametrize(
    ("mode", "fields"),
    [
        ("trusted_keys", {}),
        ("auto_approve_all", {"auto_approve_types": "lesson"}),
        ("auto_approve_all", {"auto_approve_max_sensitivity": "public"}),
    ],
)
def test_mem0_add_respects_policy_gates(client, headers, mode, fields):
    _policy(mode, **fields)
    assert _events(_remember(client, headers)) == ["PROPOSED"]
    assert _count(Knowledge) == 0


def test_time_limited_key_cannot_mint_a_longer_lived_child(client, headers):
    parent = _key(client, headers, hours=1)
    limit = datetime.fromisoformat(parent["expires_at"]).replace(tzinfo=UTC)
    for hours in (None, 48):
        child = _key(client, _auth(parent), hours=hours)
        assert datetime.fromisoformat(child["expires_at"]).replace(tzinfo=UTC) == limit
    sooner = _key(client, headers, hours=1)
    assert datetime.fromisoformat(sooner["expires_at"]).replace(tzinfo=UTC) > limit

    workspace = client.post(
        "/api/v1/workspaces", headers=_auth(parent), json={"slug": "child", "name": "Child"}
    )
    assert workspace.status_code == 201, workspace.text
    owner = {"X-Brain-Token": workspace.json()["owner_token"]}
    tokens = client.get("/api/v1/workspaces/child/tokens", headers=owner)
    assert tokens.status_code == 200, tokens.text
    assert [
        datetime.fromisoformat(row["expires_at"]).replace(tzinfo=UTC) for row in tokens.json()
    ] == [limit]


def test_time_limited_legacy_grant_cannot_mint_a_longer_lived_key(client):
    limit = datetime.now(UTC) + timedelta(hours=1)
    with SessionLocal() as db:
        workspace = db.get(Workspace, DEFAULT_WORKSPACE_ID)
        grant_workspace(db, workspace, "temporary-secret", role="owner", expires_at=limit)
        db.commit()
    child = _key(client, {"X-Brain-Token": "temporary-secret"}, hours=48)
    assert datetime.fromisoformat(child["expires_at"]).replace(tzinfo=UTC) == limit


def test_redaction_removes_wording_from_runs_and_jobs(client, headers):
    _seed(client, headers)
    finished_job, finished = _started(client, headers)
    _sweep()
    before = client.get(f"/api/v1/jobs/{finished_job['id']}", headers=headers).text
    assert DEPLOY in before
    pending_job, pending = _started(client, headers)
    note = client.post(
        f"/api/v1/jobs/{pending_job['id']}/checkpoint",
        headers=headers,
        json={
            "expected_version": 1,
            "summary": f"Noted: {DEPLOY}",
            "next_steps": [f"Confirm that {DEPLOY}"],
            "metadata": {"quote": DEPLOY},
            "artifacts": [{"kind": "note", "title": "Quote", "content": DEPLOY}],
        },
    )
    assert note.status_code == 200, note.text
    with SessionLocal() as db:
        source_id = db.scalar(select(Knowledge.source_id).where(Knowledge.statement == DEPLOY))

    assert client.post(f"/api/v1/sources/{source_id}/redact", headers=headers).status_code == 204

    for job, run in ((finished_job, finished), (pending_job, pending)):
        for path in (f"{RUNS}/{run['id']}", f"/api/v1/jobs/{job['id']}"):
            response = client.get(path, headers=headers)
            assert response.status_code == 200, response.text
            assert "Quartz rollout uses a staged" not in response.text
        resumed = client.post(
            f"/api/v1/jobs/{job['id']}/resume", headers=headers, json={"client": "codex"}
        )
        assert resumed.status_code == 200, resumed.text
        assert "Quartz rollout uses a staged" not in resumed.text
    done = client.get(f"{RUNS}/{finished['id']}", headers=headers).json()
    assert done["output"] == {"redacted": True}


def test_redaction_cancels_a_run_already_holding_the_source(client, headers, monkeypatch):
    _seed(client, headers)
    job, run = _started(client, headers)
    with SessionLocal() as db:
        source_id = db.scalar(select(Knowledge.source_id).where(Knowledge.statement == DEPLOY))

    def summarize_after_redaction(*args):
        url = f"/api/v1/sources/{source_id}/redact"
        response = client.post(url, headers=headers)
        assert response.status_code == 204
        return original(*args)

    original = _swap(monkeypatch, "summarizer", summarize_after_redaction)
    _sweep()
    stopped = client.get(f"{RUNS}/{run['id']}", headers=headers)
    assert "Quartz rollout uses a staged" not in stopped.text
    assert (stopped.json()["status"], stopped.json()["stop_reason"]) == (
        "cancelled",
        "source_redacted",
    )
    detail = client.get(f"/api/v1/jobs/{job['id']}", headers=headers).json()
    assert detail["latest_checkpoint"] is None and detail["artifacts"] == []


def test_redaction_leaves_unrelated_job_state_alone(client, headers):
    _approved(client, headers, "internal", DEPLOY)
    job = _create(client, headers)
    with SessionLocal() as db:
        source_id = db.scalar(select(Knowledge.source_id))
    assert client.post(f"/api/v1/sources/{source_id}/redact", headers=headers).status_code == 204
    detail = client.get(f"/api/v1/jobs/{job['id']}", headers=headers).json()
    assert detail["job"]["goal"] == job["goal"]
    assert QUESTION not in json.dumps(detail)


def test_mem0_delete_retires_the_memory(client, headers):
    _policy("auto_approve_all")
    added = _remember(client, headers)
    memory_id = added.json()["results"][0]["id"]
    for _ in range(2):
        assert client.delete(f"/v1/memories/{memory_id}", headers=headers).status_code == 200
    with SessionLocal() as db:
        assert db.get(Knowledge, memory_id).status == "retired"
    found = client.post("/v1/memories/search", headers=headers, json={"query": MEMORY})
    assert found.status_code == 200, found.text
    assert memory_id not in found.text


def test_job_and_unused_timestamps_are_utc(client, headers):
    _policy("auto_approve_all")
    memory_id = _remember(client, headers).json()["results"][0]["id"]
    job = _create(client, headers)
    client.post(
        f"/api/v1/jobs/{job['id']}/checkpoint",
        headers=headers,
        json={
            "expected_version": 1,
            "summary": "Checked",
            "artifacts": [{"kind": "note", "title": "Note"}],
        },
    )
    detail = client.get(f"/api/v1/jobs/{job['id']}", headers=headers).json()
    stamps = [
        detail["job"]["created_at"],
        detail["job"]["updated_at"],
        detail["latest_checkpoint"]["created_at"],
        detail["artifacts"][0]["created_at"],
    ]
    with SessionLocal() as db:
        db.get(Knowledge, memory_id).approved_at = datetime.now(UTC) - timedelta(days=400)
        db.commit()
    unused = client.get("/api/v1/usage/unused", headers=headers)
    assert unused.status_code == 200, unused.text
    stamps += [row["approved_at"] for row in unused.json()]
    assert len(stamps) == 5
    assert all(stamp.endswith("Z") for stamp in stamps), stamps
