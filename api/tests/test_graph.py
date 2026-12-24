"""Knowledge graph: nodes + edges over approved knowledge (ported edge logic)."""

from __future__ import annotations

from unittest.mock import Mock

from brain.database import SessionLocal
from brain.graph import calculate_semantic_similarity, cosine_similarity
from brain.models import Knowledge, KnowledgeEdge, new_id


def _approve(client, headers, content: str, title: str) -> None:
    client.post(
        "/api/v1/sources",
        headers=headers,
        json={"title": title, "kind": "note", "sensitivity": "private", "content": content},
    )
    proposals = client.get("/api/v1/proposals", headers=headers).json()
    for proposal in proposals:
        client.post(f"/api/v1/proposals/{proposal['id']}/approve", headers=headers, json={})


TWO_FACTS = (
    "The governed brain requires human approval before any candidate becomes "
    "canonical retrievable truth for every agent and service. "
    "Every approved fact keeps a citation back to its exact source excerpt and span."
)


class TestGraphShape:
    def test_document_edges_link_source_to_knowledge(self, client, headers):
        _approve(client, headers, TWO_FACTS, "Governance")
        graph = client.get("/api/v1/graph", headers=headers).json()
        assert graph["documents"] and graph["edges"]
        doc_ids = {d["id"] for d in graph["documents"]}
        mem_ids = {m["id"] for d in graph["documents"] for m in d["memories"]}
        document_edges = [e for e in graph["edges"] if e["edgeType"] == "document"]
        assert document_edges
        for edge in document_edges:
            assert edge["source"] in doc_ids
            assert edge["target"] in mem_ids

    def test_sibling_edges_for_shared_source_facts(self, client, headers):
        _approve(client, headers, TWO_FACTS, "Governance")
        graph = client.get("/api/v1/graph", headers=headers).json()
        mem_ids = {m["id"] for d in graph["documents"] for m in d["memories"]}
        assert len(mem_ids) >= 2  # two facts extracted from one source
        siblings = [e for e in graph["edges"] if e["edgeType"] == "sibling"]
        assert siblings
        assert all(e["source"] in mem_ids and e["target"] in mem_ids for e in siblings)

    def test_stored_extends_edge_wins_over_same_source_sibling(self, client, headers):
        _approve(client, headers, TWO_FACTS, "Governance")
        graph = client.get("/api/v1/graph", headers=headers).json()
        ids = [memory["id"] for document in graph["documents"] for memory in document["memories"]]
        first, second = ids[:2]
        with SessionLocal() as db:
            source = db.get(Knowledge, first)
            edge = KnowledgeEdge(
                id=new_id("edge"),
                workspace_id=source.workspace_id,
                from_knowledge_id=first,
                to_knowledge_id=second,
                relation="extends",
            )
            edge_id = edge.id
            db.add(edge)
            db.commit()

        graph = client.get("/api/v1/graph", headers=headers).json()
        pair_edges = [
            edge for edge in graph["edges"] if {edge["source"], edge["target"]} == {first, second}
        ]
        assert len(pair_edges) == 1
        assert pair_edges[0]["edgeType"] == "extends"
        assert pair_edges[0]["edgeId"] == edge_id
        memories = {
            memory["id"]: memory
            for document in graph["documents"]
            for memory in document["memories"]
        }
        assert memories[first]["memoryRelations"][second] == "extends"

    def test_graph_never_leaks_a_proposal_or_raw_token(self, client, headers):
        _approve(client, headers, TWO_FACTS, "Governance")
        graph = client.get("/api/v1/graph", headers=headers).json()
        payload = str(graph)
        assert "proposed" not in payload  # only approved/canonical appears
        assert headers["X-Brain-Token"] not in payload

    def test_stored_relation_edges_and_inferred_nodes_render(self, client, headers):
        content = (
            "The Aspen team meets every Tuesday to review research findings and plan experiments. "
            "The Birch team stores meeting notes in the shared library for later review. "
            "The Cedar team publishes a monthly summary for partner organizations. "
            "The Dogwood team archives each approved report with its source citation."
        )
        _approve(client, headers, content, "Stored relations")
        graph = client.get("/api/v1/graph", headers=headers).json()
        ids = [memory["id"] for doc in graph["documents"] for memory in doc["memories"]]
        assert len(ids) >= 4
        relations = (
            ("extends", ids[0], ids[1]),
            ("derives", ids[1], ids[2]),
            ("updates", ids[2], ids[3]),
        )
        with SessionLocal() as db:
            for relation, from_id, to_id in relations:
                source = db.get(Knowledge, from_id)
                db.add(
                    KnowledgeEdge(
                        id=new_id("edge"),
                        workspace_id=source.workspace_id,
                        from_knowledge_id=from_id,
                        to_knowledge_id=to_id,
                        relation=relation,
                    )
                )
            db.get(Knowledge, ids[0]).inferred = True
            db.commit()
        graph = client.get("/api/v1/graph", headers=headers).json()
        relation_edges = [
            edge for edge in graph["edges"] if edge["edgeType"] in {"extends", "derives", "updates"}
        ]
        assert {edge["edgeType"] for edge in relation_edges} == {"extends", "derives", "updates"}
        assert all(edge.get("edgeId") and edge.get("createdAt") for edge in relation_edges)
        memories = {
            memory["id"]: memory for doc in graph["documents"] for memory in doc["memories"]
        }
        assert memories[ids[0]]["isInferred"] is True


