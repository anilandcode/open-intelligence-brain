import json
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, inspect, select

from brain import llm
from brain.access import ensure_default_workspace
from brain.credentials import create_api_credential
from brain.database import SessionLocal, engine
from brain.dreaming import claim_due, dream, enqueue
from brain.migrate import ensure_dream_runs_table
from brain.models import (
    DEFAULT_WORKSPACE_ID,
    DreamRun,
    Entity,
    Knowledge,
    KnowledgeEntity,
    Proposal,
    ProposalEvidence,
    SourceSpan,
    Workspace,
)


def _capture(client, headers, title, content, kind="note"):
    response = client.post(
        "/api/v1/sources",
        headers=headers,
        json={
            "title": title,
            "kind": kind,
            "sensitivity": "internal",
            "content": content,
        },
    )
    assert response.status_code == 201, response.text
    source = response.json()
    proposals = client.get("/api/v1/proposals?status=proposed", headers=headers).json()
    proposal = next(item for item in proposals if item["source_id"] == source["id"])
    return source, proposal


def _approve(client, headers, proposal):
    response = client.post(
        f"/api/v1/proposals/{proposal['id']}/approve",
        headers=headers,
        json={"statement": proposal["statement"], "rationale": proposal["rationale"]},
    )
    assert response.status_code == 200, response.text
    return response.json()


def _create_canonical_facts(client, headers, speaker=False):
    source1, first = _capture(
        client,
        headers,
        "Project interview" if speaker else "Project record",
        "Project Orion supports rapid offline data transfer between field devices.",
        kind="transcript" if speaker else "note",
    )
    source2, second = _capture(
        client,
        headers,
        "Project records",
        "Project Orion stores encrypted local data for its field devices.",
    )
    if speaker:
        with SessionLocal() as db:
            evidence = db.get(ProposalEvidence, first["id"])
            span = db.get(SourceSpan, evidence.source_span_id)
            span.speaker = "Priya"
            db.commit()
    return _approve(client, headers, first), _approve(client, headers, second)


class FakeModel:
    model = "offline-test-model"

    def __init__(self, reply):
        self.reply = reply
        self.calls = []

    def complete_json(self, system, user):
        self.calls.append(user)
        return self.reply


def test_source_ingest_enqueues_and_coalesces_a_workspace_run(client, headers):
    _capture(
        client,
        headers,
        "First source",
        "The first research source contains enough useful material for review.",
    )
    with SessionLocal() as db:
        runs = list(db.scalars(select(DreamRun)).all())
        assert len(runs) == 1
        run_id = runs[0].id
        requested_at = runs[0].requested_at

        now = datetime.now(UTC) + timedelta(seconds=10)
        coalesced = enqueue(db, DEFAULT_WORKSPACE_ID, now=now)
        db.commit()

        assert coalesced.id == run_id
        assert coalesced.requested_at == requested_at
        assert coalesced.not_before == now + timedelta(seconds=60)

    _capture(
        client,
        headers,
        "Second source",
        "The second research source contains separate useful material for review.",
    )
    with SessionLocal() as db:
        assert db.scalar(select(func.count(DreamRun.id))) == 1


def test_dream_run_lease_is_single_claim_and_expired_leases_are_reclaimed(client, headers):
    client.get("/api/v1/overview", headers=headers)
    now = datetime.now(UTC)
    with SessionLocal() as db:
        ensure_default_workspace(db)
        run = DreamRun(
            id="drm_lease_test",
            workspace_id=DEFAULT_WORKSPACE_ID,
            requested_at=now,
            not_before=now - timedelta(seconds=1),
        )
        db.add(run)
        db.commit()

    with SessionLocal() as first, SessionLocal() as second:
        assert claim_due(first, "worker-one", now) == ["drm_lease_test"]
        assert claim_due(second, "worker-two", now) == []
        run = second.get(DreamRun, "drm_lease_test")
        run.lease_expires_at = now - timedelta(seconds=1)
        second.commit()
        assert claim_due(second, "worker-two", now) == ["drm_lease_test"]


def test_dreaming_migration_is_idempotent(client, headers):
    client.get("/api/v1/overview", headers=headers)
    DreamRun.__table__.drop(engine)
    assert ensure_dream_runs_table() == ["dream_runs"]
    assert ensure_dream_runs_table() == []
    assert inspect(engine).has_table("dream_runs")


