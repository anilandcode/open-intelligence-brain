from sqlalchemy import func, select
from sqlalchemy.orm import Session

from brain.access import ensure_default_workspace, grant_workspace
from brain.database import Base, engine
from brain.models import (
    DEFAULT_WORKSPACE_ID,
    Knowledge,
    KnowledgeEdge,
    KnowledgeRevision,
    Proposal,
    ProposalEvidence,
    Source,
    SourceVersion,
    new_id,
)
from brain.services import backfill_provenance


def test_requires_owner_token(client):
    response = client.get("/api/v1/sources")
    assert response.status_code == 401


def test_source_to_canonical_to_grounded_answer(client, headers):
    source_response = client.post(
        "/api/v1/sources",
        headers=headers,
        json={
            "title": "Founder design interview",
            "kind": "interview",
            "sensitivity": "private",
            "content": "We believe evidence-backed design decisions are easier to defend and reuse. The system should preserve the source behind every approved claim.",
        },
    )
    assert source_response.status_code == 201
    assert source_response.json()["proposal_count"] == 2

    proposals = client.get("/api/v1/proposals", headers=headers).json()
    assert len(proposals) == 2

    # Approve the claim the question is about. Approving the other sentence
    # used to pass too, but only because the templated rationale ("…wording and
    # evidence…") matched the word "evidence"; that is now a near match.
    claim = next(p for p in proposals if "evidence-backed" in p["statement"])
    approval = client.post(
        f"/api/v1/proposals/{claim['id']}/approve",
        headers=headers,
        json={},
    )
    assert approval.status_code == 200
    knowledge = approval.json()
    assert knowledge["status"] == "canonical"

    answer = client.post(
        "/api/v1/chat",
        headers=headers,
        json={"question": "Why are evidence-backed design decisions useful?"},
    )
    assert answer.status_code == 200
    assert answer.json()["grounded"] is True
    assert answer.json()["citations"][0]["source_id"] == source_response.json()["id"]


def test_chat_abstains_without_approved_knowledge(client, headers):
    answer = client.post(
        "/api/v1/chat", headers=headers, json={"question": "What is our launch price?"}
    )
    assert answer.status_code == 200
    assert answer.json()["grounded"] is False
    assert answer.json()["citations"] == []


