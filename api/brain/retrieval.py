"""Full-text search over canonical knowledge — dialect aware.

Two backends behind one interface:

- **SQLite** uses an FTS5 virtual table (`knowledge_fts`) ranked by BM25. FTS5
  is a separate structure from `knowledge`, so it must be synced manually after
  every approval, supersession and deletion.
- **PostgreSQL** uses `to_tsvector` / `plainto_tsquery` over an expression GIN
  index, ranked by `ts_rank_cd`. The engine maintains the index on the search
  text assembled by the sync functions.

ILIKE remains the last-resort fallback so a read never hard-fails when neither
backend is available.

Transaction hygiene — read this before adding a probe:

On PostgreSQL a statement error aborts the *entire* transaction, and every
later statement fails with `InFailedSqlTransaction` until it is rolled back. An
earlier `_fts_available()` swallowed the exception without rolling back, which
meant the failed `CREATE VIRTUAL TABLE` probe poisoned the session and took
`POST /api/v1/chat` down with a 500 — while plain GET routes, which never touch
FTS, kept working. Every `except` here rolls back before returning.
"""

from __future__ import annotations

import json
import logging
import math
import re
from collections import defaultdict
from datetime import UTC, datetime
from functools import lru_cache
from itertools import batched
from threading import Lock
from weakref import WeakKeyDictionary

from sqlalchemy import bindparam, func, or_, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from .extraction import EXTRACTED_RATIONALE, parse_tags
from .models import Entity, Knowledge, KnowledgeEntity, Source

log = logging.getLogger(__name__)

FTS_TABLE = "knowledge_fts"

# Bump this whenever the index's SHAPE or CONTENT changes: new columns indexed,
# a different tokenizer, or — as happened here — the table being declared in a
# form that cannot store what we read back out of it. `ensure_fts` compares the
# installed version with this constant and rebuilds on mismatch, which turns
# "an old index silently behaves incorrectly" into "old index detected, rebuilt,
# version recorded". The roadmap anticipated index-version tracking; this is it.
#
#   1 = original FTS5 table, declared contentless (broken: ids read back NULL)
#   2 = content-storing FTS5 on SQLite; tsvector GIN index on PostgreSQL
#   3 = omit the default extraction rationale from searchable text
#   4 = index source titles, tags, and linked entity names and aliases
SEARCH_INDEX_VERSION = 4

# Single-row bookkeeping table. Created by ensure_fts rather than as a
# SQLAlchemy model on purpose: it is part of the index lifecycle, so it must not
# depend on `create_all` having already run and registered this module.
INDEX_STATE_TABLE = "search_index_state"

# The PostgreSQL search expression. It MUST be textually identical in the index
# DDL and in every query, or the planner will not match the query to the index
# and every search silently degrades to a sequential scan. Build both from this
# constant — never retype the expression.
PG_TSV_EXPR = "to_tsvector('english', coalesce(search_text, ''))"
PG_TSV_INDEX = "knowledge_tsv_idx"

_fts_ready: WeakKeyDictionary[Engine, bool] = WeakKeyDictionary()
_fts_lock = Lock()


def dialect_name(db: Session) -> str:
    """The SQLAlchemy dialect in use: 'sqlite', 'postgresql', ..."""
    bind = db.get_bind()
    return bind.dialect.name if bind is not None else ""


def is_postgres(db: Session) -> bool:
    return dialect_name(db).startswith("postgres")


def _probe(db: Session, sql: str) -> bool:
    """Run a cheap capability probe, always leaving the session usable.

    The rollback in `except` is the whole point: without it a failed probe on
    PostgreSQL aborts the transaction and poisons every later query.
    """
    try:
        db.execute(text(sql))
        return True
    except Exception as exc:
        db.rollback()
        log.debug("capability probe failed (%s): %s", sql.split()[0:3], exc)
        return False


