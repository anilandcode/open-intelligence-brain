from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from brain.access import ensure_default_workspace, grant_workspace
from brain.claims import CanonIndex
from brain.database import SessionLocal, engine
from brain.models import (
    Knowledge,
    KnowledgeEdge,
    Proposal,
    ProposalEvidence,
    Source,
    SourceVersion,
    new_id,
)
from brain.services import evaluate_auto_approval

MEMBER = {"X-Brain-Token": "relations-member-token"}


def _create_approved(client, headers, statement: str, *, sensitivity: str = "internal"):
    source_response = client.post(
        "/api/v1/sources",
        headers=headers,
        json={
            "title": f"Relation test {statement[:24]}",
            "kind": "note",
            "sensitivity": sensitivity,
            "content": statement,
        },
    )
    assert source_response.status_code == 201, source_response.text
    source = source_response.json()
    proposals = client.get("/api/v1/proposals", headers=headers).json()
    proposal = next(row for row in proposals if row["source_id"] == source["id"])
    approved = client.post(
        f"/api/v1/proposals/{proposal['id']}/approve",
        headers=headers,
        json={"statement": statement},
    )
    assert approved.status_code == 200, approved.text
    return source, approved.json()


def _grant_member():
    with Session(engine) as db:
        workspace = ensure_default_workspace(db)
        grant_workspace(db, workspace, "relations-member-token", role="member")
        db.commit()


def test_claim_relation_recognizes_extends_updates_and_contradictions():
    base = Knowledge(id="know_base", statement="Mira operates the Northstar service.")
    index = CanonIndex([base])

    relation, target = index.relate(
        "Mira operates the Northstar service and stores backups in Europe."
    )
    assert (relation, target) == ("extends", base.id)

    relation, target = index.relate("Mira operates the Southstar service.")
    assert (relation, target) == ("update", base.id)

    unavailable = Knowledge(
        id="know_unavailable", statement="The Northstar service is not available."
    )
    relation, target = CanonIndex([unavailable]).relate("The Northstar service is available.")
    assert (relation, target) == ("contradiction", unavailable.id)


def test_extends_approval_keeps_both_items_current_and_stores_edge(client, headers):
    _, original = _create_approved(client, headers, "Mira operates the Northstar service.")
    source_response = client.post(
        "/api/v1/sources",
        headers=headers,
        json={
            "title": "Northstar backup detail",
            "kind": "note",
            "sensitivity": "internal",
            "content": "Mira operates the Northstar service and stores backups in Europe.",
        },
    )
    assert source_response.status_code == 201, source_response.text
    proposal = next(
        row
        for row in client.get("/api/v1/proposals", headers=headers).json()
        if row["source_id"] == source_response.json()["id"]
    )
    assert proposal["relation"] == "extends"
    assert proposal["target_knowledge_id"] == original["id"]

    approved = client.post(
        f"/api/v1/proposals/{proposal['id']}/approve",
        headers=headers,
        json={},
    )
    assert approved.status_code == 200, approved.text
    current = client.get("/api/v1/knowledge", headers=headers).json()
    by_id = {item["id"]: item for item in current}
    assert by_id[original["id"]]["status"] == "canonical"
    assert by_id[approved.json()["id"]]["status"] == "canonical"
    edges = client.get(f"/api/v1/knowledge/{approved.json()['id']}/edges", headers=headers)
    assert edges.status_code == 200
    assert [(edge["relation"], edge["direction"], edge["other_id"]) for edge in edges.json()] == [
        ("extends", "outgoing", original["id"])
    ]


def test_derived_proposal_uses_most_sensitive_anchor_and_approval_stores_edges(client, headers):
    private_source, private = _create_approved(
        client,
        headers,
        "The confidential Northstar plan reserves funds for five launch regions.",
        sensitivity="private",
    )
    public_source, public = _create_approved(
        client,
        headers,
        "Northstar has a public launch scheduled for the autumn conference.",
        sensitivity="public",
    )
    response = client.post(
        "/api/v1/proposals/derived",
        headers=headers,
        json={
            "statement": "Northstar will expand its launch across several regions.",
            "rationale": "Both approved premises indicate a multi-region launch.",
            "premise_ids": [public["id"], private["id"], public["id"]],
        },
    )
    assert response.status_code == 201, response.text
    proposal = response.json()
    assert proposal["relation"] == "derives"
    assert proposal["inferred"] is True
    assert proposal["derived_from"] == [public["id"], private["id"]]
    assert [row["id"] for row in proposal["premises"]] == [public["id"], private["id"]]
    assert proposal["source_id"] == private_source["id"]
    assert proposal["source_excerpt"] == ""

    with SessionLocal() as db:
        stored = db.get(Proposal, proposal["id"])
        evidence = db.get(ProposalEvidence, stored.id)
        anchor = db.get(Source, private_source["id"])
        anchor_version_id = db.scalar(
            select(SourceVersion.id)
            .where(SourceVersion.source_id == anchor.id)
            .order_by(SourceVersion.version.desc())
        )
        assert evidence.source_span_id is None
        assert evidence.source_version_id == anchor_version_id
        assert evaluate_auto_approval(db, stored.workspace_id, anchor, stored) is False

    approved = client.post(f"/api/v1/proposals/{proposal['id']}/approve", headers=headers, json={})
    assert approved.status_code == 200, approved.text
    item = approved.json()
    assert item["inferred"] is True
    edges = client.get(f"/api/v1/knowledge/{item['id']}/edges", headers=headers)
    assert edges.status_code == 200
    assert {edge["other_id"] for edge in edges.json()} == {public["id"], private["id"]}
    assert all(edge["relation"] == "derives" for edge in edges.json())
    assert public_source["id"] != private_source["id"]