class TestPortedSimilarity:
    def test_cosine_similarity_matches_dot_product(self):
        assert abs(cosine_similarity([1.0, 0.0], [1.0, 0.0]) - 1.0) < 1e-9
        assert abs(cosine_similarity([1.0, 0.0], [0.0, 1.0])) < 1e-9

    def test_semantic_similarity_clamps_to_unit(self):
        assert calculate_semantic_similarity([1.0], [-1.0]) == 0.0  # negative clamps
        assert abs(calculate_semantic_similarity([1.0], [1.0]) - 1.0) < 1e-9
        # no embeddings → relevance fallback → 0
        assert calculate_semantic_similarity(None, None) == 0.0
        assert calculate_semantic_similarity(None, None, relevance_score=50) == 0.5


class TestGraphSupersessionAndReindex:
    def test_updates_edges_for_superseded_knowledge(self, client, headers, monkeypatch):
        embedder = Mock(model="test")
        embedder.embed.return_value = [1.0, 0.0]
        monkeypatch.setattr("brain.services.get_embedder", lambda: embedder)

        # 1. Capture and approve initial fact
        client.post(
            "/api/v1/sources",
            headers=headers,
            json={
                "title": "Initial Rule",
                "kind": "note",
                "sensitivity": "internal",
                "content": "Our API tokens will expire after 90 days of issue without exception.",
            },
        )
        proposals = client.get("/api/v1/proposals", headers=headers).json()
        item1 = client.post(
            f"/api/v1/proposals/{proposals[0]['id']}/approve", headers=headers, json={}
        ).json()
        assert item1["id"]

        # 2. Capture second fact that supersedes item1
        client.post(
            "/api/v1/sources",
            headers=headers,
            json={
                "title": "Updated Rule",
                "kind": "note",
                "sensitivity": "internal",
                "content": "Our API tokens will expire after 30 days of issue to improve security posture.",
            },
        )
        proposals2 = [
            p
            for p in client.get("/api/v1/proposals", headers=headers).json()
            if p["status"] == "proposed"
        ]
        assert proposals2[0]["relation"] == "update"
        assert proposals2[0]["target_knowledge_id"] == item1["id"]
        item2 = client.post(
            f"/api/v1/proposals/{proposals2[0]['id']}/approve",
            headers=headers,
            json={"supersedes_knowledge_id": item1["id"]},
        ).json()
        assert item2["id"]
        assert item2["id"] != item1["id"]

        # Active graph (without superseded) should only contain active items
        active_graph = client.get("/api/v1/graph", headers=headers).json()
        active_mem_ids = {m["id"] for d in active_graph["documents"] for m in d["memories"]}
        assert item2["id"] in active_mem_ids
        assert item1["id"] not in active_mem_ids

        # Full evolutionary graph (include_superseded=true)
        full_graph = client.get("/api/v1/graph?include_superseded=true", headers=headers).json()
        full_mem_ids = {m["id"] for d in full_graph["documents"] for m in d["memories"]}
        assert item1["id"] in full_mem_ids
        assert item2["id"] in full_mem_ids

        updates_edges = [e for e in full_graph["edges"] if e["edgeType"] == "updates"]
        assert any(e["source"] == item2["id"] and e["target"] == item1["id"] for e in updates_edges)

    def test_reindex_knowledge_endpoint(self, client, headers):
        resp = client.post("/api/v1/knowledge/reindex", headers=headers)
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert "total" in data
        assert "embedded" in data
        assert "fts_rebuilt" in data