def _fts_available(db: Session) -> bool:
    """Whether the dialect's ranked index exists and is queryable."""
    bind = db.get_bind()
    engine = bind.engine
    with _fts_lock:
        cached = _fts_ready.get(engine)
    if cached is not None:
        return cached
    sql = (
        "SELECT to_tsvector('english', '') @@ plainto_tsquery('english', '')"
        if bind.dialect.name == "postgresql"
        else f"SELECT * FROM {FTS_TABLE} LIMIT 0"
    )
    available = _probe(db, sql)
    with _fts_lock:
        return _fts_ready.setdefault(engine, available)


def forget_fts_cache(db: Session | None = None) -> None:
    with _fts_lock:
        if db is None:
            _fts_ready.clear()
        else:
            _fts_ready.pop(db.get_bind().engine, None)


# --- schema ---------------------------------------------------------------


def ensure_fts(db: Session) -> bool:
    """Bring the ranked index up to SEARCH_INDEX_VERSION.

    Creates it when absent, and drops-and-recreates it when the installed
    version is behind, so an index shape that no longer matches the code can
    never linger on an upgraded deployment. Returns True when ranked search is
    available; False means callers fall back to ILIKE, which still returns
    correct (if less well ordered) results.

    The version is written by `rebuild_fts`, not here, so it is only recorded
    once the index actually holds data. Recording it in `ensure_fts` would mark
    a schema as current while its contents were still empty.
    """
    forget_fts_cache(db)
    installed = _read_index_version(db)
    if installed != SEARCH_INDEX_VERSION:
        log.info(
            "Search index is stale (installed=%s, code=%d); rebuilding",
            installed,
            SEARCH_INDEX_VERSION,
        )
        if not _drop_stale_indexes(db, installed):
            return False
    if is_postgres(db):
        return _ensure_postgres_index(db)
    return _ensure_sqlite_fts5(db)


def _ensure_postgres_index(db: Session) -> bool:
    """Expression GIN index over the knowledge text columns."""
    try:
        db.execute(
            text(
                f"CREATE INDEX IF NOT EXISTS {PG_TSV_INDEX} ON knowledge USING gin ({PG_TSV_EXPR})"
            )
        )
        db.commit()
        return True
    except Exception as exc:
        db.rollback()
        log.warning("PostgreSQL tsvector index unavailable, falling back to ILIKE: %s", exc)
        return False


def _read_index_version(db: Session) -> int | None:
    """The installed search-index version, or None when unrecorded.

    None means "this deployment predates version tracking", which is treated as
    stale so the first boot after an upgrade rebuilds once and records itself.
    """
    try:
        db.execute(
            text(f"CREATE TABLE IF NOT EXISTS {INDEX_STATE_TABLE} (version INTEGER NOT NULL)")
        )
        db.commit()
        row = db.execute(text(f"SELECT version FROM {INDEX_STATE_TABLE} LIMIT 1")).fetchone()
        return int(row[0]) if row else None
    except Exception as exc:
        db.rollback()
        log.warning("Could not read search index version: %s", exc)
        return None


def _write_index_version(db: Session, version: int) -> None:
    """Record the installed version. Best effort: never fail a boot over it."""
    try:
        db.execute(text(f"DELETE FROM {INDEX_STATE_TABLE}"))
        db.execute(text(f"INSERT INTO {INDEX_STATE_TABLE} (version) VALUES (:v)"), {"v": version})
        db.commit()
    except Exception as exc:
        db.rollback()
        log.warning("Could not record search index version %d: %s", version, exc)


def index_is_stale(db: Session) -> bool:
    """True when the installed index predates SEARCH_INDEX_VERSION.

    Callers rebuild on this rather than inspecting DDL shapes, so a future index
    change needs only a version bump instead of another bespoke detector.
    """
    installed = _read_index_version(db)
    return installed != SEARCH_INDEX_VERSION


