from datetime import UTC, datetime

import pytest
from sqlalchemy import create_engine, text

from brain.access import ReadScope
from brain.database import SessionLocal
from brain.extraction import suggest_expiry
from brain.models import DEFAULT_WORKSPACE_ID, Proposal
from brain.profile import get_owner_profile


@pytest.mark.parametrize(
    ("statement", "reference", "expected_day", "phrase"),
    [
        ("Expires TODAY.", datetime(2026, 4, 15, 12, tzinfo=UTC), "2026-04-15", "TODAY"),
        ("Keep it tonight", datetime(2026, 4, 15, 12, tzinfo=UTC), "2026-04-15", "tonight"),
        ("Use tomorrow.", datetime(2026, 4, 15, 12, tzinfo=UTC), "2026-04-16", "tomorrow"),
        ("Valid this week", datetime(2026, 4, 15, 12, tzinfo=UTC), "2026-04-19", "this week"),
        ("Valid this week", datetime(2026, 4, 19, 12, tzinfo=UTC), "2026-04-19", "this week"),
        ("Valid next week", datetime(2026, 4, 19, 12, tzinfo=UTC), "2026-04-26", "next week"),
        ("Use this month", datetime(2026, 4, 15, 12, tzinfo=UTC), "2026-04-30", "this month"),
        (
            "Use it end of the month",
            datetime(2024, 2, 4, 12, tzinfo=UTC),
            "2024-02-29",
            "end of the month",
        ),
        ("Keep until Friday", datetime(2026, 4, 15, 12, tzinfo=UTC), "2026-04-17", "until Friday"),
        (
            "Keep till Wednesday",
            datetime(2026, 4, 15, 12, tzinfo=UTC),
            "2026-04-15",
            "till Wednesday",
        ),
        (
            "Keep through Thursday",
            datetime(2026, 4, 15, 12, tzinfo=UTC),
            "2026-04-16",
            "through Thursday",
        ),
        ("Keep by Tuesday", datetime(2026, 4, 15, 12, tzinfo=UTC), "2026-04-21", "by Tuesday"),
        (
            "Keep through Jan 5",
            datetime(2026, 4, 15, 12, tzinfo=UTC),
            "2027-01-05",
            "through Jan 5",
        ),
        ("Keep by 5 January", datetime(2026, 1, 1, 12, tzinfo=UTC), "2026-01-05", "by 5 January"),
        (
            "Keep until 2027-01-05",
            datetime(2026, 4, 15, 12, tzinfo=UTC),
            "2027-01-05",
            "until 2027-01-05",
        ),
        (
            "Keep by 2026-01-05",
            datetime(2026, 4, 15, 12, tzinfo=UTC),
            "2027-01-05",
            "by 2026-01-05",
        ),
        (
            "Keep for the next 3 days",
            datetime(2026, 4, 15, 12, tzinfo=UTC),
            "2026-04-18",
            "for the next 3 days",
        ),
        (
            "Keep for the next 2 weeks",
            datetime(2026, 4, 15, 12, tzinfo=UTC),
            "2026-04-29",
            "for the next 2 weeks",
        ),
    ],
)
def test_suggest_expiry_patterns(statement, reference, expected_day, phrase):
    expiry, matched = suggest_expiry(statement, reference)
    assert expiry == datetime.fromisoformat(f"{expected_day}T23:59:59.999999+00:00")
    assert matched == phrase


@pytest.mark.parametrize(
    "statement",
    [
        "The date is Jan 5.",
        "The migration finishes on 2027-01-05.",
        "This is a someday project.",
        "The deadline is todayish.",
    ],
)
def test_suggest_expiry_does_not_guess_from_unanchored_dates_or_partial_words(statement):
    assert suggest_expiry(statement, datetime(2026, 4, 15, tzinfo=UTC)) == (None, "")


