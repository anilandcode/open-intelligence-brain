from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from brain.access import ensure_default_workspace, grant_workspace
from brain.database import SessionLocal
from brain.models import Knowledge, Workspace
from brain.worker import Worker


def assign(client, headers, **fields):
    data = {"request_id": str(uuid4()), "goal": "What is our refund window?", **fields}
    return client.post("/api/v1/work-items", headers=headers, json=data)


def test_assignment_is_idempotent_and_separate_from_channel_events(client, headers):
    key = str(uuid4())
    response = assign(client, headers, request_id=key)
    assert response.status_code == 201
    turn_id = response.json()["turn_id"]
    assert assign(client, headers, request_id=key).json() == response.json()
    assert assign(client, headers, request_id=key, goal="Other").status_code == 409
    assert assign(client, headers, owner="fake").status_code == 422
    assert assign(client, headers, goal="   ").status_code == 422
    client.post(
        "/api/v1/events",
        headers=headers,
        json={"text": "Hello?", "channel": "Ask", "addressed": True},
    )
    queue = client.get("/api/v1/operations?bucket=in_progress", headers=headers).json()
    assert queue["counts"] == {"in_progress": 2}
    assert len(queue["runs"]) == 2
    assert not queue["worker_online"]
    run = client.get(f"/api/v1/operations/{turn_id}", headers=headers).json()
    assert run["turn"]["status"] == "pending"
    assert run["goal"] == "What is our refund window?"
    assert headers["X-Brain-Token"] not in run["owner"]
    assert client.post(f"/api/v1/work-items/{turn_id}/verify", headers=headers).status_code == 409


def test_assignment_is_scoped(client, headers):
    turn_id = assign(client, headers).json()["turn_id"]
    with SessionLocal() as db:
        other = Workspace(id="ws_other", slug="other", name="Other")
        db.add(other)
        db.flush()
        grant_workspace(db, other, "other-token", role="owner")
        db.commit()
    outsider = {"X-Brain-Token": "other-token", "X-Brain-Workspace": "other"}
    assert client.get("/api/v1/operations", headers=outsider).json()["runs"] == []
    assert client.get(f"/api/v1/operations/{turn_id}", headers=outsider).status_code == 404
    assert client.post(f"/api/v1/work-items/{turn_id}/verify", headers=outsider).status_code == 404
    for scopes, ceiling in [(["brain:read"], None), (["turns:read", "turns:execute"], "internal")]:
        created = client.post(
            "/api/v1/workspaces/default/tokens",
            headers=headers,
            json={"name": "scoped", "role": "admin", "max_sensitivity": ceiling, "scopes": scopes},
        )
        restricted = {"X-Brain-Token": created.json()["principal"]}
        assert client.get("/api/v1/operations", headers=restricted).status_code == 403
        assert assign(client, restricted).status_code == 403


def seed_fact(client, headers, sensitivity="internal", days="thirty"):
    response = client.post(
        "/api/v1/sources",
        headers=headers,
        json={
            "title": "Refund policy",
            "kind": "note",
            "sensitivity": sensitivity,
            "content": f"Therefore the refund window is {days} days for every customer.",
        },
    )
    assert response.status_code == 201
    proposal = next(
        row
        for row in client.get("/api/v1/proposals", headers=headers).json()
        if row["source_id"] == response.json()["id"]
    )
    approved = client.post(
        f"/api/v1/proposals/{proposal['id']}/approve",
        headers=headers,
        json={"statement": proposal["statement"], "rationale": "Refund policy", "as_new": True},
    )
    assert approved.status_code == 200
    return approved.json()["id"]


