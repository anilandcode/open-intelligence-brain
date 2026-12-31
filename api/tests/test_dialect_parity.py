"""Dialect parity — SQLite and PostgreSQL must behave the same.

Two failure classes this file exists to prevent:

1. **Silent degradation.** FTS5 is SQLite-only, so on PostgreSQL the ranked
   index never existed and every search fell back to ILIKE. Reads still
   returned 200, which is why nothing caught it. The Postgres path now uses a
   tsvector GIN index and these tests assert it is real.

2. **Dialect-specific SQL that only one engine rejects.** A failed statement on
   PostgreSQL aborts the whole transaction (`InFailedSqlTransaction`), so one
   swallowed exception in a capability probe took `POST /api/v1/chat` down with
   a 500 while plain GET routes kept working. And `GROUP BY` that SQLite accepts
   as an extension is a hard error in PostgreSQL.

The Postgres tests skip when `BRAIN_TEST_POSTGRES_URL` is unset, so a machine
without a server still gets a clean run — but they are NOT skipped in CI, which
provisions a real PostgreSQL service. A skip is a gap, not a pass.
"""

from __future__ import annotations

import os
import uuid

import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import sessionmaker

from brain import embeddings, mcp_server, migrate
from brain.access import ReadScope, WorkspaceAccess, ensure_default_workspace, grant_workspace
from brain.checkup import build_cleanup_report
from brain.database import Base
from brain.entities import create_entity, merge_entities, update_entity
from brain.extraction import EXTRACTED_RATIONALE
from brain.jobs import (
    ArtifactCreate,
    CheckpointCreate,
    JobCreate,
    ResumeOptions,
    checkpoint_job,
    create_job,
    resume_job,
)
from brain.models import (
    EpisodicEvent,
    Knowledge,
    KnowledgeRevision,
    Proposal,
    Source,
    SourceSpan,
    SourceVersion,
    Workspace,
    new_id,
)
from brain.retrieval import (
    INDEX_STATE_TABLE,
    PG_TSV_INDEX,
    SEARCH_INDEX_VERSION,
    _build_or_tsquery,
    dialect_name,
    ensure_fts,
    is_postgres,
    rebuild_fts,
    search_fts,
    search_fts_scored,
    sync_fts_insert,
    vector_search,
)
from brain.schemas import SourceCreate
from brain.services import (
    approve_proposal,
    content_hash,
    create_source_with_proposals,
    reindex_knowledge_embeddings,
    search_knowledge,
)
from brain.usage import UsageEvent
from brain.vectors import ensure_pgvector

PG_URL = os.environ.get("BRAIN_TEST_POSTGRES_URL", "")
# CI sets this so a missing/broken Postgres service fails loudly instead of
# reporting "14 skipped, green". Local developers without a server still get
# skips, which is the right trade for a laptop but not for CI.
REQUIRE_PG = os.environ.get("BRAIN_REQUIRE_POSTGRES_TESTS", "") not in ("", "0", "false", "False")
needs_postgres = pytest.mark.skipif(
    not PG_URL and not REQUIRE_PG,
    reason="BRAIN_TEST_POSTGRES_URL not set; Postgres parity unverified",
)


def _admin_url() -> str:
    """The supplied URL, used only to reach the server for CREATE DATABASE."""
    return PG_URL


def _pg_url() -> str:
    """A unique per-test database URL.

    The database component is REPLACED, not appended: `BRAIN_TEST_POSTGRES_URL`
    normally points at an existing maintenance database (`postgres`), and
    concatenating would yield the invalid `.../postgres/brain_test_x`.
    """
    from sqlalchemy.engine import make_url

    return (
        make_url(PG_URL)
        .set(database=f"brain_test_{uuid.uuid4().hex[:12]}")
        .render_as_string(hide_password=False)
    )


def _seed_canonical(db, ws_id: str, rows: list[tuple[str, str, str]]) -> list[str]:
    """Insert real sources -> proposals -> knowledge so FKs hold on BOTH
    dialects. Postgres enforces foreign keys; SQLite does not unless
    PRAGMA foreign_keys=ON, so a test that cheats here passes on SQLite and
    fails on Postgres.
    """
    src = Source(
        id=new_id("src"),
        workspace_id=ws_id,
        title="Pricing doc",
        kind="document",
        sensitivity="public",
        content=" ".join(r[0] for r in rows),
    )
    db.add(src)
    db.flush()
    ids = []
    for statement, rationale, ktype in rows:
        prop = Proposal(
            id=new_id("prop"),
            workspace_id=ws_id,
            source_id=src.id,
            type=ktype,
            statement=statement,
            rationale=rationale,
            source_excerpt=statement,
            status="approved",
        )
        db.add(prop)
        # Knowledge has no relationship() to Proposal, so the unit of work
        # cannot infer insert order. Flush explicitly or Postgres sees an
        # orphan proposal_id.
        db.flush()
        kid = new_id("know")
        db.add(
            Knowledge(
                id=kid,
                workspace_id=ws_id,
                proposal_id=prop.id,
                source_id=src.id,
                type=ktype,
                statement=statement,
                rationale=rationale,
                source_excerpt=statement,
                status="canonical",
                version=1,
            )
        )
        ids.append(kid)
    db.commit()
    return ids