def test_transcript_intake_suggests_expiry_but_manual_approval_does_not_apply_it(client, headers):
    response = client.post(
        "/api/v1/sources",
        headers=headers,
        json={
            "title": "Staging note",
            "kind": "transcript",
            "sensitivity": "internal",
            "content": "We are using the staging DB until Friday.",
        },
    )
    assert response.status_code == 201, response.text
    proposal = next(
        row
        for row in client.get("/api/v1/proposals", headers=headers).json()
        if row["source_id"] == response.json()["id"]
    )
    created = datetime.fromisoformat(response.json()["created_at"].replace("Z", "+00:00"))
    expected, phrase = suggest_expiry(proposal["statement"], created)
    actual = datetime.fromisoformat(proposal["suggested_expires_at"].replace("Z", "+00:00"))
    if actual.tzinfo is None:
        actual = actual.replace(tzinfo=UTC)
    assert actual == expected
    assert proposal["expiry_phrase"] == phrase == "until Friday"

    approved = client.post(f"/api/v1/proposals/{proposal['id']}/approve", headers=headers, json={})
    assert approved.status_code == 200, approved.text
    assert approved.json()["expires_at"] is None


def test_confirmed_suggested_expiry_leaves_current_reads_but_remains_in_history(client, headers):
    source = client.post(
        "/api/v1/sources",
        headers=headers,
        json={
            "title": "QA mirror",
            "kind": "note",
            "sensitivity": "internal",
            "content": "The QA data mirror uses read-only replicas until Friday.",
        },
    ).json()
    proposal = next(
        row
        for row in client.get("/api/v1/proposals", headers=headers).json()
        if row["source_id"] == source["id"]
    )
    assert proposal["suggested_expires_at"]
    past = datetime(2020, 1, 1, tzinfo=UTC)
    with SessionLocal() as db:
        stored = db.get(Proposal, proposal["id"])
        assert stored is not None
        stored.suggested_expires_at = past
        db.commit()
    approved = client.post(
        f"/api/v1/proposals/{proposal['id']}/approve",
        headers=headers,
        json={"expires_at": past.isoformat()},
    )
    assert approved.status_code == 200, approved.text
    item = approved.json()
    assert item["expired"] is True
    actual_expiry = datetime.fromisoformat(item["expires_at"].replace("Z", "+00:00"))
    if actual_expiry.tzinfo is None:
        actual_expiry = actual_expiry.replace(tzinfo=UTC)
    assert actual_expiry == past
    assert item["id"] not in {
        row["id"]
        for row in client.get(
            "/api/v1/search", headers=headers, params={"q": "QA data mirror"}
        ).json()
    }
    assert client.get(f"/api/v1/knowledge/{item['id']}", headers=headers).json()["expired"] is True
    assert client.get(f"/api/v1/knowledge/{item['id']}/revisions", headers=headers).json()
    with SessionLocal() as db:
        profile = get_owner_profile(db, ReadScope(DEFAULT_WORKSPACE_ID, "owner"))
        profile_ids = {entry.knowledge_id for entry in [*profile.static, *profile.dynamic]}
    assert item["id"] not in profile_ids
    answer = client.post(
        "/api/v1/chat",
        headers=headers,
        json={"question": "What does the QA data mirror use?"},
    ).json()
    assert item["id"] not in {citation["knowledge_id"] for citation in answer["citations"]}


def test_proposal_expiry_migration_is_additive_and_idempotent(monkeypatch):
    from brain import migrate

    legacy_engine = create_engine("sqlite:///:memory:")
    try:
        with legacy_engine.begin() as connection:
            connection.execute(text("CREATE TABLE proposals (id VARCHAR(32) PRIMARY KEY)"))
            connection.execute(text("INSERT INTO proposals (id) VALUES ('legacy')"))
        monkeypatch.setattr(migrate, "engine", legacy_engine)
        assert migrate.add_proposal_expiry_fields() == [
            "proposals.suggested_expires_at",
            "proposals.expiry_phrase",
        ]
        assert migrate.add_proposal_expiry_fields() == []
        with legacy_engine.connect() as connection:
            assert connection.execute(
                text("SELECT suggested_expires_at, expiry_phrase FROM proposals WHERE id='legacy'")
            ).one() == (None, "")
    finally:
        legacy_engine.dispose()