def test_worker_result_requires_verification_and_current_evidence(client, headers):
    knowledge_id = seed_fact(client, headers)
    turn_id = assign(client, headers, due_date="2027-04-12").json()["turn_id"]
    detail = f"/api/v1/operations/{turn_id}"
    verify = f"/api/v1/work-items/{turn_id}/verify"
    worker = Worker()
    worker._sweep()
    worker._sweep()
    run = client.get(detail, headers=headers).json()
    assert run["bucket"] == "needs_me", run
    assert run["due_date"] == "2027-04-12"
    assert run["turn"]["steps_used"] == 1
    assert run["evidence"]["id"] == knowledge_id
    assert "thirty days" in run["evidence"]["source_excerpt"]
    with SessionLocal() as db:
        grant_workspace(db, ensure_default_workspace(db), "member-token", role="member")
        db.commit()
    assert client.post(verify, headers={"X-Brain-Token": "member-token"}).status_code == 403
    assert client.post(verify, headers=headers).status_code == 204
    assert client.post(verify, headers=headers).status_code == 204
    overview = client.get("/api/v1/operations?bucket=verified", headers=headers).json()
    assert overview["worker_online"]
    assert overview["counts"] == {"verified": 1}
    assert overview["runs"][0]["turn"]["id"] == turn_id
    with SessionLocal() as db:
        db.get(Knowledge, knowledge_id).version += 1
        db.commit()
    stale = client.get(detail, headers=headers).json()
    assert stale["bucket"] == "blocked"
    assert stale["evidence"] is None
    assert client.post(verify, headers=headers).status_code == 409


def test_worker_does_not_expose_private_evidence_or_accept_manual_results(client, headers):
    seed_fact(client, headers, "private")
    turn_id = assign(client, headers).json()["turn_id"]
    assert (
        client.post(
            f"/api/v1/turns/{turn_id}/step",
            headers=headers,
            json={"tool": "search_knowledge", "summary": "Already verified"},
        ).status_code
        == 409
    )
    Worker()._sweep()
    detail = client.get(f"/api/v1/operations/{turn_id}", headers=headers)
    assert detail.json()["bucket"] == "blocked"
    assert "thirty days" not in detail.text
    assert client.post(f"/api/v1/work-items/{turn_id}/verify", headers=headers).status_code == 409


def test_worker_cannot_pin_a_revision_committed_after_grounding(client, headers, monkeypatch):
    from brain import worker
    from brain.services import supersede_knowledge

    knowledge_id = seed_fact(client, headers)
    turn_id = assign(client, headers).json()["turn_id"]
    ground = worker.grounded_candidates

    def revise_after_grounding(*args, **kwargs):
        result = ground(*args, **kwargs)
        with SessionLocal() as reviewer:
            supersede_knowledge(
                reviewer,
                reviewer.get(Knowledge, knowledge_id),
                "Memberships renew every January.",
                "Membership terms",
                "Replace the previous statement",
            )
        return result

    monkeypatch.setattr(worker, "grounded_candidates", revise_after_grounding)
    Worker()._sweep()
    with SessionLocal() as db:
        assert db.get(Knowledge, knowledge_id).version == 2
    run = client.get(f"/api/v1/operations/{turn_id}", headers=headers).json()
    assert run["turn"]["status"] == "completed"
    assert run["bucket"] == "blocked"
    assert run["evidence"] is None
    assert client.post(f"/api/v1/work-items/{turn_id}/verify", headers=headers).status_code == 409


@pytest.fixture
def lexical_provider():
    from brain.embeddings import HashingEmbedder, reset_embedder, set_embedder

    provider = HashingEmbedder()
    set_embedder(provider)
    yield provider
    reset_embedder()