def _drop_stale_indexes(db: Session, installed: int | None) -> bool:
    """Discard outdated derived search data before rebuilding the index."""
    try:
        if is_postgres(db):
            db.execute(text(f"DROP INDEX IF EXISTS {PG_TSV_INDEX}"))
        else:
            db.execute(text(f"DROP TABLE IF EXISTS {FTS_TABLE}"))
        if installed is None or installed < 3:
            db.execute(
                text(
                    "UPDATE knowledge SET embedding = NULL, embedding_model = NULL, "
                    "embedding_version = NULL WHERE rationale = :rationale AND embedding IS NOT NULL"
                ),
                {"rationale": EXTRACTED_RATIONALE},
            )
        db.commit()
        return True
    except Exception as exc:
        db.rollback()
        log.warning("Could not drop stale search data: %s", exc)
        return False
    finally:
        forget_fts_cache(db)


def _fts_is_contentless(db: Session) -> bool:
    """True when the existing FTS5 table was declared with `content=''`.

    A contentless FTS5 table stores no column values at all — they exist only
    to be matched against, and any SELECT of them returns NULL. That made
    `search_fts` return `[None, None, ...]`, which is truthy, so
    `search_knowledge` took the ranked branch, matched `id IN (NULL)` against
    nothing, and returned an empty result list without ever reaching the ILIKE
    fallback that would have found the row. The visible symptom: after a
    restart (which runs `rebuild_fts` and so populates the index) the Brain
    could no longer find its own approved knowledge.

    The table is a derived index, so dropping and recreating it is safe —
    `rebuild_fts` runs immediately after in the lifespan and repopulates it
    from `knowledge`. No provenance lives here.
    """
    try:
        row = db.execute(
            text("SELECT sql FROM sqlite_master WHERE type='table' AND name=:n"),
            {"n": FTS_TABLE},
        ).fetchone()
    except Exception:
        db.rollback()
        return False
    if not row or not row[0]:
        return False
    # Match the declaration in any spacing/quoting variant.
    return "content=''" in row[0].replace(" ", "") or 'content=""' in row[0].replace(" ", "")


def _ensure_sqlite_fts5(db: Session) -> bool:
    """FTS5 virtual table storing the searchable knowledge columns.

    Deliberately NOT contentless: we select `knowledge_id` back out of this
    table to rank results, so the values have to be stored. See
    `_fts_is_contentless` for what went wrong when they were not.
    """
    try:
        if _fts_is_contentless(db):
            # Legacy index from an earlier release. Drop so the CREATE below
            # rebuilds it in the content-storing shape.
            db.execute(text(f"DROP TABLE {FTS_TABLE}"))
            db.commit()
            log.info("Recreated %s as a content-storing FTS5 table", FTS_TABLE)
        db.execute(
            text(f"""
            CREATE VIRTUAL TABLE IF NOT EXISTS {FTS_TABLE} USING fts5(
                knowledge_id UNINDEXED,
                statement,
                rationale,
                type,
                source_excerpt,
                source_title,
                tags,
                entities,
                tokenize='porter unicode61'
            )
        """)
        )
        db.commit()
        return True
    except Exception as exc:
        db.rollback()
        log.warning("FTS5 unavailable, falling back to ILIKE: %s", exc)
        return False


def rebuild_fts(db: Session, *, ranked: bool = True) -> int:
    """Full rebuild from the knowledge table. Returns rows indexed.

    Called at startup and after a schema migration. Records
    `SEARCH_INDEX_VERSION` on success so the next boot knows the installed index
    matches the code and does not rebuild again.

    Populate search_text even when ranked retrieval is unavailable, since
    historical search and the fallback use it too.
    """
    forget_fts_cache(db)
    sqlite_fts = ranked and _has_sqlite_index(db)
    if sqlite_fts:
        db.execute(text(f"DELETE FROM {FTS_TABLE}"))
    count = 0
    last_id = ""
    while items := list(
        db.scalars(
            select(Knowledge).where(Knowledge.id > last_id).order_by(Knowledge.id).limit(500)
        )
    ):
        count += _sync_index_batch(db, items, sqlite_fts=sqlite_fts)
        db.flush()
        last_id = items[-1].id
    db.commit()
    if ranked and (sqlite_fts or is_postgres(db)):
        _write_index_version(db, SEARCH_INDEX_VERSION)
    return count


# --- sync -----------------------------------------------------------------