ROWS = [
    (
        "We charge enterprise customers an annual fee",
        "Monthly billing caused churn and unpredictable revenue",
        "decision",
    ),
    (
        "Enterprise pricing is reviewed each quarter",
        "The pricing committee meets to adjust annual fee tiers",
        "decision",
    ),
    ("The office kitchen restocks coffee on Mondays", "Facilities keeps a standing order", "fact"),
]


@pytest.fixture
def sqlite_db(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path}/t.db", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    ws = ensure_default_workspace(session)
    grant_workspace(session, ws, "t", role="owner")
    session.commit()
    session._ws_id = ws.id  # type: ignore[attr-defined]
    yield session
    session.close()
    engine.dispose()


@pytest.fixture
def pg_db():
    """A private Postgres database, dropped afterwards.

    Raises instead of skipping when Postgres is REQUIRED but unreachable. A skip
    in CI reads as green, which is exactly how 14 parity tests went unproven;
    the service being absent or misconfigured must fail the build.
    """
    if not PG_URL:
        if REQUIRE_PG:
            raise RuntimeError(
                "BRAIN_REQUIRE_POSTGRES_TESTS is set but BRAIN_TEST_POSTGRES_URL "
                "is empty — Postgres parity tests are required in this environment."
            )
        pytest.skip("BRAIN_TEST_POSTGRES_URL not set")

    from sqlalchemy.engine import make_url

    name = f"brain_test_{uuid.uuid4().hex[:12]}"
    url = make_url(PG_URL).set(database=name).render_as_string(hide_password=False)
    # CREATE DATABASE cannot run inside a transaction, so autocommit on admin.
    admin = create_engine(PG_URL, isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as conn:
            conn.execute(text(f'CREATE DATABASE "{name}"'))
    except Exception as exc:  # noqa: BLE001 - re-raised, never swallowed
        if REQUIRE_PG:
            raise RuntimeError(
                f"Postgres parity tests are required but the server at "
                f"BRAIN_TEST_POSTGRES_URL refused CREATE DATABASE: {exc}"
            ) from exc
        admin.dispose()
        pytest.skip(f"Postgres unreachable and not required here: {exc}")

    engine = create_engine(url, pool_pre_ping=True)
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    ws = ensure_default_workspace(session)
    grant_workspace(session, ws, "t", role="owner")
    session.commit()
    session._ws_id = ws.id  # type: ignore[attr-defined]
    yield session
    session.close()
    engine.dispose()
    with admin.connect() as conn:
        conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
    admin.dispose()


@pytest.mark.parametrize("backend", ["sqlite_db", pytest.param("pg_db", marks=needs_postgres)])
def test_offline_paraphrase_search_respects_scope_and_lexical_rank(backend, request, monkeypatch):
    db = request.getfixturevalue(backend)
    monkeypatch.setattr(embeddings, "get_embedder", lambda: None)
    workspace_id = ensure_default_workspace(db).id
    alternate = Workspace(id=new_id("ws"), slug="other", name="Other")
    db.add(alternate)
    db.commit()
    (paraphrase,) = _seed_canonical(db, workspace_id, [("Rollout occurs Friday.", "", "fact")])
    (private,) = _seed_canonical(db, workspace_id, [("Remuneration increases.", "", "fact")])
    _seed_canonical(db, alternate.id, [("Remuneration doubles.", "", "fact")])
    db.get(Source, db.get(Knowledge, private).source_id).sensitivity = "private"
    db.commit()
    assert ensure_fts(db)
    rebuild_fts(db)

    scope = ReadScope(workspace_id, "member")
    assert search_fts(db, "deploy", scope=scope) == []
    result = mcp_server.search_brain_scoped("When do we deploy?", 5, scope, db=db)
    assert [hit.knowledge_id for hit in result.items] == [paraphrase]
    for query in ("What is the salary?", "How much is the luminosity?", "What is it?"):
        assert mcp_server.search_brain_scoped(query, 5, scope, db=db).count == 0
    owner = ReadScope(workspace_id, "owner")
    result = mcp_server.search_brain_scoped("salary", 5, owner, db=db)
    assert [hit.knowledge_id for hit in result.items] == [private]

    (exact,) = _seed_canonical(db, workspace_id, [("Deploy happens Saturday.", "", "fact")])
    rebuild_fts(db)
    result = mcp_server.search_brain_scoped("deploy", 5, scope, db=db)
    assert [hit.knowledge_id for hit in result.items] == [exact, paraphrase]
    assert result.items[0].relevance_score > result.items[1].relevance_score


@pytest.mark.parametrize("backend", ["sqlite_db", pytest.param("pg_db", marks=needs_postgres)])
def test_cleanup_report_uses_current_revision_and_source_boundaries(backend, request):
    db = request.getfixturevalue(backend)
    workspace_id = ensure_default_workspace(db).id
    cut = "The team published the café schedule at northwind."
    sentence = cut + "example/shipping before the spring fair."
    formatting = "The **team publishes** the cafe schedule each Monday."
    content = "Background notes. " + sentence + "\n" + formatting
    cut_id, bad_id, formatted_id, repaired_id = _seed_canonical(
        db,
        workspace_id,
        [
            (cut, "", "fact"),
            ("Monday | Shipping | Alice", "", "fact"),
            (formatting, "", "fact"),
            (sentence, "", "fact"),
        ],
    )
    (clean_id,) = _seed_canonical(db, workspace_id, [("The harbour opens at noon.", "", "fact")])
    item = db.get(Knowledge, cut_id)
    item.version = 2
    repaired = db.get(Knowledge, repaired_id)
    repaired.version = 2
    repaired.source_excerpt = cut
    repaired.last_reviewed_at = repaired.approved_at
    source_id = item.source_id
    version = SourceVersion(
        id=new_id("srcv"),
        source_id=source_id,
        version=1,
        content_hash=content_hash(content),
        content=content,
    )
    db.add(version)
    db.flush()

    def cite(knowledge_id, revision, excerpt, start):
        span = SourceSpan(
            id=new_id("span"),
            source_version_id=version.id,
            start_offset=start,
            end_offset=start + len(excerpt),
            text=excerpt,
            span_hash=content_hash(excerpt),
        )
        db.add(span)
        db.flush()
        db.add(
            KnowledgeRevision(
                id=new_id("rev"),
                knowledge_id=knowledge_id,
                revision=revision,
                statement=excerpt,
                source_id=source_id,
                source_version_id=version.id,
                source_span_id=span.id,
                source_excerpt=excerpt,
            )
        )

    cite(cut_id, 1, "Background notes.", 0)
    cite(cut_id, 2, cut, content.index(cut))
    cite(formatted_id, 1, formatting, content.index(formatting))
    cite(repaired_id, 2, cut, content.index(cut))
    cite(clean_id, 1, cut, content.index(cut))
    db.commit()

    report = build_cleanup_report(db, ReadScope(workspace_id, "owner"))
    assert (report.scanned, report.flagged) == (5, 3)
    assert report.by_reason == {"url_cutoff": 1, "cut_off": 1, "formatting": 2}
    first = report.items[0]
    assert first.item.id == cut_id
    assert first.recommended_action == "supersede"
    assert first.suggestion == sentence
    rest = {row.item.id: (row.recommended_action, row.suggestion) for row in report.items[1:]}
    assert rest == {
        bad_id: ("retire", None),
        formatted_id: ("supersede", "The team publishes the cafe schedule each Monday."),
    }


@pytest.mark.parametrize("backend", ["sqlite_db", pytest.param("pg_db", marks=needs_postgres)])
def test_job_resume_context_pack_parity(backend, request, monkeypatch):
    db = request.getfixturevalue(backend)
    monkeypatch.setattr(
        mcp_server, "SessionLocal", sessionmaker(bind=db.get_bind(), expire_on_commit=False)
    )
    workspace = ensure_default_workspace(db)
    owner = WorkspaceAccess(workspace, "t", "owner")
    limited = WorkspaceAccess(
        workspace,
        "limited",
        "admin",
        scopes=frozenset({"brain:read", "memory:read"}),
        max_sensitivity="internal",
    )
    assert ensure_fts(db)
    expected = {}
    for title, sensitivity, statement in (
        ("Deployment rings", "internal", "I use the violet deployment ring for Quartz rollouts."),
        (
            "Operator handbook",
            "public",
            "I document emergency rollback steps in the Quartz handbook.",
        ),
        (
            "Private plan",
            "private",
            "I require controller approval for the Quartz wolfram contract.",
        ),
    ):
        source = create_source_with_proposals(
            db,
            SourceCreate(title=title, sensitivity=sensitivity, content=statement),
            workspace.id,
            actor=owner,
            allow_auto_approval=False,
            index_externally=False,
        )
        proposal = db.scalars(select(Proposal).where(Proposal.source_id == source.id)).one()
        item = approve_proposal(db, proposal, None, None, owner)
        if sensitivity != "private":
            expected[item.id] = (title, statement)
    job = create_job(db, owner, JobCreate(title="Deployment checklist", goal="Quartz"))
    checkpoint_job(
        db,
        owner,
        job.id,
        CheckpointCreate(
            expected_version=1,
            summary="Deployment ready",
            artifacts=[ArtifactCreate(kind="note", title="Readiness notes")],
        ),
    )
    empty_job = create_job(db, owner, JobCreate(title="Contract review", goal="wolfram"))
    pack = resume_job(db, limited, job.id, ResumeOptions())
    assert pack.latest_checkpoint.summary == "Deployment ready"
    assert [artifact.title for artifact in pack.artifacts] == ["Readiness notes"]
    assert {
        hit["knowledge_id"]: (hit["source_title"], hit["source_excerpt"])
        for hit in pack.canonical_knowledge
    } == expected
    for hit in pack.canonical_knowledge:
        version = db.get(SourceVersion, hit["source_version_id"])
        assert hit["revision_id"] and hit["source_span_id"]
        assert version.source_id == hit["source_id"]
        assert version.content[hit["span_start"] : hit["span_end"]] == hit["source_excerpt"]
    profile = pack.owner_profile
    assert profile and {entry.knowledge_id for entry in profile.static + profile.dynamic} == set(
        expected
    )
    abstained = resume_job(db, limited, empty_job.id, ResumeOptions())
    assert not abstained.canonical_knowledge
    assert "Nothing approved matches this task. Do not invent positions." in abstained.brief
    usage = db.scalars(select(UsageEvent)).all()
    assert sorted(event.knowledge_id for event in usage) == sorted(expected)
    assert {(event.context, event.query) for event in usage} == {("context_pack", "Quartz")}
    assert set(
        db.scalars(select(EpisodicEvent.job_id).where(EpisodicEvent.event_type == "handoff"))
    ) == {job.id, empty_job.id}


class TestDialectDetection:
    def test_sqlite_reports_sqlite(self, sqlite_db):
        assert dialect_name(sqlite_db) == "sqlite"
        assert is_postgres(sqlite_db) is False

    @needs_postgres
    def test_postgres_reports_postgres(self, pg_db):
        assert dialect_name(pg_db).startswith("postgres")
        assert is_postgres(pg_db) is True


class TestOrTsqueryConstruction:
    """The OR-parity builder: `plainto_tsquery` ANDs, which would make a
    hosted Brain abstain where a local one answers."""

    def test_terms_are_ored_not_anded(self):
        assert _build_or_tsquery("annual fee churn") == "'annual' | 'fee' | 'churn'"

    def test_punctuation_stripped_before_tsquery_grammar(self):
        # Quotes, operators and wildcards must not survive into the tsquery.
        assert _build_or_tsquery("'; DROP TABLE x; --") == "'drop' | 'table' | 'x'"
        assert "|" not in _build_or_tsquery("a|b").replace("'a' | 'b'", "")

    def test_empty_and_symbol_only_queries_return_blank(self):
        assert _build_or_tsquery("") == ""
        assert _build_or_tsquery("   ") == ""
        assert _build_or_tsquery("!@#$%^&*()") == ""

    def test_case_folded(self):
        assert _build_or_tsquery("ANNUAL Fee") == "'annual' | 'fee'"


class TestSqliteFtsPath:
    """SQLite keeps using FTS5/BM25 — the Postgres work must not regress it."""

    def test_ensure_fts_creates_table(self, sqlite_db):
        assert ensure_fts(sqlite_db) is True

    def test_ranked_search_finds_needle(self, sqlite_db):
        ids = _seed_canonical(sqlite_db, sqlite_db._ws_id, ROWS)
        assert ensure_fts(sqlite_db)
        rebuild_fts(sqlite_db)
        hits = search_fts(sqlite_db, "annual fee churn")
        assert hits, "FTS5 returned nothing for a matching query"
        assert hits[0] == ids[0], "BM25 did not rank the best match first"

    def test_sync_insert_indexes_new_approval(self, sqlite_db):
        assert ensure_fts(sqlite_db)
        ids = _seed_canonical(sqlite_db, sqlite_db._ws_id, ROWS[:1])
        item = sqlite_db.get(Knowledge, ids[0])
        sync_fts_insert(sqlite_db, item)
        sqlite_db.commit()
        assert search_fts(sqlite_db, "annual fee")

    def test_no_match_returns_empty(self, sqlite_db):
        _seed_canonical(sqlite_db, sqlite_db._ws_id, ROWS)
        ensure_fts(sqlite_db)
        rebuild_fts(sqlite_db)
        assert search_fts(sqlite_db, "zzzznomatchzzz") == []


@pytest.mark.parametrize("db_fixture", ["sqlite_db", pytest.param("pg_db", marks=needs_postgres)])
def test_legacy_extraction_rationale_is_excluded_from_retrieval(request, db_fixture, monkeypatch):
    db = request.getfixturevalue(db_fixture)
    if is_postgres(db):
        ensure_pgvector(db)
    [legacy_id, custom_id] = _seed_canonical(
        db,
        db._ws_id,
        [
            ("Quartz rollout uses the amber deployment ring", EXTRACTED_RATIONALE, "fact"),
            ("The vendor will ship by rail", "Immutable packaging is required", "fact"),
        ],
    )
    legacy = db.get(Knowledge, legacy_id)
    statement = legacy.statement
    assert ensure_fts(db)
    assert rebuild_fts(db) == 2
    legacy.embedding = "[0.0, 1.0]"
    legacy.embedding_model = "test-legacy"
    db.execute(text(f"UPDATE {INDEX_STATE_TABLE} SET version = 2"))
    if is_postgres(db):
        db.execute(text(f"DROP INDEX {PG_TSV_INDEX}"))
        db.execute(
            text(
                f"CREATE INDEX {PG_TSV_INDEX} ON knowledge "
                "USING gin (to_tsvector('english', rationale))"
            )
        )
    db.commit()

    scope = ReadScope(db._ws_id, "owner")
    assert vector_search(db, [0.0, 1.0], scope) == [legacy_id]
    assert ensure_fts(db)
    assert rebuild_fts(db) == 2
    if is_postgres(db):
        ddl = db.scalar(
            text("SELECT indexdef FROM pg_indexes WHERE indexname = :n"), {"n": PG_TSV_INDEX}
        )
        assert "search_text" in ddl
    else:
        assert search_fts(db, "immutable") == [custom_id]
        db.execute(text("DELETE FROM knowledge_fts WHERE knowledge_id = :id"), {"id": legacy_id})
        sync_fts_insert(db, legacy)

    assert search_fts(db, "immutable") == [custom_id]
    assert search_fts(db, "wording") == []
    assert search_fts(db, "quartz") == [legacy_id]
    assert search_knowledge(db, scope, "wording", lexical_only=True) == []
    assert db.get(Knowledge, legacy_id).rationale == EXTRACTED_RATIONALE
    assert vector_search(db, [0.0, 1.0], scope) == []

    class TestEmbedder:
        model = "test"

        def embed(self, text):
            return [0.0, 1.0] if "wording" in text else [1.0, 0.0]

    monkeypatch.setattr("brain.services.get_embedder", TestEmbedder)
    assert reindex_knowledge_embeddings(db, db._ws_id)["embedded"] == 2
    assert vector_search(db, [0.0, 1.0], scope) == []
    assert legacy_id in vector_search(db, TestEmbedder().embed(statement), scope)


@pytest.mark.parametrize("db_fixture", ["sqlite_db", pytest.param("pg_db", marks=needs_postgres)])
def test_metadata_index_upgrade_and_scope(request, db_fixture, monkeypatch):
    db = request.getfixturevalue(db_fixture)
    scope = ReadScope(db._ws_id, "owner", max_sensitivity="public")
    db.add(Workspace(id="ws_elsewhere", slug="elsewhere", name="Elsewhere"))
    db.flush()
    [kid] = _seed_canonical(db, db._ws_id, [("The queue drains in batches.", "", "fact")])
    [private_id] = _seed_canonical(db, db._ws_id, [("The rule is unchanged.", "", "fact")])
    [foreign_id] = _seed_canonical(db, "ws_elsewhere", [("The rule is unchanged.", "", "fact")])
    for item_id, title, sensitivity in [
        (kid, "Borealis handbook", "public"),
        (private_id, "Private Quasar", "private"),
        (foreign_id, "Private Quasar Borealis", "public"),
    ]:
        item = db.get(Knowledge, item_id)
        item.tags = '["observability"]' if item_id == kid else '["Quasar"]'
        source = db.get(Source, item.source_id)
        source.title = title
        source.sensitivity = sensitivity
    db.commit()

    assert ensure_fts(db)
    if is_postgres(db):
        db.execute(text(f"DROP INDEX {PG_TSV_INDEX}"))
        db.execute(
            text(
                f"CREATE INDEX {PG_TSV_INDEX} ON knowledge USING gin (to_tsvector('english', statement))"
            )
        )
    else:
        db.execute(text("DROP TABLE knowledge_fts"))
        db.execute(
            text("CREATE VIRTUAL TABLE knowledge_fts USING fts5(knowledge_id UNINDEXED, statement)")
        )
    db.execute(text("ALTER TABLE knowledge DROP COLUMN search_text"))
    db.execute(text(f"INSERT INTO {INDEX_STATE_TABLE} (version) VALUES (3)"))
    db.commit()
    monkeypatch.setattr(migrate, "engine", db.get_bind())
    assert migrate.add_knowledge_search_text() == ["knowledge.search_text"]
    assert migrate.add_knowledge_search_text() == []
    assert ensure_fts(db)
    assert rebuild_fts(db) == 3
    assert db.scalar(text(f"SELECT version FROM {INDEX_STATE_TABLE}")) == SEARCH_INDEX_VERSION
    assert "Borealis handbook" in db.get(Knowledge, kid).search_text
    if not is_postgres(db):
        assert (
            db.scalar(
                text("SELECT source_title FROM knowledge_fts WHERE knowledge_id = :kid"),
                {"kid": kid},
            )
            == "Borealis handbook"
        )

    entity, linked = create_entity(
        db,
        db._ws_id,
        "Pulsar",
        "project",
        ["Borealis", "Northstar"],
        link_existing=True,
        actor=None,
    )
    assert linked == 1
    for term in ("Borealis", "observability", "Pulsar", "Northstar"):
        hits = search_fts_scored(db, term, limit=1, scope=scope)
        assert [hit_id for hit_id, _ in hits] == [kid]
        assert 0 < hits[0][1] <= 1
        fallback = search_knowledge(db, scope, term, include_superseded=True)
        assert [item.id for item in fallback] == [kid]
    assert search_fts_scored(db, "Quasar", scope=scope) == []
    assert search_knowledge(db, scope, "Quasar", include_superseded=True) == []

    entity = update_entity(db, entity, name="Aurora", kind=None, aliases=[], actor=None)
    assert search_fts(db, "Northstar", scope=scope) == []
    assert search_fts(db, "Aurora", scope=scope) == [kid]
    keep, _ = create_entity(db, db._ws_id, "Zenith", "project", [], link_existing=False, actor=None)
    merge_entities(db, entity, keep, actor=None)
    assert search_fts(db, "Zenith", scope=scope) == [kid]
    assert search_fts(db, "Aurora", scope=scope) == [kid]


@pytest.mark.parametrize("db_fixture", ["sqlite_db", pytest.param("pg_db", marks=needs_postgres)])
def test_mcp_search_scores_and_rejects_weak_matches(request, db_fixture, monkeypatch):
    db = request.getfixturevalue(db_fixture)
    scope = ReadScope(db._ws_id, "owner")
    [kid] = _seed_canonical(db, db._ws_id, [("The queue drains in batches.", "", "fact")])
    assert ensure_fts(db)
    assert rebuild_fts(db) == 1
    if is_postgres(db):
        assert ensure_pgvector(db)
    db.get(Knowledge, kid).embedding = "[0.1, 0.9949874371]"
    db.get(Knowledge, kid).embedding_model = "test"
    db.commit()

    class TestEmbedder:
        model = "test"

        def embed(self, query):
            return [1.0, 0.0]

    monkeypatch.setattr("brain.embeddings.get_embedder", TestEmbedder)

    def search(query):
        return mcp_server.search_brain_scoped(query, 10, scope, db=db, activity_context=None)

    [hit] = search("queue").items
    assert hit.knowledge_id == kid
    assert 0 < hit.relevance_score <= 1
    assert search("What is a xylophone?").items == []
    assert search("What is the?").items == []
    assert search("").items[0].relevance_score is None


class TestPostgresFtsPath:
    """The whole point of v1.1's retrieval work: ranked search on Postgres."""

    @needs_postgres
    def test_index_is_created_and_named_as_expected(self, pg_db):
        assert ensure_fts(pg_db) is True
        found = pg_db.scalar(
            text("SELECT indexname FROM pg_indexes WHERE indexname = :n"), {"n": PG_TSV_INDEX}
        )
        assert found == PG_TSV_INDEX

    @needs_postgres
    def test_index_is_a_gin_on_the_search_expression(self, pg_db):
        ensure_fts(pg_db)
        ddl = pg_db.scalar(
            text("SELECT indexdef FROM pg_indexes WHERE indexname = :n"), {"n": PG_TSV_INDEX}
        )
        assert "gin" in ddl.lower()
        assert "to_tsvector" in ddl.lower()
        assert "search_text" in ddl.lower()

    @needs_postgres
    def test_ranked_search_finds_needle(self, pg_db):
        ids = _seed_canonical(pg_db, pg_db._ws_id, ROWS)
        assert ensure_fts(pg_db)
        rebuild_fts(pg_db)
        hits = search_fts(pg_db, "annual fee churn")
        assert hits, "Postgres ranked search returned nothing for a matching query"
        assert hits[0] == ids[0]

    @needs_postgres
    def test_or_parity_with_sqlite(self, pg_db, sqlite_db):
        """Same data, same query, same hit count on both dialects.

        This is the regression the AND-vs-OR bug caused: Postgres found 1 row
        where SQLite found 2, so a hosted Brain abstained on questions a local
        one answered.
        """
        _seed_canonical(pg_db, pg_db._ws_id, ROWS)
        ensure_fts(pg_db)
        rebuild_fts(pg_db)
        _seed_canonical(sqlite_db, sqlite_db._ws_id, ROWS)
        ensure_fts(sqlite_db)
        rebuild_fts(sqlite_db)

        q = "annual fee churn"
        pg_hits = search_fts(pg_db, q)
        lite_hits = search_fts(sqlite_db, q)
        assert len(pg_hits) == len(lite_hits), (
            f"dialect divergence: postgres={len(pg_hits)} sqlite={len(lite_hits)}"
        )
        assert len(pg_hits) >= 2, "expected the OR semantics to match both pricing rows"

    @needs_postgres
    def test_service_layer_returns_ranked_items(self, pg_db):
        ids = _seed_canonical(pg_db, pg_db._ws_id, ROWS)
        ensure_fts(pg_db)
        rebuild_fts(pg_db)
        scope = ReadScope(pg_db._ws_id, "owner")
        items = search_knowledge(pg_db, scope, "annual fee churn")
        assert items and items[0].id == ids[0]

    @needs_postgres
    def test_sync_insert_updates_the_gin_index(self, pg_db):
        """The engine maintains GIN when sync writes the derived search text."""
        ids = _seed_canonical(pg_db, pg_db._ws_id, ROWS[:1])
        assert ensure_fts(pg_db)
        item = pg_db.get(Knowledge, ids[0])
        sync_fts_insert(pg_db, item)  # must not raise
        assert "annual fee" in item.search_text
        assert search_fts(pg_db, "annual fee")
        rebuild_fts(pg_db)  # must not raise
        assert search_fts(pg_db, "annual fee")

    @needs_postgres
    def test_no_match_returns_empty(self, pg_db):
        _seed_canonical(pg_db, pg_db._ws_id, ROWS)
        ensure_fts(pg_db)
        assert search_fts(pg_db, "zzzznomatchzzz") == []


class TestTransactionNotPoisoned:
    """The v1.1 chat 500. On PostgreSQL a failed statement aborts the whole
    transaction; swallowing the exception without rolling back leaves every
    later query failing with InFailedSqlTransaction."""

    def test_failed_capability_probe_leaves_session_usable_sqlite(self, sqlite_db):
        with pytest.raises(SQLAlchemyError):
            sqlite_db.execute(text("SELECT * FROM definitely_absent LIMIT 0"))
        sqlite_db.rollback()
        assert sqlite_db.scalar(text("SELECT 1")) == 1

    @needs_postgres
    def test_failed_statement_leaves_session_usable(self, pg_db):
        with pytest.raises(SQLAlchemyError):
            pg_db.execute(text("SELECT * FROM definitely_absent LIMIT 0"))
        pg_db.rollback()
        # Without the rollback discipline this raises InFailedSqlTransaction.
        assert pg_db.scalar(text("SELECT 1")) == 1

    @needs_postgres
    def test_search_after_a_failing_probe_still_works(self, pg_db):
        ids = _seed_canonical(pg_db, pg_db._ws_id, ROWS)
        ensure_fts(pg_db)
        rebuild_fts(pg_db)
        # Poison attempt: a statement that will fail, exercised through the same
        # session that then has to answer a search.
        with pytest.raises(SQLAlchemyError):
            pg_db.execute(text("SELECT bogus_function_that_does_not_exist()"))
        pg_db.rollback()
        hits = search_fts(pg_db, "annual fee")
        assert hits and hits[0] == ids[0]


class TestStandardSqlGrouping:
    """SQLite accepts non-aggregated columns missing from GROUP BY; PostgreSQL
    raises GroupingError. usage.top_used hit exactly that and 500'd two routes."""

    def test_top_used_is_standard_sql(self, sqlite_db):
        from brain.usage import top_used, track_batch

        ids = _seed_canonical(sqlite_db, sqlite_db._ws_id, ROWS[:1])
        scope = ReadScope(sqlite_db._ws_id, "owner")
        track_batch(sqlite_db, sqlite_db._ws_id, ids, context="answer", query="q")
        sqlite_db.commit()
        rows = top_used(sqlite_db, scope, limit=5)
        assert rows and rows[0]["count"] >= 1
        assert rows[0]["statement"]

    @needs_postgres
    def test_top_used_does_not_raise_grouping_error(self, pg_db):
        from brain.usage import top_used, track_batch

        ids = _seed_canonical(pg_db, pg_db._ws_id, ROWS[:1])
        scope = ReadScope(pg_db._ws_id, "owner")
        track_batch(pg_db, pg_db._ws_id, ids, context="answer", query="q")
        pg_db.commit()
        rows = top_used(pg_db, scope, limit=5)
        assert rows and rows[0]["count"] >= 1
        assert rows[0]["statement"]

    @needs_postgres
    def test_usage_summary_does_not_raise(self, pg_db):
        from brain.usage import usage_summary

        _seed_canonical(pg_db, pg_db._ws_id, ROWS)
        scope = ReadScope(pg_db._ws_id, "owner")
        summary = usage_summary(pg_db, scope)
        assert summary["total_knowledge"] == len(ROWS)


class TestInjectionSurface:
    """Query text must reach the database as a bind parameter only."""

    def test_sqlite_survives_hostile_query(self, sqlite_db):
        _seed_canonical(sqlite_db, sqlite_db._ws_id, ROWS)
        ensure_fts(sqlite_db)
        rebuild_fts(sqlite_db)
        for evil in ["'; DROP TABLE knowledge; --", 'a" OR 1=1 --', "*:*"]:
            search_fts(sqlite_db, evil)  # must not raise
        assert sqlite_db.scalar(text("SELECT count(*) FROM knowledge")) == len(ROWS)

    @needs_postgres
    def test_postgres_survives_hostile_query(self, pg_db):
        _seed_canonical(pg_db, pg_db._ws_id, ROWS)
        ensure_fts(pg_db)
        for evil in ["'; DROP TABLE knowledge; --", "a' | 'b", "!&|:*()"]:
            search_fts(pg_db, evil)  # must not raise
        assert pg_db.scalar(text("SELECT count(*) FROM knowledge")) == len(ROWS)


class TestGinIndexIsActuallyUsed:
    """An index the planner ignores is a write cost with no read benefit. With
    few rows Postgres correctly seq-scans, so this loads enough rows that a
    bitmap index scan is the cheaper plan and asserts the plan uses it."""

    @needs_postgres
    def test_bitmap_index_scan_at_scale(self, pg_db):
        ensure_fts(pg_db)
        n = 3000
        ws_id = pg_db._ws_id
        src = Source(
            id=new_id("src"),
            workspace_id=ws_id,
            title="Bulk",
            kind="document",
            sensitivity="public",
            content="bulk",
        )
        pg_db.add(src)
        pg_db.flush()
        src_id = src.id
        # Set-based insert: one distinct proposal id per row because
        # knowledge.proposal_id is UNIQUE. mod() avoids '%' escaping issues
        # between SQLAlchemy and psycopg.
        for table in ("proposals", "knowledge"):
            id_prefix = "prop_" if table == "proposals" else "know_"
            cols = (
                "id, workspace_id, source_id, type, statement, rationale, "
                "source_excerpt, status, critic_notes, engine_memory_id, created_at, summary, tags"
                if table == "proposals"
                else "id, workspace_id, proposal_id, source_id, type, statement, "
                "rationale, source_excerpt, status, version, approved_at, valid_from"
            )
            select_list = (
                f"'{id_prefix}' || lpad(g::text, 24, '0'), :ws, :src, 'decision', "
                f"CASE WHEN mod(g,300)=0 THEN 'enterprise customers pay an annual fee to avoid churn' "
                f"ELSE 'unrelated operational note ' || g || ' about logistics and staffing' END, "
                f"CASE WHEN mod(g,300)=0 THEN 'monthly billing caused churn' ELSE 'facilities note ' || g END, "
                f"'excerpt ' || g, 'approved', '', '', now(), '', '[]'"
                if table == "proposals"
                else f"'{id_prefix}' || lpad(g::text, 24, '0'), :ws, "
                f"'prop_' || lpad(g::text, 24, '0'), :src, 'decision', "
                f"CASE WHEN mod(g,300)=0 THEN 'enterprise customers pay an annual fee to avoid churn' "
                f"ELSE 'unrelated operational note ' || g || ' about logistics and staffing' END, "
                f"CASE WHEN mod(g,300)=0 THEN 'monthly billing caused churn' ELSE 'facilities note ' || g END, "
                f"'excerpt ' || g, 'canonical', 1, now(), now()"
            )
            pg_db.execute(
                text(
                    f"INSERT INTO {table} ({cols}) SELECT {select_list} "
                    f"FROM generate_series(1, :n) AS g"
                ),
                {"ws": ws_id, "src": src_id, "n": n},
            )
        pg_db.commit()
        assert rebuild_fts(pg_db) == n
        pg_db.execute(text("ANALYZE knowledge"))

        from brain.retrieval import PG_TSV_EXPR

        plan_rows = pg_db.execute(
            text(
                f"EXPLAIN (FORMAT TEXT) SELECT id FROM knowledge "
                f"WHERE status='canonical' AND {PG_TSV_EXPR} @@ to_tsquery('english', :tsq) "
                f"LIMIT 20"
            ),
            {"tsq": _build_or_tsquery("annual fee churn")},
        ).fetchall()
        plan = "\n".join(r[0] for r in plan_rows)
        assert PG_TSV_INDEX in plan, f"planner ignored {PG_TSV_INDEX}; plan was:\n{plan}"