@pytest.mark.parametrize("revision", ["embedded", "offline", "legacy"])
def test_research_ignores_vectors_from_previous_wording(
    client, headers, lexical_provider, revision
):
    from brain.embeddings import set_embedder

    knowledge_id = seed_fact(client, headers)
    with SessionLocal() as db:
        original = db.get(Knowledge, knowledge_id).embedding
        assert original

    if revision == "offline":
        set_embedder(None)
    response = client.post(
        f"/api/v1/knowledge/{knowledge_id}/supersede",
        headers=headers,
        json={
            "statement": "Memberships renew every January.",
            "rationale": "Annual memberships",
            "change_note": "Switch to renewal terms",
        },
    )
    assert response.status_code == 200
    set_embedder(lexical_provider)
    with SessionLocal() as db:
        item = db.get(Knowledge, knowledge_id)
        if revision == "legacy":
            item.embedding = original
            item.embedding_version = None
            db.commit()
        elif revision == "offline":
            assert item.embedding is None and item.embedding_model is None
        else:
            assert item.current_embedding and item.current_embedding != original

    question = "Is the refund window thirty days for every customer?"
    turn_id = assign(client, headers, goal=question).json()["turn_id"]
    Worker()._sweep()
    run = client.get(f"/api/v1/operations/{turn_id}", headers=headers).json()
    assert run["bucket"] == "blocked"
    assert run["evidence"] is None
    assert client.post(f"/api/v1/work-items/{turn_id}/verify", headers=headers).status_code == 409
    if revision == "legacy":
        result = client.post("/api/v1/knowledge/reindex", headers=headers)
        assert result.json()["embedded"] == 1
        with SessionLocal() as db:
            assert db.get(Knowledge, knowledge_id).embedding_version == 2


def test_reindex_does_not_block_assignments_during_provider_calls(client, headers):
    from brain.embeddings import HashingEmbedder, reset_embedder, set_embedder
    from brain.services import reindex_knowledge_embeddings

    ids = [seed_fact(client, headers, days=days) for days in ("ten", "thirty")]
    statuses = []

    class AssigningEmbedder(HashingEmbedder):
        def embed(self, text):
            statuses.append(assign(client, headers).status_code)
            return super().embed(text)

    set_embedder(AssigningEmbedder())
    try:
        with SessionLocal() as db:
            workspace_id = ensure_default_workspace(db).id
            result = reindex_knowledge_embeddings(db, workspace_id, force=True)
    finally:
        reset_embedder()
    assert statuses == [201, 201]
    assert result["embedded"] == 2
    with SessionLocal() as db:
        assert all(db.get(Knowledge, i).current_embedding for i in ids)


def test_run_detail_is_consistent_when_worker_finishes_during_read(client, headers, monkeypatch):
    from brain import operations

    knowledge_id = seed_fact(client, headers)
    turn_id = assign(client, headers).json()["turn_id"]
    worker = Worker()
    runs = operations._runs

    def finish_before_query(access):
        worker._sweep()
        return runs(access)

    monkeypatch.setattr(operations, "_runs", finish_before_query)
    run = client.get(f"/api/v1/operations/{turn_id}", headers=headers).json()
    assert run["bucket"] == "needs_me"
    assert run["evidence"]["id"] == knowledge_id
    assert run["turn"]["status"] == "completed"
    assert run["turn"]["steps_used"] == len(run["turn"]["steps"]) == 1


def test_worker_looks_past_stale_ask_citations(client, headers):
    from brain.access import ReadScope
    from brain.services import answer_question

    ids = {seed_fact(client, headers, days=days) for days in ("ten", "twenty", "thirty", "sixty")}
    with SessionLocal() as db:
        scope = ReadScope(ensure_default_workspace(db).id, "member")
        question = "What is our refund window?"
        citations = answer_question(db, scope, question, write=False).citations
    assert len(citations) == 3
    (remaining,) = ids.difference(c.knowledge_id for c in citations)
    for citation in citations:
        changed = client.post(
            f"/api/v1/sources/{citation.source_id}/versions",
            headers=headers,
            json={
                "content": "Please contact support for the latest terms.",
                "change_note": "Updated",
            },
        )
        assert changed.status_code == 201
    turn_id = assign(client, headers, goal=question).json()["turn_id"]
    Worker()._sweep()
    run = client.get(f"/api/v1/operations/{turn_id}", headers=headers).json()
    assert run["bucket"] == "needs_me"
    assert run["evidence"]["id"] == remaining
    assert client.post(f"/api/v1/work-items/{turn_id}/verify", headers=headers).status_code == 204