def _has_sqlite_index(db: Session) -> bool:
    # Unlike a failed SELECT on the virtual table, this does not roll back a write
    # transaction when FTS5 is unavailable.
    return dialect_name(db) == "sqlite" and bool(
        db.scalar(
            text("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = :name"),
            {"name": FTS_TABLE},
        )
    )


def _sync_index_batch(db: Session, items: list[Knowledge], *, sqlite_fts: bool) -> int:
    from .entities import parse_aliases

    sources = {
        (source.workspace_id, source.id): source
        for source in db.scalars(
            select(Source).where(Source.id.in_({item.source_id for item in items}))
        )
    }
    names: dict[tuple[str, str], list[str]] = defaultdict(list)
    for kid, workspace_id, name, aliases in db.execute(
        select(KnowledgeEntity.knowledge_id, Entity.workspace_id, Entity.name, Entity.aliases)
        .join(Entity, Entity.id == KnowledgeEntity.entity_id)
        .where(KnowledgeEntity.knowledge_id.in_([item.id for item in items]))
        .order_by(Entity.id)
    ):
        names[kid, workspace_id].extend([name, *parse_aliases(aliases)])

    now = datetime.now(UTC)
    count = 0
    rows = []
    for item in items:
        source = sources.get((item.workspace_id, item.source_id))
        if source is None or source.redacted_at is not None:
            item.search_text = ""
            continue
        columns = {
            "statement": item.statement,
            "rationale": searchable_rationale(item.rationale),
            "type": item.type,
            "source_excerpt": item.source_excerpt,
            "source_title": source.title,
            "tags": " ".join(parse_tags(item.tags)),
            "entities": " ".join(dict.fromkeys(names[item.id, item.workspace_id])),
        }
        item.search_text = " ".join(filter(None, columns.values()))
        if item.status == "canonical" and (
            source.expires_at is None or source.expires_at.replace(tzinfo=UTC) > now
        ):
            count += 1
            if sqlite_fts:
                rows.append({"kid": item.id, **columns})
    if rows:
        db.execute(
            text(f"""
                INSERT INTO {FTS_TABLE}
                    (knowledge_id, statement, rationale, type, source_excerpt, source_title, tags, entities)
                VALUES (:kid, :statement, :rationale, :type, :source_excerpt, :source_title, :tags, :entities)
            """),
            rows,
        )
    return count


def sync_fts_insert(db: Session, item: Knowledge) -> None:
    """Add one knowledge item to the index after approval."""
    _sync_index_batch(db, [item], sqlite_fts=_has_sqlite_index(db))
    db.flush()


def searchable_rationale(rationale: str) -> str:
    return "" if rationale == EXTRACTED_RATIONALE else rationale


def sync_fts_update(db: Session, item: Knowledge) -> None:
    """Update one knowledge item in the index after supersession."""
    sync_search_index(db, [item])


def sync_search_index(db: Session, items: list[Knowledge]) -> None:
    """Refresh derived text and replace the SQLite rows for changed knowledge."""
    if not items:
        return
    sqlite_fts = _has_sqlite_index(db)
    for batch in batched(items, 500):
        if sqlite_fts:
            db.execute(
                text(f"DELETE FROM {FTS_TABLE} WHERE knowledge_id IN :ids").bindparams(
                    bindparam("ids", expanding=True)
                ),
                {"ids": [item.id for item in batch]},
            )
        _sync_index_batch(db, list(batch), sqlite_fts=sqlite_fts)
        db.flush()


def sync_fts_delete(db: Session, knowledge_id: str) -> None:
    """Remove one knowledge item from the index."""
    if not _has_sqlite_index(db):
        return
    db.execute(
        text(f"DELETE FROM {FTS_TABLE} WHERE knowledge_id = :kid"),
        {"kid": knowledge_id},
    )


# --- search ---------------------------------------------------------------

