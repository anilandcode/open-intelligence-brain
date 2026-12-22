"""List reads must cost the same number of queries for one row or many."""

import pytest
from sqlalchemy import event, func, select

from brain.database import SessionLocal, engine
from brain.models import Knowledge, KnowledgeRevision, SourceSpan, SourceVersion
from brain.services import (
    knowledge_revision_counts,
    latest_source_version,
    latest_source_versions,
    stale_knowledge_ids,
)

TOPICS = ("renewal", "onboarding", "billing", "support", "travel", "hiring", "security")
KEPT = "We decided that the {} price stays fixed for two years."
CHANGED = "I learned that {} customers value clear evidence over speed."


def _add(client, headers, number, approve=True):
    topic = TOPICS[number]
    content = f"{KEPT.format(topic)}\n\n{CHANGED.format(topic)}"
    source = client.post(
        "/api/v1/sources",
        headers=headers,
        json={"title": f"Note {number}", "kind": "note", "content": content},
    ).json()
    if approve:
        for proposal in client.get("/api/v1/proposals", headers=headers).json():
            assert (
                client.post(
                    f"/api/v1/proposals/{proposal['id']}/approve",
                    headers=headers,
                    json={"as_new": True},
                ).status_code
                == 200
            )
    return source, content


def _queries(client, headers, path):
    seen = []

    def record(conn, cursor, statement, *rest):
        seen.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    try:
        assert client.get(path, headers=headers).status_code == 200
    finally:
        event.remove(engine, "before_cursor_execute", record)
    return len(seen)


@pytest.mark.parametrize(
    "path",
    ["sources", "knowledge", "integrity", "gardening", "routines/digest", "today"],
)
def test_query_count_does_not_grow_with_rows(client, headers, path):
    _add(client, headers, 0)
    few = _queries(client, headers, f"/api/v1/{path}")
    for number in range(1, 7):
        _add(client, headers, number)
    assert _queries(client, headers, f"/api/v1/{path}") <= few + 1


def _reference_is_stale(db, item):
    """The one-item rule as it was first written, kept to check the bulk query."""
    revision = db.scalar(
        select(KnowledgeRevision)
        .where(KnowledgeRevision.knowledge_id == item.id)
        .order_by(KnowledgeRevision.revision.desc())
    )
    latest = latest_source_version(db, item.source_id)
    if not (revision and latest) or revision.source_version_id == latest.id:
        return False
    if revision.source_span_id:
        evidence = db.get(SourceSpan, revision.source_span_id)
        if evidence is not None:
            return not db.scalar(
                select(func.count(SourceSpan.id)).where(
                    SourceSpan.source_version_id == latest.id,
                    SourceSpan.span_hash == evidence.span_hash,
                )
            )
    return True


def test_bulk_staleness_matches_the_single_item_rule(client, headers):
    for number in range(3):
        source, content = _add(client, headers, number)
        if number:
            revised = content.replace(CHANGED.format(TOPICS[number]), "Speed won in the end.")
            response = client.post(
                f"/api/v1/sources/{source['id']}/versions",
                headers=headers,
                json={"content": revised, "change_note": "Corrected"},
            )
            assert response.status_code == 201, response.text
    with SessionLocal() as db:
        # A derived fact has no span of its own.
        derived = db.scalar(
            select(KnowledgeRevision).where(KnowledgeRevision.statement == KEPT.format(TOPICS[1]))
        )
        derived.source_span_id = None
        db.commit()
        items = list(db.scalars(select(Knowledge)))
        expected = {item.id for item in items if _reference_is_stale(db, item)}
        assert stale_knowledge_ids(db, items) == expected
        assert (len(expected), len(items)) == (3, 6)

        source_ids = [item.source_id for item in items]
        newest = latest_source_versions(db, source_ids)
        assert {k: v.id for k, v in newest.items()} == {
            source_id: latest_source_version(db, source_id).id for source_id in source_ids
        }
        assert max(version.version for version in newest.values()) == 2
        assert db.scalar(select(func.count(SourceVersion.id))) == 5
        counts = knowledge_revision_counts(db, [item.id for item in items])
        assert set(counts) == {item.id for item in items}


def test_bulk_helpers_accept_nothing():
    with SessionLocal() as db:
        assert stale_knowledge_ids(db, []) == set()
        assert latest_source_versions(db, []) == {}
        assert knowledge_revision_counts(db, []) == {}