def test_dedupe_notes_are_idempotent_and_never_change_proposal_status(client, headers):
    _, canonical_proposal = _capture(
        client,
        headers,
        "Canonical source",
        "Acme uses a blue database for analytics.",
    )
    canonical = _approve(client, headers, canonical_proposal)
    _, first = _capture(
        client,
        headers,
        "Pending source one",
        "Different initial wording from the first independent research source.",
    )
    _, second = _capture(
        client,
        headers,
        "Pending source two",
        "Different initial wording from the second independent research source.",
    )
    with SessionLocal() as db:
        first_row = db.get(Proposal, first["id"])
        second_row = db.get(Proposal, second["id"])
        first_row.statement = canonical_proposal["statement"]
        second_row.statement = canonical_proposal["statement"]
        first_row.created_at = datetime(2026, 1, 1, tzinfo=UTC)
        second_row.created_at = datetime(2026, 1, 2, tzinfo=UTC)
        before = db.scalar(select(func.count(Knowledge.id)))
        stats = dream(db, DEFAULT_WORKSPACE_ID)
        db.commit()

        assert stats["duplicates_flagged"] >= 3
        db.refresh(first_row)
        db.refresh(second_row)
        first_notes = json.loads(first_row.critic_notes)
        second_notes = json.loads(second_row.critic_notes)
        assert any(
            note["message"] == f"Possible duplicate of knowledge {canonical['id']}"
            for note in first_notes
        )
        assert any(
            note["message"] == f"Possible duplicate of knowledge {canonical['id']}"
            for note in second_notes
        )
        assert any(
            note["message"] == f"Possible duplicate of proposal {first['id']}"
            for note in second_notes
        )
        assert first_row.status == second_row.status == "proposed"
        assert db.scalar(select(func.count(Knowledge.id))) == before

        repeated = dream(db, DEFAULT_WORKSPACE_ID)
        db.commit()
        assert repeated["duplicates_flagged"] == 0
        assert (
            sum(
                note["message"] == f"Possible duplicate of knowledge {canonical['id']}"
                for note in json.loads(second_row.critic_notes)
            )
            == 1
        )


def test_dream_refreshes_new_relation_after_later_approval_and_skips_derives_without_model(
    client, headers
):
    _, first = _capture(
        client,
        headers,
        "Initial source",
        "Acme uses a blue database for analytics.",
    )
    _, later = _capture(
        client,
        headers,
        "Follow-up source",
        "Acme uses a blue database for analytics, and nightly backups run automatically.",
    )
    assert later["relation"] == "new"
    approved = _approve(client, headers, first)
    llm.set_chat_model(None)
    try:
        with SessionLocal() as db:
            before = db.scalar(select(func.count(Knowledge.id)))
            stats = dream(db, DEFAULT_WORKSPACE_ID)
            db.commit()
            refreshed = db.get(Proposal, later["id"])
            assert stats["relations_refreshed"] == 1
            assert stats["derives_skipped"] == "no_model"
            assert refreshed.relation == "extends"
            assert refreshed.target_knowledge_id == approved["id"]
            assert db.scalar(select(func.count(Knowledge.id))) == before
    finally:
        llm.reset_chat_model()


def test_dream_excludes_expired_canonical_items_from_all_inputs(client, headers):
    first, second = _create_canonical_facts(client, headers)
    _, pending = _capture(
        client,
        headers,
        "Pending update",
        "A separate source with a pending update for review.",
    )
    reply = {
        "statement": "Field devices can synchronize after reconnecting to a network.",
        "premise_ids": [first["id"], second["id"]],
        "rationale": "The two approved facts support this conclusion.",
    }
    model = FakeModel(reply)
    llm.set_chat_model(model)
    try:
        with SessionLocal() as db:
            expired_at = datetime.now(UTC) - timedelta(days=1)
            entity = Entity(
                id="ent_expired_dream_group",
                workspace_id=DEFAULT_WORKSPACE_ID,
                kind="project",
                name="Expired dreaming group",
                key="expired dreaming group",
                aliases="[]",
            )
            db.add(entity)
            db.flush()
            for item_id in (first["id"], second["id"]):
                item = db.get(Knowledge, item_id)
                item.expires_at = expired_at
                db.add(KnowledgeEntity(knowledge_id=item_id, entity_id=entity.id))
            pending_row = db.get(Proposal, pending["id"])
            pending_row.statement = first["statement"]
            db.commit()

        with SessionLocal() as db:
            stats = dream(db, DEFAULT_WORKSPACE_ID)
            db.commit()
            pending_row = db.get(Proposal, pending["id"])

            assert stats["duplicates_flagged"] == 0
            assert stats["relations_refreshed"] == 0
            assert stats["derived_created"] == 0
            assert pending_row.status == "proposed"
            assert pending_row.relation == "new"
            assert pending_row.target_knowledge_id is None
            assert model.calls == []
            assert (
                db.scalar(select(func.count(Proposal.id)).where(Proposal.inferred.is_(True))) == 0
            )
    finally:
        llm.reset_chat_model()