_QUERY_STOP_WORDS = frozenset(
    "a an and are as at be by can could did do does for from had has have how i in into "
    "is it me of on or our please should tell that the their this to was we were what when "
    "where which who why will with would you your about".split()
)
PARAPHRASE_GROUPS = (
    "annual yearly",
    "begin start commence",
    "buy purchase",
    "config configuration settings",
    "delete remove",
    "disk file files",
    "end finish",
    "fast faster quick quickly",
    "maximum max",
    "minimum min",
    "mvp prototype",
    "permit allow",
    "photo photos photograph photographs photography",
    "require mandate",
    "ship shipping deliver delivery",
)
_CONCEPT_GROUPS = (
    *PARAPHRASE_GROUPS,
    "deploy deployment release rollout ship shipping deliver delivery",
    "reside resides residence hometown",
    "salary salaries compensation wage wages paycheck remuneration",
    "prefer prefers preferred preference favorite favourite",
    "deadline deadlines timeline",
    "auth authentication login signin credentials",
    "database databases postgres postgresql sqlite",
    "customer customers tenant tenants",
    "budget budgeting expenditure spending affordability cost price pricing",
    "allergy allergies allergic allergen allergens",
    "architecture architectural framework frameworks",
    "vacation holidays pto",
    "refund refunds reimburse reimbursement",
    "churn attrition retention",
)
_QUERY_CONCEPTS = {
    term: group for concept in _CONCEPT_GROUPS for group in [concept.split()] for term in group
}
MIN_VECTOR_SIMILARITY = 0.25


def search_terms(query: str) -> list[str]:
    """Require some evidence beyond common words in the query's framing."""
    return list(
        dict.fromkeys(
            term for term in re.findall(r"[^\W_]+", query.lower()) if term not in _QUERY_STOP_WORDS
        )
    )


def expand_query_terms(terms: list[str]) -> list[str]:
    exact = set(terms)
    return list(
        dict.fromkeys(
            synonym
            for term in terms
            if term not in _QUERY_STOP_WORDS
            for synonym in _QUERY_CONCEPTS.get(term, ())
            if synonym not in exact
        )
    )


def search_fts(db: Session, query: str, limit: int = 20, scope=None) -> list[str]:
    return [kid for kid, _ in search_fts_scored(db, query, limit, scope)]


def search_fts_scored(
    db: Session, query: str, limit: int = 20, scope=None
) -> list[tuple[str, float]]:
    """Ranked knowledge ids and relative lexical scores, best match first.

    Pass the caller's `ReadScope`. The scope is applied inside the ranked
    query, before LIMIT: ranking every workspace and filtering afterwards let a
    busy neighbouring workspace (or private rows a member cannot read) fill the
    top N, so a caller's own matches were cut off and search fell back to ILIKE
    or abstained. `scope=None` searches the whole index and is only for
    index-level tests and maintenance.

    Returns an empty list when ranked search is unavailable or the query has no
    terms, which tells the caller to use the ILIKE fallback. Never raises: a
    search backend problem must not turn a read into a 500.
    """
    terms = search_terms(query)
    if not terms or limit <= 0:
        return []
    postgres = is_postgres(db)
    backend = _search_postgres if postgres else _search_sqlite_fts5
    ranked = backend(db, " ".join(terms), limit, scope)
    if not ranked or ranked[0][1] <= 0:
        return []
    if scope is not None and not postgres:
        # BM25 uses statistics for the entire SQLite index, including unreadable
        # rows. Expose the scoped ordering rather than the corpus-wide magnitudes.
        return [(kid, 1.0 / rank) for rank, (kid, _) in enumerate(ranked, start=1)]
    best = ranked[0][1]
    return [(kid, score / best) for kid, score in ranked if score > 0]


def _scope_clause(scope, knowledge_alias: str) -> tuple[str, dict]:
    """SQL fragment + params restricting knowledge rows to a ReadScope.

    Mirrors `ReadScope.apply(…, Knowledge)`: the row's own workspace, and a
    source in that workspace whose sensitivity the caller may read.
    """
    if scope is None:
        return "", {}
    clause = f"""
        AND {knowledge_alias}.workspace_id = :scope_ws
        AND {knowledge_alias}.source_id IN (
            SELECT id FROM sources
            WHERE workspace_id = :scope_ws AND sensitivity IN :scope_sens
              AND redacted_at IS NULL AND (expires_at IS NULL OR expires_at > :source_now)
        )
    """
    return clause, {
        "scope_ws": scope.workspace_id,
        "scope_sens": list(scope.permitted),
        "source_now": datetime.now(UTC),
    }


