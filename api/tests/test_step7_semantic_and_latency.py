import json
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest
from sqlalchemy import event, text

from brain import embeddings, retrieval, vectors
from brain.access import ReadScope, ensure_default_workspace
from brain.client_matrix import MCP_PROTOCOL_VERSION, PROFILES, _rpc, _tool, oauth_exchange
from brain.database import SessionLocal, engine
from brain.mcp_server import search_brain_scoped
from brain.models import Knowledge

ROLLOUT = "We decided that rollout occurs on Friday evenings after support hours."


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(embeddings, "_override", None)


def approve(client, headers, statement, sensitivity="public"):
    captured = client.post(
        "/api/v1/sources",
        headers=headers,
        json={"title": "Process", "kind": "note", "sensitivity": sensitivity, "content": statement},
    )
    assert captured.status_code == 201
    assert captured.json()["proposal_count"] == 1
    proposal = client.get("/api/v1/proposals", headers=headers).json()[0]
    response = client.post(f"/api/v1/proposals/{proposal['id']}/approve", headers=headers, json={})
    assert response.status_code == 200
    return response.json()["id"]


def test_openai_provider_reuses_client_caches_success_and_retries_errors(monkeypatch):
    requests = []
    clients = []

    def respond(request):
        assert request.url.path == "/v1/embeddings"
        data = json.loads(request.content)
        requests.append((data["model"], data["input"]))
        if data["input"] == "retry" and requests.count(("model-a", "retry")) == 1:
            return httpx.Response(503)
        return httpx.Response(200, json={"data": [{"embedding": [1, 0]}]})

    original = httpx.Client

    def client_factory(**kwargs):
        client = original(transport=httpx.MockTransport(respond), **kwargs)
        clients.append(client)
        return client

    monkeypatch.setattr(embeddings.httpx, "Client", client_factory)
    provider = embeddings.OpenAICompatibleEmbedder("https://embeddings.example", "", "model-a")
    monkeypatch.setattr(provider, "_cache_size", 2)
    try:
        assert provider.embed(" ") is None
        vector = provider.embed("first")
        vector[0] = 50
        assert provider.embed("first") == [1, 0]
        assert provider.embed("second") == [1, 0]
        assert provider.embed("first") == [1, 0]
        assert provider.embed("retry") is None
        assert provider.embed("retry") == [1, 0]
        assert provider.embed("second") == [1, 0]
        provider.model = "model-b"
        assert provider.embed("second") == [1, 0]
        assert len(clients) == 1
        assert requests == [
            ("model-a", "first"),
            ("model-a", "second"),
            ("model-a", "retry"),
            ("model-a", "retry"),
            ("model-a", "second"),
            ("model-b", "second"),
        ]
    finally:
        clients[0].close()


def test_vector_fallback_projects_current_scoped_embeddings(client, headers, monkeypatch):
    monkeypatch.setattr(vectors, "pgvector_ready", lambda db: False)
    visible = approve(client, headers, ROLLOUT)
    private = approve(
        client, headers, "We decided that payroll is processed on Tuesday afternoons.", "private"
    )
    corrupted = approve(
        client, headers, "We decided that the cafeteria opens at seven in the morning."
    )
    stale = approve(client, headers, "We decided that the shuttle buses stop running at nine.")
    unembedded = approve(
        client, headers, "We decided to hold the departmental meeting on Monday afternoons."
    )
    with SessionLocal() as db:
        for kid, embedding, version in (
            (visible, "[1,0]", 1),
            (private, "[1,0]", 1),
            (corrupted, '["x"]', 1),
            (stale, "[1,0]", 2),
            (unembedded, None, 1),
        ):
            item = db.get(Knowledge, kid)
            item.embedding, item.version = embedding, version
        db.commit()
        scope = ReadScope(ensure_default_workspace(db).id, "member")
        statements = []

        def capture(conn, cursor, statement, *args):
            statements.append(statement)

        retrieval._parsed_embedding.cache_clear()
        event.listen(engine, "before_cursor_execute", capture)
        try:
            assert retrieval.vector_search(db, [1, 0], scope) == [visible]
            assert retrieval.vector_search(db, [1, 0], scope) == [visible]
            assert retrieval._parsed_embedding.cache_info().hits == 2
            assert len(statements) == 2
            assert statements[0].splitlines()[0].strip() == (
                "SELECT knowledge.id, knowledge.embedding, knowledge.version"
            )
            assert retrieval.vector_search(db, [], scope) == []
            assert retrieval.vector_search(db, [1, 0], ReadScope("other", "owner")) == []
        finally:
            event.remove(engine, "before_cursor_execute", capture)
        # Force reindexing can replace a vector without incrementing the knowledge version.
        db.get(Knowledge, visible).embedding = "[0,1]"
        db.commit()
        assert retrieval.vector_search(db, [1, 0], scope) == []
        assert retrieval.vector_search(db, [0, 1], scope) == [visible]


