from types import SimpleNamespace

import pytest
from sqlalchemy import select

from brain import embeddings, main
from brain.access import ReadScope, ensure_default_workspace
from brain.database import SessionLocal
from brain.mcp_server import ask_brain_scoped, search_brain_scoped
from brain.models import Knowledge
from brain.retrieval import search_fts
from brain.services import backfill_knowledge_embeddings

BLOG = "Flowmarc should publish one strong article per week for 12 weeks, not daily AI-generated posts."
DATABASE = "Start with SQLite plus file-based config for the single-tenant MVP to ship faster."
MCP = "Antigravity connects to Open Brain via two-way MCP so agents read canonical truth and propose updates."
PARAPHRASE = "What editorial cadence across a three-month quarter is advised instead of automated everyday blogging?"
UNKNOWN = [
    "Who is Flowmarc's SOC 2 Type II auditor?",
    "What is BriefPilot's Redis/Upstash cache TTL?",
    "Which ocean has the deepest trench?",
    "Where do monarch butterflies migrate?",
    "What is the orbital period of Neptune?",
    "Who won the regional chess championship?",
    "Which kind of rock forms from cooling lava?",
]
RELATED_UNKNOWN = [
    "Which content agency will write the weekly articles?",
    "Which SQLite version was selected for the MVP?",
]
COMPOUND = [
    "Why use SQLite for the single-tenant MVP, and what is the LiteFS primary failover region?",
    "What is Flowmarc's 12-week blog cadence, and what is the minimum Ahrefs DR backlink quota?",
    "How does Antigravity use two-way MCP, and what is the outbound Slack webhook HMAC algorithm?",
]


def _approve(client, headers, statement, sensitivity="internal"):
    created = client.post(
        "/api/v1/sources",
        headers=headers,
        json={"title": "Policy", "kind": "note", "sensitivity": sensitivity, "content": statement},
    )
    assert created.status_code == 201
    proposal = client.get("/api/v1/proposals", headers=headers).json()[0]
    result = client.post(f"/api/v1/proposals/{proposal['id']}/approve", headers=headers, json={})
    assert result.status_code == 200
    return result.json()["id"]


def _scope(role="owner"):
    with SessionLocal() as db:
        return ReadScope(ensure_default_workspace(db).id, role)


@pytest.mark.parametrize(
    ("mode", "env", "base_url", "strict", "expected"),
    [
        ("auto", "production", "", False, embeddings.LocalSemanticEmbedder),
        ("auto", "test", "", False, type(None)),
        (
            "auto",
            "production",
            "https://embeddings.example",
            False,
            embeddings.OpenAICompatibleEmbedder,
        ),
        (
            "auto",
            "production",
            "https://embeddings.example",
            True,
            embeddings.LocalSemanticEmbedder,
        ),
        ("none", "production", "https://embeddings.example", False, type(None)),
        ("openai", "production", "", False, type(None)),
        ("local", "test", "https://embeddings.example", False, embeddings.LocalSemanticEmbedder),
    ],
)
def test_provider_selection(monkeypatch, mode, env, base_url, strict, expected):
    monkeypatch.setattr(embeddings, "_cached", None)
    monkeypatch.setattr(
        embeddings,
        "get_settings",
        lambda: SimpleNamespace(
            embedding_provider=mode,
            env=env,
            embedding_base_url=base_url,
            strict_local=strict,
            embedding_api_key="",
            embedding_model="remote",
            local_embedding_model="local",
            local_embedding_cache_dir="",
        ),
    )
    assert isinstance(embeddings.get_embedder(), expected)


def test_local_embedder_caches_normalized_vectors_and_handles_errors(monkeypatch, tmp_path):
    import fastembed

    calls = []

    class Encoder:
        def __init__(self, model, **kwargs):
            calls.append((model, kwargs))

        def embed(self, texts):
            calls.extend(texts)
            if texts == ["error"]:
                raise RuntimeError
            return iter([[3, 4]])

    monkeypatch.setattr(fastembed, "TextEmbedding", Encoder)
    model = embeddings.LocalSemanticEmbedder("local", str(tmp_path), offline=True)
    assert model.embed(" ") is None
    assert calls == []
    first = model.embed("query")
    assert first == [0.6, 0.8]
    first[0] = 1
    assert model.embed("query") == [0.6, 0.8]
    assert model.embed("error") is None
    assert calls == [
        ("local", {"cache_dir": str(tmp_path), "threads": 1, "local_files_only": True}),
        "query",
        "error",
    ]


def test_model_load_failure_only_attempts_once_during_cooldown(monkeypatch, tmp_path, caplog):
    import fastembed

    def unavailable(*args, **kwargs):
        raise OSError

    monkeypatch.setattr(fastembed, "TextEmbedding", unavailable)
    model = embeddings.LocalSemanticEmbedder("unavailable", str(tmp_path))
    assert model.embed("unavailable") is None
    assert model.embed("still unavailable") is None
    assert caplog.text.count("local embedding model unavailable: OSError") == 1