def _search_postgres(db: Session, query: str, limit: int, scope=None) -> list[tuple[str, float]]:
    """ts_rank_cd over the expression GIN index.

    Terms are OR'd, matching the SQLite FTS5 path and the ILIKE fallback. This
    matters for correctness, not just ranking: `plainto_tsquery` ANDs its terms,
    so a multi-word question that SQLite answers would abstain on PostgreSQL.
    Abstention is this product's safety mechanism, so over-abstention on one
    dialect is a real behavioural divergence — a hosted Brain would answer fewer
    questions than a local one over identical data.

    The tsquery string is built from terms already stripped to `\\w+` by the same
    regex the FTS5 path uses, then quoted per term so nothing inside a term can
    be read as a tsquery operator. It still travels as a bind parameter, so
    there is no string interpolation into SQL.
    """
    tsquery = _build_or_tsquery(query)
    if not tsquery:
        return []
    scope_sql, scope_params = _scope_clause(scope, "knowledge")
    statement = text(f"""
        SELECT id, ts_rank_cd({PG_TSV_EXPR}, to_tsquery('english', :tsq)) AS rank
        FROM knowledge
        WHERE status = 'canonical'
          AND (expires_at IS NULL OR expires_at > :now)
          AND {PG_TSV_EXPR} @@ to_tsquery('english', :tsq)
          {scope_sql}
        ORDER BY rank DESC, id
        LIMIT :limit
    """)
    if scope_params:
        statement = statement.bindparams(bindparam("scope_sens", expanding=True))
    try:
        rows = db.execute(
            statement,
            {"tsq": tsquery, "limit": limit, "now": datetime.now(UTC), **scope_params},
        ).fetchall()
        return [(kid, float(rank)) for kid, rank in rows]
    except Exception as exc:
        db.rollback()
        log.warning("PostgreSQL tsvector search failed, falling back to ILIKE: %s", exc)
        return []


def _build_or_tsquery(query: str) -> str:
    """Turn free text into a safe OR'd `to_tsquery` expression.

    Returns "" when the query has no word characters, which tells the caller to
    fall through to ILIKE rather than issue a tsquery Postgres would reject.
    """
    # Same sanitisation as the FTS5 path: drop everything that is not a word
    # character or whitespace. That removes quotes, `&`, `|`, `!`, `*` and `:`
    # before the terms reach the tsquery grammar.
    cleaned = re.sub(r"[^\w\s]", "", query.lower()).strip()
    terms = [term for term in cleaned.split() if term]
    if not terms:
        return ""
    # Quote each term so the parser treats it as a literal lexeme, and let
    # 'english' stemming apply. `'a' | 'b'` is OR.
    return " | ".join(f"'{term}'" for term in terms)