@pytest.mark.skipif(engine.dialect.name != "sqlite", reason="SQLite FTS5 capability probe")
def test_fts_probe_cached_and_invalidated(client):
    probes = []

    def capture(conn, cursor, statement, *args):
        if statement == "SELECT * FROM knowledge_fts LIMIT 0":
            probes.append(statement)

    event.listen(engine, "before_cursor_execute", capture)
    try:
        retrieval.forget_fts_cache()
        with SessionLocal() as db, SessionLocal() as other:
            assert retrieval._fts_available(db)
            assert retrieval._fts_available(other)
            assert len(probes) == 1
            retrieval.forget_fts_cache(db)
            assert retrieval._fts_available(other)
            assert len(probes) == 2
            retrieval.rebuild_fts(db)
            assert retrieval._fts_available(other)
            assert len(probes) == 3
            db.execute(text("DROP TABLE knowledge_fts"))
            db.commit()
            retrieval.forget_fts_cache(db)
            assert not retrieval._fts_available(db)
            assert not retrieval._fts_available(other)
            assert len(probes) == 4
            assert retrieval.ensure_fts(db)
            assert retrieval._fts_available(other)
            assert len(probes) == 5
    finally:
        event.remove(engine, "before_cursor_execute", capture)
        retrieval.forget_fts_cache()


def test_concurrent_searches(client, headers):
    visible = approve(client, headers, ROLLOUT)
    with SessionLocal() as db:
        scope = ReadScope(ensure_default_workspace(db).id, "owner")
        if engine.dialect.name == "sqlite":
            assert db.scalar(text("PRAGMA journal_mode")) == "wal"
            assert db.scalar(text("PRAGMA busy_timeout")) == 5000
            assert db.scalar(text("PRAGMA synchronous")) == 1
            assert db.scalar(text("PRAGMA temp_store")) == 2

    def search(query):
        return [hit.knowledge_id for hit in search_brain_scoped(query, 5, scope).items]

    queries = ["When do we deploy?", "Where is the hibiscus?"] * 16
    with ThreadPoolExecutor(max_workers=8) as workers:
        assert list(workers.map(search, queries)) == [[visible], []] * 16


@pytest.mark.parametrize("auth", ["bearer", "oauth"])
def test_antigravity_streamable_http_profile_can_search(client, headers, auth):
    visible = approve(client, headers, ROLLOUT)
    profile = next(profile for profile in PROFILES if profile.key == "antigravity")
    token = headers["X-Brain-Token"]
    base = str(client.base_url).rstrip("/")
    if auth == "oauth":
        token = oauth_exchange(client, base, profile, token, [])
    url = f"{base}/mcp"
    _rpc(
        client,
        url,
        token,
        "initialize",
        {
            "protocolVersion": MCP_PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": {"name": profile.name, "version": "1"},
        },
        1,
    )
    _rpc(client, url, token, "notifications/initialized", {}, None)
    search = _tool(client, url, token, "search_brain", {"query": "When do we deploy?"}, 2)
    assert [hit["knowledge_id"] for hit in search["items"]] == [visible]
    search = _tool(client, url, token, "search_brain", {"query": "Where is the hibiscus?"}, 3)
    assert search["count"] == 0
