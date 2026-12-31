"""Hybrid retrieval: vector + keyword fusion over approved knowledge.

The vector channel is exercised with the deterministic lexical (hashing) embedder
via the `lexical` fixture, which resets after each test. That embedder is a
TEST-ONLY utility — never the retrieval default — because its hash collisions can
false-match unrelated text and break the abstention guarantee. In production the
vector channel runs only on a real neural embedder, or is off (keyword-only).
"""

from __future__ import annotations

import json

import pytest
from sqlalchemy import select

from brain.access import ReadScope, ensure_default_workspace
from brain.database import SessionLocal
from brain.embeddings import HashingEmbedder, get_embedder, reset_embedder, set_embedder
from brain.mcp_server import ask_brain_scoped, search_brain_scoped
from brain.models import Knowledge
from brain.retrieval import _rrf, hybrid_search, search_fts, vector_search
from brain.services import search_knowledge

GOVERNANCE = (
    "The governed brain requires human approval before any candidate becomes "
    "canonical retrievable truth for every agent."
)
PHOTO = "Photosynthesis converts sunlight into chemical energy in green plants."
MONEY = "The federal reserve sets monetary policy to manage inflation."


@pytest.fixture()
def lexical():
    """Turn on the lexical embedder for one test, then restore the default."""
    set_embedder(HashingEmbedder())
    yield
    reset_embedder()


def _approve(client, headers, content: str, title: str) -> None:
    client.post(
        "/api/v1/sources",
        headers=headers,
        json={"title": title, "kind": "note", "sensitivity": "private", "content": content},
    )
    proposal = client.get("/api/v1/proposals", headers=headers).json()[0]
    client.post(f"/api/v1/proposals/{proposal['id']}/approve", headers=headers, json={})


def _scope() -> ReadScope:
    with SessionLocal() as db:
        return ReadScope(ensure_default_workspace(db).id, "owner")


class TestEmbeddingOnApproval:
    def test_approval_stores_an_embedding(self, client, headers, lexical):
        _approve(client, headers, GOVERNANCE, "Governance rule")
        with SessionLocal() as db:
            item = db.scalars(select(Knowledge).where(Knowledge.status == "canonical")).first()
            assert item is not None
            assert item.embedding is not None
            vec = json.loads(item.embedding)
            assert isinstance(vec, list) and len(vec) > 10
            assert item.embedding_model


class TestHybridSearch:
    def test_hybrid_fuses_vector_and_keyword(self, client, headers, lexical):
        _approve(client, headers, GOVERNANCE, "Governance rule")
        with SessionLocal() as db:
            ids = hybrid_search(db, _scope(), "human approval canonical truth")
        assert ids  # keyword + vector fuse to return the approved row

    def test_vector_search_ranks_word_overlap_first(self, client, headers, lexical):
        _approve(client, headers, PHOTO, "Photosynthesis")
        _approve(client, headers, MONEY, "Monetary policy")
        with SessionLocal() as db:
            emb = get_embedder()
            ids = vector_search(db, emb.embed("sunlight green plants"), _scope())
        assert ids
        with SessionLocal() as db:
            first = db.get(Knowledge, ids[0])
        assert "photosynthesis" in first.statement.lower()

    def test_search_knowledge_returns_approved_via_hybrid(self, client, headers, lexical):
        _approve(client, headers, GOVERNANCE, "Governance rule")
        with SessionLocal() as db:
            results = search_knowledge(db, _scope(), "canonical truth approval")
        assert results
        assert any("human approval" in r.statement.lower() for r in results)

    def test_keyword_path_works_without_any_embedder(self, client, headers):
        # Default embedder is None (no neural config) → keyword-only retrieval,
        # the safe production default. It must still answer.
        _approve(client, headers, GOVERNANCE, "Governance rule")
        with SessionLocal() as db:
            ids = hybrid_search(db, _scope(), "human approval truth")
        assert ids  # FTS keyword path answers with no vector channel


@pytest.mark.parametrize("decoys", [0, 12])
def test_offline_paraphrase_with_no_shared_keywords(client, headers, decoys):
    statement = "Start with SQLite plus file-based config for the single-tenant MVP to ship faster."
    question = (
        "Which embedded local database and disk settings format was chosen "
        "for an initial one-customer prototype so delivery moves quickly?"
    )
    _approve(client, headers, statement, "Technical decision")
    distractions = [
        "instruments recorded temperatures in the test chamber",
        "controllers opened valves after the emergency shutdown",
        "sensors detected moisture near the foundation",
        "processors handled transactions without a network connection",
        "cameras photographed trucks entering the warehouse",
        "transmitters shared telemetry with the orbiting satellite",
        "microphones monitored noise during the concert",
        "actuators adjusted the height of the standing desks",
        "displays showed departure times at the train station",
        "circuitry converted sunlight into electricity on the rooftop",
        "timers triggered the lights before sunrise",
        "readers scanned employee badges at the front gate",
    ]
    for distraction in distractions[:decoys]:
        _approve(
            client,
            headers,
            f"Embedded {distraction}.",
            "Sensor readings",
        )
    scope = _scope()
    with SessionLocal() as db:
        exact_ids = search_fts(db, question, limit=12, scope=scope)
        result = search_brain_scoped(question, 12, scope, activity_context=None, db=db)
    assert len(exact_ids) == decoys
    matches = [item for item in result.items if item.statement == statement]
    assert len(matches) == 1
    assert matches[0].knowledge_id not in exact_ids
    if decoys:
        assert result.items[0].knowledge_id == exact_ids[0]
    answer = ask_brain_scoped(question, scope)
    assert answer.grounded is True
    assert [citation.knowledge_id for citation in answer.citations] == [matches[0].knowledge_id]
    unknown = ask_brain_scoped(question.replace("one-customer", "90-customer"), scope)
    assert unknown.grounded is False
    assert unknown.citations == []


class TestRRFFusion:
    def test_rrf_prefers_items_ranked_high_in_both(self):
        fused = _rrf([["a", "b", "c"], ["b", "a", "d"]], limit=3)
        assert set(fused[:2]) == {"a", "b"}

    def test_rrf_survives_a_single_result_list(self):
        assert _rrf([["x"]], limit=2) == ["x"]