def test_knowledge_list_limit_can_be_raised(client, headers):
    for index in range(55):
        source_response = client.post(
            "/api/v1/sources",
            headers=headers,
            json={
                "title": f"Pagination source {index}",
                "kind": "note",
                "sensitivity": "private",
                "content": (
                    f"Pagination fact {index} is a distinct canonical statement with "
                    f"marker{index}, token{index}, and reference{index}."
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

    default_list = client.get("/api/v1/knowledge", headers=headers)
    assert default_list.status_code == 200, default_list.text
    assert len(default_list.json()) == 50

    expanded_list = client.get("/api/v1/knowledge", headers=headers, params={"limit": 120})
    assert expanded_list.status_code == 200, expanded_list.text
    assert len(expanded_list.json()) > 50

    invalid_limit = client.get("/api/v1/knowledge", headers=headers, params={"limit": 501})
    assert invalid_limit.status_code == 422


def test_proposal_cannot_be_approved_twice(client, headers):
    client.post(
        "/api/v1/sources",
        headers=headers,
        json={
            "title": "Decision note",
            "kind": "decision",
            "sensitivity": "internal",
            "content": "We decided that every important knowledge item needs an inspectable source before public use.",
        },
    )
    proposal_id = client.get("/api/v1/proposals", headers=headers).json()[0]["id"]
    first = client.post(f"/api/v1/proposals/{proposal_id}/approve", headers=headers, json={})
    second = client.post(f"/api/v1/proposals/{proposal_id}/approve", headers=headers, json={})
    assert first.status_code == 200
    assert second.status_code == 409


def test_export_is_portable_and_versioned(client, headers):
    response = client.get("/api/v1/export", headers=headers)
    assert response.status_code == 200
    assert response.json()["schema_version"] == 4
    assert response.json()["exported_from"] == "open-intelligence-brain"
    assert response.json()["workspace"]["id"] == DEFAULT_WORKSPACE_ID
    assert "source_versions" in response.json()
    assert "knowledge_revisions" in response.json()


def test_source_versions_are_hashed_and_make_old_knowledge_stale(client, headers):
    source = client.post(
        "/api/v1/sources",
        headers=headers,
        json={
            "title": "Versioned decision",
            "kind": "decision",
            "sensitivity": "private",
            "content": "We decided that every approved claim must retain exact evidence from its source.",
        },
    ).json()
    assert source["current_version"] == 1
    assert len(source["content_hash"]) == 64

    proposal = client.get("/api/v1/proposals", headers=headers).json()[0]
    knowledge = client.post(
        f"/api/v1/proposals/{proposal['id']}/approve",
        headers=headers,
        json={},
    ).json()
    assert knowledge["stale"] is False

    version = client.post(
        f"/api/v1/sources/{source['id']}/versions",
        headers=headers,
        json={
            "content": (
                "We decided that every approved claim must retain exact evidence and "
                "receive a new review when the source changes."
            ),
            "change_note": "Clarified the review requirement",
        },
    )
    assert version.status_code == 201
    assert version.json()["version"] == 2
    assert version.json()["span_count"] == 1
    backup = client.get("/api/v1/export", headers=headers).json()
    latest = next(item for item in backup["source_versions"] if item["id"] == version.json()["id"])
    span = next(
        item for item in backup["source_spans"] if item["source_version_id"] == latest["id"]
    )
    assert latest["content"][span["start_offset"] : span["end_offset"]] == span["text"]
    assert len(span["span_hash"]) == 64

    refreshed = client.get("/api/v1/knowledge", headers=headers).json()[0]
    assert refreshed["id"] == knowledge["id"]
    assert refreshed["stale"] is True
    integrity = client.get("/api/v1/integrity", headers=headers).json()
    assert integrity["stale_count"] == 1

    duplicate = client.post(
        f"/api/v1/sources/{source['id']}/versions",
        headers=headers,
        json={
            "content": version.json()["content"],
            "change_note": "Accidental duplicate",
        },
    )
    assert duplicate.status_code == 409


def test_knowledge_supersession_preserves_revision_history(client, headers):
    client.post(
        "/api/v1/sources",
        headers=headers,
        json={
            "title": "Revision decision",
            "kind": "decision",
            "sensitivity": "internal",
            "content": "We decided that canonical language must be revised through an explicit human action.",
        },
    )
    proposal = client.get("/api/v1/proposals", headers=headers).json()[0]
    knowledge = client.post(
        f"/api/v1/proposals/{proposal['id']}/approve", headers=headers, json={}
    ).json()
    superseded = client.post(
        f"/api/v1/knowledge/{knowledge['id']}/supersede",
        headers=headers,
        json={
            "statement": (
                "Canonical language must be revised through an explicit, recorded human action."
            ),
            "rationale": "The revision makes the audit requirement explicit.",
            "change_note": "Clarified that revisions are recorded",
        },
    )
    assert superseded.status_code == 200
    assert superseded.json()["version"] == 2
    assert superseded.json()["revision_count"] == 2

    revisions = client.get(f"/api/v1/knowledge/{knowledge['id']}/revisions", headers=headers).json()
    assert [revision["revision"] for revision in revisions] == [2, 1]
    assert revisions[1]["statement"] == knowledge["statement"]


def test_integrity_reports_possible_opposite_polarity_conflicts(client, headers):
    for title, content in [
        (
            "Positive policy",
            "We decided that coding agents should retain approved evidence in every context package.",
        ),
        (
            "Negative policy",
            "We decided that coding agents should not retain approved evidence in every context package.",
        ),
    ]:
        client.post(
            "/api/v1/sources",
            headers=headers,
            json={
                "title": title,
                "kind": "decision",
                "sensitivity": "internal",
                "content": content,
            },
        )
    for proposal in client.get("/api/v1/proposals", headers=headers).json():
        client.post(f"/api/v1/proposals/{proposal['id']}/approve", headers=headers, json={})

    integrity = client.get("/api/v1/integrity", headers=headers).json()
    assert integrity["conflict_count"] == 1
    assert integrity["issues"][0]["kind"] == "possible_conflict"


def test_deletion_preview_never_deletes_and_blocks_dependencies(client, headers):
    source = client.post(
        "/api/v1/sources",
        headers=headers,
        json={
            "title": "Protected source",
            "kind": "note",
            "sensitivity": "private",
            "content": "We learned that deletion should be previewed before dependent knowledge is affected.",
        },
    ).json()
    proposal = client.get("/api/v1/proposals", headers=headers).json()[0]
    client.post(f"/api/v1/proposals/{proposal['id']}/approve", headers=headers, json={})

    preview = client.get(f"/api/v1/sources/{source['id']}/deletion-preview", headers=headers).json()
    assert preview["blocked"] is True
    assert preview["canonical_items"] == 1
    assert len(client.get("/api/v1/sources", headers=headers).json()) == 1

    # Reviewed deletion execution must fail closed with HTTP 409 when canonical knowledge depends on it
    del_blocked = client.delete(f"/api/v1/sources/{source['id']}", headers=headers)
    assert del_blocked.status_code == 409
    assert "approved knowledge" in del_blocked.json()["detail"].lower()
    assert len(client.get("/api/v1/sources", headers=headers).json()) == 1


def test_reviewed_source_deletion_executes_when_unblocked(client, headers):
    source = client.post(
        "/api/v1/sources",
        headers=headers,
        json={
            "title": "Ephemeral unapproved source",
            "kind": "note",
            "sensitivity": "internal",
            "content": "We learned that an unapproved source with zero canonical items can be safely deleted.",
        },
    ).json()
    preview = client.get(f"/api/v1/sources/{source['id']}/deletion-preview", headers=headers).json()
    assert preview["blocked"] is False
    assert preview["canonical_items"] == 0
    assert preview["proposals"] >= 1

    # Member role cannot delete sources (requires owner/admin)
    with Session(engine) as db:
        workspace = ensure_default_workspace(db)
        grant_workspace(db, workspace, "member-del-token", role="member")
        db.commit()
    member_res = client.delete(
        f"/api/v1/sources/{source['id']}",
        headers={"X-Brain-Token": "member-del-token"},
    )
    assert member_res.status_code == 403

    # Owner/admin executes reviewed deletion
    res = client.delete(f"/api/v1/sources/{source['id']}", headers=headers)
    assert res.status_code == 200
    body = res.json()
    assert body["deleted"] is True
    assert body["source_id"] == source["id"]
    assert body["versions_deleted"] >= 1
    assert body["proposals_deleted"] >= 1

    # Source and its unapproved proposals are gone
    assert len(client.get("/api/v1/sources", headers=headers).json()) == 0
    assert len(client.get("/api/v1/proposals", headers=headers).json()) == 0


def test_backup_restores_same_canonical_result_into_empty_workspace(client, headers):
    client.post(
        "/api/v1/sources",
        headers=headers,
        json={
            "title": "Backup decision",
            "kind": "decision",
            "sensitivity": "private",
            "content": "We decided that a verified backup must reproduce the same canonical knowledge.",
        },
    )
    proposal = client.get("/api/v1/proposals", headers=headers).json()[0]
    approved = client.post(
        f"/api/v1/proposals/{proposal['id']}/approve", headers=headers, json={}
    ).json()
    second_source = client.post(
        "/api/v1/sources",
        headers=headers,
        json={
            "title": "Backup launch notes",
            "kind": "note",
            "sensitivity": "private",
            "content": "The launch team meets in Oslo each Wednesday to plan validation tests.",
        },
    ).json()
    second_proposal = next(
        row
        for row in client.get("/api/v1/proposals", headers=headers).json()
        if row["source_id"] == second_source["id"]
    )
    second_approved = client.post(
        f"/api/v1/proposals/{second_proposal['id']}/approve", headers=headers, json={}
    ).json()
    with Session(engine) as db:
        first_item = db.get(Knowledge, approved["id"])
        db.add(
            KnowledgeEdge(
                id=new_id("edge"),
                workspace_id=first_item.workspace_id,
                from_knowledge_id=second_approved["id"],
                to_knowledge_id=approved["id"],
                relation="extends",
            )
        )
        db.commit()
    backup = client.get("/api/v1/export", headers=headers).json()
    assert len(backup["knowledge_edges"]) == 1

    blocked_preview = client.post(
        "/api/v1/restore/preview",
        headers=headers,
        json={"backup": backup},
    ).json()
    assert blocked_preview["valid"] is False
    assert blocked_preview["empty_workspace"] is False

    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    # Wiping the schema removed the workspace and its grant, so recreate the
    # single-company starting state the application bootstraps on every boot.
    with Session(engine) as db:
        workspace = ensure_default_workspace(db)
        grant_workspace(db, workspace, "test-token", role="owner")
        db.commit()

    preview = client.post(
        "/api/v1/restore/preview",
        headers=headers,
        json={"backup": backup},
    ).json()
    assert preview["valid"] is True

    tampered = {
        **backup,
        "knowledge_edges": [
            {**backup["knowledge_edges"][0], "to_knowledge_id": "know_not_in_backup"}
        ],
    }
    tampered_preview = client.post(
        "/api/v1/restore/preview", headers=headers, json={"backup": tampered}
    ).json()
    assert tampered_preview["valid"] is False
    assert any(
        "Invalid knowledge_edges rows" in blocker for blocker in tampered_preview["blockers"]
    )
    rejected_restore = client.post(
        "/api/v1/restore",
        headers=headers,
        json={"backup": tampered, "confirm_empty_workspace": True},
    )
    assert rejected_restore.status_code == 409
    restored = client.post(
        "/api/v1/restore",
        headers=headers,
        json={"backup": backup, "confirm_empty_workspace": True},
    )
    assert restored.status_code == 200
    restored_knowledge = client.get("/api/v1/knowledge", headers=headers).json()
    restored_by_id = {item["id"]: item for item in restored_knowledge}
    assert restored_by_id[approved["id"]]["statement"] == approved["statement"]
    assert restored_by_id[second_approved["id"]]["statement"] == second_approved["statement"]
    restored_edges = client.get(f"/api/v1/knowledge/{second_approved['id']}/edges", headers=headers)
    assert restored_edges.status_code == 200
    assert [
        (edge["relation"], edge["direction"], edge["other_id"]) for edge in restored_edges.json()
    ] == [("extends", "outgoing", approved["id"])]


def test_pre_m2_records_receive_provenance_without_wording_changes():
    with Session(engine) as db:
        # The workspace row must exist first: sources.workspace_id is a foreign
        # key to workspaces.id, and the model's default points at
        # DEFAULT_WORKSPACE_ID. SQLite does not enforce that reference and the
        # autouse fixture only creates empty tables, so this insert silently
        # referenced a workspace that did not exist until PostgreSQL rejected it.
        ensure_default_workspace(db)
        db.commit()

        source = Source(
            id="src_legacy",
            title="Legacy note",
            kind="note",
            sensitivity="private",
            content="We learned that compatibility migrations must preserve approved wording exactly.",
        )
        proposal = Proposal(
            id="prop_legacy",
            source_id=source.id,
            type="lesson",
            statement=source.content,
            rationale="Legacy proposal",
            source_excerpt=source.content,
            status="approved",
        )
        knowledge = Knowledge(
            id="know_legacy",
            proposal_id=proposal.id,
            source_id=source.id,
            type="lesson",
            statement=source.content,
            rationale="Legacy rationale",
            source_excerpt=source.content,
        )
        # Add and flush in dependency order. Knowledge has no relationship() to
        # Proposal, so the unit of work cannot infer that proposals must be
        # inserted first; add_all() lets it flush knowledge before its proposal
        # exists. SQLite does not enforce foreign keys by default and so tolerated
        # this for as long as the suite ran on SQLite alone — PostgreSQL rejects
        # it with a ForeignKeyViolation.
        db.add(source)
        db.flush()
        db.add(proposal)
        db.flush()
        db.add(knowledge)
        db.commit()
        original = knowledge.statement

        backfill_provenance(db, DEFAULT_WORKSPACE_ID)

        assert db.scalar(select(func.count(SourceVersion.id))) == 1
        assert db.scalar(select(func.count(ProposalEvidence.proposal_id))) == 1
        assert db.scalar(select(func.count(KnowledgeRevision.id))) == 1
        assert db.get(Knowledge, knowledge.id).statement == original


def test_unknown_api_path_is_404_not_spa_html(client):
    """The SPA catch-all must not answer API typos with 200 HTML.

    Serving index.html for an unknown /api/v1 path hides endpoint mistakes from
    every client that trusts status codes; with the frontend mounted on the
    same origin this becomes reachable in production, so it needs a real 404.
    """
    response = client.get("/api/v1/definitely-not-an-endpoint")
    assert response.status_code == 404
    assert "text/html" not in response.headers.get("content-type", "")