def test_fake_model_creates_only_a_derived_pending_proposal_with_speaker_rationale(client, headers):
    first, second = _create_canonical_facts(client, headers, speaker=True)
    reply = {
        "statement": "Field devices can synchronize after reconnecting to a network.",
        "premise_ids": [first["id"], second["id"]],
        "rationale": "The two facts describe compatible device capabilities.",
    }
    llm.set_chat_model(FakeModel(reply))
    try:
        with SessionLocal() as db:
            before = db.scalar(select(func.count(Knowledge.id)))
            stats = dream(db, DEFAULT_WORKSPACE_ID)
            db.commit()
            derived = list(
                db.scalars(
                    select(Proposal).where(
                        Proposal.workspace_id == DEFAULT_WORKSPACE_ID,
                        Proposal.inferred.is_(True),
                    )
                ).all()
            )
            assert stats["derived_created"] == 1
            assert stats["derives_skipped"] == ""
            assert len(derived) == 1
            assert derived[0].status == "proposed"
            assert derived[0].relation == "derives"
            assert set(json.loads(derived[0].derived_from)) == {first["id"], second["id"]}
            assert "Based on what Priya said in Project interview" in derived[0].rationale
            assert db.scalar(select(func.count(Knowledge.id))) == before
    finally:
        llm.reset_chat_model()


@pytest.mark.parametrize("reply_kind", ["foreign_premise", "single_premise", "duplicate"])
def test_bad_model_replies_do_not_create_derived_proposals(client, headers, reply_kind):
    first, second = _create_canonical_facts(client, headers)
    statement = {
        "foreign_premise": "A new unrelated inference.",
        "single_premise": "A new unrelated inference.",
        "duplicate": first["statement"],
    }[reply_kind]
    premise_ids = {
        "foreign_premise": [first["id"], "knowledge_foreign"],
        "single_premise": [first["id"]],
        "duplicate": [first["id"], second["id"]],
    }[reply_kind]
    llm.set_chat_model(
        FakeModel(
            {
                "statement": statement,
                "premise_ids": premise_ids,
                "rationale": "A test reply.",
            }
        )
    )
    try:
        with SessionLocal() as db:
            before = db.scalar(select(func.count(Knowledge.id)))
            stats = dream(db, DEFAULT_WORKSPACE_ID)
            db.commit()
            assert stats["derived_created"] == 0
            assert db.scalar(select(func.count(Knowledge.id))) == before
            assert (
                db.scalar(select(func.count(Proposal.id)).where(Proposal.inferred.is_(True))) == 0
            )
    finally:
        llm.reset_chat_model()


def test_disabled_dreaming_does_not_enqueue_after_ingest(client, headers, monkeypatch):
    from brain.config import get_settings

    monkeypatch.setattr(get_settings(), "dreaming_enabled", False)
    _capture(
        client,
        headers,
        "No dream",
        "This source still becomes proposals while dreaming enqueueing is disabled.",
    )
    with SessionLocal() as db:
        assert db.scalar(select(func.count(DreamRun.id))) == 0


def test_api_key_with_admin_scope_cannot_run_dreaming(client, headers):
    client.get("/api/v1/overview", headers=headers)
    with SessionLocal() as db:
        workspace = db.get(Workspace, DEFAULT_WORKSPACE_ID)
        raw_token, _ = create_api_credential(
            db,
            workspace,
            name="admin key",
            role="admin",
            scopes=["admin"],
        )
        db.commit()

    response = client.post(
        "/api/v1/dreaming/run",
        headers={"X-Brain-Token": raw_token},
    )
    assert response.status_code == 403