def test_derived_intake_and_edges_respect_sensitivity(client, headers):
    _grant_member()
    _, private = _create_approved(
        client,
        headers,
        "Private Northstar funding requires executive approval.",
        sensitivity="private",
    )
    _, internal = _create_approved(
        client,
        headers,
        "Internal Northstar planning assigns the launch team.",
        sensitivity="internal",
    )
    response = client.post(
        "/api/v1/proposals/derived",
        headers=MEMBER,
        json={
            "statement": "Northstar launch timing depends on executive approval.",
            "rationale": "The premises connect funding approval with launch planning.",
            "premise_ids": [internal["id"], private["id"]],
        },
    )
    assert response.status_code == 404

    _, visible = _create_approved(
        client,
        headers,
        "Internal Northstar access is limited to the launch team.",
        sensitivity="internal",
    )
    with SessionLocal() as db:
        db.add(
            KnowledgeEdge(
                id=new_id("edge"),
                workspace_id=db.get(Knowledge, visible["id"]).workspace_id,
                from_knowledge_id=visible["id"],
                to_knowledge_id=private["id"],
                relation="extends",
            )
        )
        db.commit()
    owner_edges = client.get(f"/api/v1/knowledge/{visible['id']}/edges", headers=headers)
    member_edges = client.get(f"/api/v1/knowledge/{visible['id']}/edges", headers=MEMBER)
    assert len(owner_edges.json()) == 1
    assert member_edges.status_code == 200
    assert member_edges.json() == []


def test_stale_derived_premise_is_conflict(client, headers):
    _, first = _create_approved(client, headers, "The Northstar group has five launch regions.")
    _, second = _create_approved(client, headers, "The Northstar conference begins in October.")
    proposal_response = client.post(
        "/api/v1/proposals/derived",
        headers=headers,
        json={
            "statement": "Northstar connects the conference with five launch regions.",
            "rationale": "The two reviewed statements jointly support this inference.",
            "premise_ids": [first["id"], second["id"]],
        },
    )
    assert proposal_response.status_code == 201, proposal_response.text
    with SessionLocal() as db:
        premise = db.get(Knowledge, first["id"])
        premise.status = "superseded"
        premise.valid_to = datetime.now(UTC)
        db.commit()
    response = client.post(
        f"/api/v1/proposals/{proposal_response.json()['id']}/approve",
        headers=headers,
        json={},
    )
    assert response.status_code == 409
    assert response.json()["detail"] == "A premise of this derived fact is no longer current"


def test_memory_relation_migration_backfills_updates_idempotently(client, headers):
    _, old = _create_approved(client, headers, "The Northstar service uses region one.")
    _, new = _create_approved(
        client,
        headers,
        "The Redwood committee approved its annual hiring calendar for engineering.",
    )
    with SessionLocal() as db:
        old_row = db.get(Knowledge, old["id"])
        old_row.superseded_by = new["id"]
        old_row.status = "superseded"
        old_row.valid_to = datetime.now(UTC)
        db.commit()

    from brain.migrate import add_memory_relation_schema

    add_memory_relation_schema()
    add_memory_relation_schema()
    with SessionLocal() as db:
        edges = db.scalars(
            select(KnowledgeEdge).where(
                KnowledgeEdge.from_knowledge_id == new["id"],
                KnowledgeEdge.to_knowledge_id == old["id"],
                KnowledgeEdge.relation == "updates",
            )
        ).all()
    assert len(edges) == 1
    assert edges[0].proposal_id is None
    assert edges[0].id.startswith("edge_")


def test_explicit_supersession_stores_updates_edge(client, headers):
    _, old = _create_approved(client, headers, "The Northstar program has five research groups.")
    source_response = client.post(
        "/api/v1/sources",
        headers=headers,
        json={
            "title": "Cedar research notes",
            "kind": "note",
            "sensitivity": "internal",
            "content": "The Cedar program has six field laboratories.",
        },
    )
    proposal = next(
        row
        for row in client.get("/api/v1/proposals", headers=headers).json()
        if row["source_id"] == source_response.json()["id"]
    )
    approved = client.post(
        f"/api/v1/proposals/{proposal['id']}/approve",
        headers=headers,
        json={"supersedes_knowledge_id": old["id"]},
    )
    assert approved.status_code == 200, approved.text
    edges = client.get(f"/api/v1/knowledge/{approved.json()['id']}/edges", headers=headers).json()
    assert any(
        edge["relation"] == "updates"
        and edge["direction"] == "outgoing"
        and edge["other_id"] == old["id"]
        for edge in edges
    )


def test_stated_knowledge_ranks_before_inferred_in_search_and_citations(client, headers):
    _, stated = _create_approved(
        client, headers, "Northstar launch readiness depends on a reliable shipping schedule."
    )
    _, inferred = _create_approved(
        client, headers, "Northstar launch coverage records community events in a planning ledger."
    )
    with SessionLocal() as db:
        db.get(Knowledge, inferred["id"]).inferred = True
        db.commit()

    search = client.get("/api/v1/knowledge", headers=headers, params={"q": "Northstar launch"})
    assert search.status_code == 200
    ranked = {item["id"]: index for index, item in enumerate(search.json())}
    assert ranked[stated["id"]] < ranked[inferred["id"]]
    answer = client.post(
        "/api/v1/chat",
        headers=headers,
        json={"question": "Northstar launch"},
    )
    assert answer.status_code == 200, answer.text
    citations = [citation["knowledge_id"] for citation in answer.json()["citations"]]
    assert citations.index(stated["id"]) < citations.index(inferred["id"])