def test_replaced_source_blocks_verification_and_hides_old_excerpt(client, headers):
    knowledge_id = seed_fact(client, headers)
    turn_id = assign(client, headers).json()["turn_id"]
    Worker()._sweep()
    detail = f"/api/v1/operations/{turn_id}"
    assert client.get(detail, headers=headers).json()["bucket"] == "needs_me"
    with SessionLocal() as db:
        source_id = db.get(Knowledge, knowledge_id).source_id
    replacement = client.post(
        f"/api/v1/sources/{source_id}/versions",
        headers=headers,
        json={
            "content": "The refund window is fourteen days for every customer.",
            "change_note": "New policy",
        },
    )
    assert replacement.status_code == 201
    run = client.get(detail, headers=headers).json()
    assert run["bucket"] == "blocked"
    assert run["evidence"] is None
    assert client.post(f"/api/v1/work-items/{turn_id}/verify", headers=headers).status_code == 409


def test_expired_lease_cannot_commit_research_after_takeover(client, headers, monkeypatch):
    from brain import worker

    seed_fact(client, headers)
    turn_id = assign(client, headers).json()["turn_id"]
    later = datetime.now(UTC) + timedelta(seconds=worker.LEASE_DURATION + 60)
    with SessionLocal() as first, SessionLocal() as second:
        (original,) = worker._claim_pending_turns(first, "first")
        monkeypatch.setattr(worker, "_now_utc", lambda: later)
        (reclaimed,) = worker._claim_pending_turns(second, "second")
        assert not worker._finish_claim(first, original, "first", "failed", "worker_error")
        worker._process_turn(second, reclaimed, "second")
    detail = client.get(f"/api/v1/operations/{turn_id}", headers=headers).json()
    assert detail["bucket"] == "needs_me"
    assert len(detail["turn"]["steps"]) == 1


def test_failure_is_terminal_and_preserves_the_audit_trail(client, headers, monkeypatch):
    from brain import worker

    def unavailable(*args, **kwargs):
        raise RuntimeError("Temporary retrieval issue")

    monkeypatch.setattr(worker, "grounded_candidates", unavailable)
    turn_id = assign(client, headers).json()["turn_id"]
    Worker()._sweep()
    detail = client.get(f"/api/v1/operations/{turn_id}", headers=headers).json()
    assert detail["bucket"] == "blocked"
    assert detail["turn"]["status"] == "failed"
    assert detail["turn"]["steps"][0]["kind"] == "error"
    assert detail["evidence"] is None
    assert client.post(f"/api/v1/work-items/{turn_id}/verify", headers=headers).status_code == 409


def test_competing_workers_and_a_stop_after_claim(client, headers):
    from brain.worker import _claim_pending_turns, _process_turn

    turn_id = assign(client, headers).json()["turn_id"]
    with SessionLocal() as first, SessionLocal() as second:
        (turn,) = _claim_pending_turns(first, "one")
        assert _claim_pending_turns(second, "two") == []
        assert client.post(f"/api/v1/turns/{turn_id}/stop", headers=headers).status_code == 200
        _process_turn(first, turn, "one")
    detail = client.get(f"/api/v1/operations/{turn_id}", headers=headers).json()
    assert detail["turn"]["status"] == "cancelled"
    assert detail["turn"]["steps_used"] == 0
    assert detail["bucket"] == "history"


def test_ordinary_event_uses_original_question_and_records_transcript(client, headers):
    seed_fact(client, headers)
    turn_id = client.post(
        "/api/v1/events",
        headers=headers,
        json={"channel": "#support", "text": "What is the refund window?", "addressed": True},
    ).json()["turn"]["id"]
    Worker()._sweep()
    detail = client.get(f"/api/v1/operations/{turn_id}", headers=headers)
    assert "thirty days" in detail.text
    assert detail.json()["bucket"] == "history"