def _search_sqlite_fts5(db: Session, query: str, limit: int, scope=None) -> list[tuple[str, float]]:
    """BM25 over the FTS5 virtual table."""
    if not _fts_available(db):
        return []
    # Strip FTS5 syntax characters before building the match expression, then
    # quote each term so a stray `*`, `"` or `-` cannot change query meaning.
    cleaned = re.sub(r"[^\w\s]", "", query.lower()).strip()
    terms = cleaned.split()
    if not terms:
        return []
    # OR for broader recall; BM25 does the ranking.
    fts_query = " OR ".join(f'"{term}"' for term in terms)
    if scope is None:
        statement = text(f"""
            SELECT {FTS_TABLE}.knowledge_id, {FTS_TABLE}.rank
            FROM {FTS_TABLE}
            LEFT JOIN knowledge AS k ON k.id = {FTS_TABLE}.knowledge_id
            WHERE {FTS_TABLE} MATCH :query
              AND (k.id IS NULL OR k.status = 'canonical')
              AND (k.id IS NULL OR k.expires_at IS NULL OR k.expires_at > :now)
            ORDER BY rank
            LIMIT :limit
        """)
        params: dict = {
            "query": fts_query,
            "limit": limit,
            "now": datetime.now(UTC).replace(tzinfo=None),
        }
    else:
        scope_sql, scope_params = _scope_clause(scope, "k")
        statement = text(f"""
            SELECT {FTS_TABLE}.knowledge_id, {FTS_TABLE}.rank
            FROM {FTS_TABLE}
            JOIN knowledge AS k ON k.id = {FTS_TABLE}.knowledge_id
            WHERE {FTS_TABLE} MATCH :query
              AND k.status = 'canonical'
              AND (k.expires_at IS NULL OR k.expires_at > :now)
              {scope_sql}
            ORDER BY {FTS_TABLE}.rank
            LIMIT :limit
        """).bindparams(bindparam("scope_sens", expanding=True))
        params = {
            "query": fts_query,
            "limit": limit,
            "now": datetime.now(UTC).replace(tzinfo=None),
            **scope_params,
            "source_now": datetime.now(UTC).replace(tzinfo=None).isoformat(sep=" "),
        }
    try:
        rows = db.execute(statement, params).fetchall()
        # Drop NULL ids. A truthy `[None]` once told search_knowledge that the
        # ranked path had answered, so the ILIKE fallback — which would have
        # found the row — never ran. Filtering here means no future index
        # misconfiguration can silence search again.
        matches = [
            (kid, -float(rank)) for kid, rank in rows if kid is not None and rank is not None
        ]
        if any(kid is None for kid, _ in rows):
            log.warning(
                "FTS5 returned %d NULL knowledge_id(s); index shape is wrong — "
                "recreate it with content stored",
                sum(kid is None for kid, _ in rows),
            )
        return matches
    except Exception as exc:
        db.rollback()
        forget_fts_cache(db)
        log.warning("FTS query failed, falling back to ILIKE: %s", exc)
        return []


@lru_cache(maxsize=2048)
def _parsed_embedding(knowledge_id: str, version: int, embedding: str) -> tuple[float, ...]:
    try:
        values = json.loads(embedding)
        if not isinstance(values, list) or not all(
            type(value) in (int, float) and math.isfinite(value) for value in values
        ):
            return ()
    except (ValueError, OverflowError, RecursionError):
        return ()
    return tuple(values)