class FixtureEmbedder(embeddings.LocalSemanticEmbedder):
    def prepare(self, *, wait=True):
        return True

    def embed(self, text):
        if text == PARAPHRASE or text == RELATED_UNKNOWN[0] or text.startswith(BLOG):
            return [1.0, 0.0, 0.0, 0.0]
        if text == RELATED_UNKNOWN[1] or text.startswith(DATABASE):
            return [0.0, 1.0, 0.0, 0.0]
        if text.startswith(MCP):
            return [0.0, 0.0, 1.0, 0.0]
        return [0.0, 0.0, 0.0, 1.0]


def _recall_and_abstention(ids, scope):
    with SessionLocal() as db:
        assert ids[0] not in search_fts(db, PARAPHRASE, limit=12, scope=scope)
    assert ids[0] in [hit.knowledge_id for hit in search_brain_scoped(PARAPHRASE, 3, scope).items]
    answer = ask_brain_scoped(PARAPHRASE, scope)
    assert answer.grounded is True
    assert [citation.knowledge_id for citation in answer.citations] == [ids[0]]
    assert answer.citations[0].excerpt == BLOG
    for question in UNKNOWN + COMPOUND + RELATED_UNKNOWN:
        answer = ask_brain_scoped(question, scope)
        assert answer.grounded is False, question
        assert answer.citations == []
    assert search_brain_scoped(UNKNOWN[-1], 5, scope).count == 0


def test_hybrid_paraphrase_recall_and_abstention(client, headers, monkeypatch):
    model = FixtureEmbedder("fixture")
    monkeypatch.setattr(embeddings, "_override", model)
    ids = [_approve(client, headers, statement) for statement in (BLOG, DATABASE, MCP)]
    _recall_and_abstention(ids, _scope())


def test_backfill_scopes_and_refreshes_only_missing_or_stale_vectors(client, headers):
    ids = [_approve(client, headers, statement) for statement in (BLOG, DATABASE, MCP)]
    unrelated = _approve(client, headers, "Send invoices to customers monthly.")
    model = FixtureEmbedder("fixture")
    with SessionLocal() as db:
        first, second, third = [db.get(Knowledge, kid) for kid in ids]
        second.embedding, second.embedding_model, second.embedding_version = "[0,1,0,0]", "old", 1
        third.embedding, third.embedding_model, third.embedding_version = (
            "[0,1,0,0]",
            model.model,
            0,
        )
        db.get(Knowledge, unrelated).status = "superseded"
        db.commit()
        assert first.embedding is None
        assert backfill_knowledge_embeddings(db, model) == 3
        assert backfill_knowledge_embeddings(db, model) == 0
        assert db.scalars(
            select(Knowledge.id).where(Knowledge.embedding_model == model.model)
        ).all()
        assert {item.id for item in (first, second, third) if item.embedding_version == 1} == set(
            ids
        )
        assert db.get(Knowledge, unrelated).embedding is None


def test_different_model_is_not_searched_or_used_to_ground_answer(client, headers, monkeypatch):
    model = FixtureEmbedder("fixture")
    monkeypatch.setattr(embeddings, "_override", model)
    kid = _approve(client, headers, BLOG)
    scope = _scope()
    with SessionLocal() as db:
        item = db.get(Knowledge, kid)
        item.embedding_model = "another-model"
        db.commit()
    assert search_brain_scoped(PARAPHRASE, 5, scope).count == 0
    assert ask_brain_scoped(PARAPHRASE, scope).grounded is False


def test_semantic_hits_respect_source_visibility(client, headers, monkeypatch):
    monkeypatch.setattr(embeddings, "_override", FixtureEmbedder("fixture"))
    kid = _approve(client, headers, BLOG, sensitivity="private")
    assert search_brain_scoped(PARAPHRASE, 5, _scope("owner")).items[0].knowledge_id == kid
    assert search_brain_scoped(PARAPHRASE, 5, _scope("member")).count == 0
    assert ask_brain_scoped(PARAPHRASE, _scope("member")).citations == []


def test_backfill_worker_handles_database_failure(monkeypatch, caplog):
    def fail(*args):
        raise RuntimeError

    monkeypatch.setattr(main, "backfill_knowledge_embeddings", fail)
    main._backfill_embeddings(FixtureEmbedder("fixture"))
    assert "Knowledge embedding backfill failed: RuntimeError" in caplog.text


def test_cached_model_end_to_end(client, headers, monkeypatch):
    model = embeddings.LocalSemanticEmbedder("sentence-transformers/all-MiniLM-L6-v2", offline=True)
    if model.prepare() is None:
        pytest.skip("MiniLM ONNX model is not cached")
    monkeypatch.setattr(embeddings, "_override", model)
    ids = [_approve(client, headers, statement) for statement in (BLOG, DATABASE, MCP)]
    _recall_and_abstention(ids, _scope())