def _cosine(a: list[float], b: tuple[float, ...]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    return sum(x * y for x, y in zip(a, b, strict=True))  # L2-normalised, so dot == cosine


def vector_search(db: Session, query_vec: list[float], scope, limit: int = 20) -> list[str]:
    return [kid for kid, _ in _vector_search_scored(db, query_vec, scope, limit)]


def _vector_search_scored(
    db: Session,
    query_vec: list[float],
    scope,
    limit: int,
    *,
    model: str | None = None,
    min_similarity: float = MIN_VECTOR_SIMILARITY,
) -> list[tuple[str, float]]:
    """Rank knowledge by cosine similarity to query_vec, best first.

    Only rows that carry an embedding, narrowed by the caller's ReadScope. Empty
    when nothing is embedded yet, so the caller keeps the keyword path. Never
    raises: a vector problem must not turn a read into a 500.
    """
    if not query_vec:
        return []
    from .vectors import pgvector_ready, pgvector_search

    if pgvector_ready(db):
        scope_sql, scope_params = _scope_clause(scope, "knowledge")
        matches = pgvector_search(
            db, query_vec, scope_sql, scope_params, limit, min_similarity, model=model
        )
        if matches is not None:
            return matches
    model_filter = (Knowledge.embedding_model == model,) if model is not None else ()
    try:
        rows = db.execute(
            scope.apply(
                select(Knowledge.id, Knowledge.embedding, Knowledge.version).where(
                    Knowledge.status == "canonical",
                    Knowledge.embedding.is_not(None),
                    *model_filter,
                    func.coalesce(Knowledge.embedding_version, 1) == Knowledge.version,
                    or_(
                        Knowledge.expires_at.is_(None),
                        Knowledge.expires_at > datetime.now(UTC),
                    ),
                ),
                Knowledge,
            )
        ).all()
    except Exception as exc:
        db.rollback()
        log.warning("vector candidate load failed: %s", exc)
        return []
    scored: list[tuple[float, str]] = []
    for knowledge_id, embedding, version in rows:
        vec = _parsed_embedding(knowledge_id, version, embedding)
        sim = _cosine(query_vec, vec)
        if sim > min_similarity:
            scored.append((min(1.0, sim), knowledge_id))
    scored.sort(key=lambda row: row[0], reverse=True)
    return [(kid, score) for score, kid in scored[:limit]]


def _rrf(rankings: list[list[str]], limit: int, k: int = 60) -> list[str]:
    return [kid for kid, _ in _rrf_scored(rankings, limit, k)]


def _rrf_scored(
    rankings: list[list[str]],
    limit: int,
    k: int = 60,
    *,
    weights: list[float] | None = None,
) -> list[tuple[str, float]]:
    """Reciprocal Rank Fusion across result lists.

    score(id) = sum(1 / (k + rank)) over every list it appears in. Rank-based, so
    it needs no score calibration between BM25 and cosine — the standard fusion
    for hybrid retrieval.
    """
    weights = weights if weights is not None else [1.0] * len(rankings)
    scores: dict[str, float] = {}
    for ranking, weight in zip(rankings, weights, strict=True):
        for rank, kid in enumerate(ranking, start=1):
            scores[kid] = scores.get(kid, 0.0) + weight / (k + rank)
    ordered = sorted(scores, key=lambda kid: scores[kid], reverse=True)
    maximum = sum(weights) / (k + 1)
    return [(kid, scores[kid] / maximum) for kid in ordered[:limit]]


def hybrid_search(db: Session, scope, query: str, limit: int = 20) -> list[str]:
    return [kid for kid, _ in hybrid_search_scored(db, scope, query, limit)]


def hybrid_search_scored(
    db: Session, scope, query: str, limit: int = 20
) -> list[tuple[str, float]]:
    """Fuse exact FTS, related concepts, and optional vectors by rank.

    Falls back to whichever single source answers, and to an empty list when
    neither does (sending the caller to the ILIKE fallback). Never raises.
    """
    from .config import get_settings
    from .embeddings import LocalSemanticEmbedder, get_embedder

    terms = search_terms(query)
    if limit <= 0 or not terms:
        return []
    vectors: list[tuple[str, float]] = []
    embedder = get_embedder()
    if embedder is not None:
        qv = embedder.embed(query)
        if qv:
            floor = (
                get_settings().local_embedding_min_similarity
                if isinstance(embedder, LocalSemanticEmbedder)
                else MIN_VECTOR_SIMILARITY
            )
            vectors = _vector_search_scored(
                db, qv, scope, limit, model=embedder.model, min_similarity=floor
            )
    fts = search_fts_scored(db, query, limit=limit, scope=scope)
    expanded = []
    if synonyms := expand_query_terms(terms):
        exact_ids = {kid for kid, _ in fts}
        expanded = [
            kid
            for kid, _ in search_fts_scored(
                db, " ".join(synonyms), limit=limit + len(fts), scope=scope
            )
            if kid not in exact_ids
        ]
    if not expanded and not (fts and vectors):
        return fts or vectors
    rankings = [
        (ranking, weight)
        for ranking, weight in (
            ([kid for kid, _ in fts], 1.0),
            ([kid for kid, _ in vectors], 1.0),
            (expanded, 0.75),
        )
        if ranking
    ]
    if not fts and not vectors:
        return [(kid, score * 0.5) for kid, score in _rrf_scored([expanded], limit)]
    return _rrf_scored(
        [ranking for ranking, _ in rankings],
        limit,
        k=min(60, max(1, limit // 2)) if expanded else 60,
        weights=[weight for _, weight in rankings],
    )
