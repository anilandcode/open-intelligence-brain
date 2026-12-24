"""Splitting and labelling notes, retiring facts, and the checkup list."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from brain.checkup import CUT_OFF, FORMATTING, SHORT, wording_problems
from brain.database import Base, SessionLocal, engine
from brain.extraction import readable_statement, sentence_spans
from brain.main import app
from brain.models import AuditEvent, Knowledge, KnowledgeEdge, SourceSpan, new_id
from brain.services import classify_statement

LINKED = (
    "We decided to publish the offer page on northwind.example/offer before the spring fair. "
    "The harbour office opens at seven in the morning on every working day."
)
OFFICE = "The harbour office opens at seven in the morning on every working day."


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "See the role ([Engineer](https://jobs.example.com/a/1?x=2)) today. It pays well.",
            ["See the role ([Engineer](https://jobs.example.com/a/1?x=2)) today.", "It pays well."],
        ),
        ("Growth was 1.5x in v2.4 alone. Good.", ["Growth was 1.5x in v2.4 alone.", "Good."]),
        ("Read PLAN.md first. Then go.", ["Read PLAN.md first.", "Then go."]),
        ("Ask J. Smith, e.g. by email. Then go.", ["Ask J. Smith, e.g. by email.", "Then go."]),
        ("1. Item No. 4 is late! Really?", ["1. Item No. 4 is late!", "Really?"]),
        ('She said "stop." Then left.', ['She said "stop."', "Then left."]),
        ("**Bold claim.** Next one", ["**Bold claim.**", "Next one"]),
        ("One line\nNext line. ...", ["One line", "Next line."]),
        ("", []),
    ],
)
def test_sentences_end_only_at_real_boundaries(text, expected):
    spans = sentence_spans(text)
    assert [span[2] for span in spans] == expected
    assert all(text[start:end] == span for start, end, span in spans)


def test_readable_wording_drops_marks_and_keeps_words():
    assert readable_statement("- **Key decision:** use [the plan](https://a.example/b)") == (
        "Key decision: use the plan"
    )
    assert readable_statement("> *Soft* `code` with __init__ and 2 * 3 * 4") == (
        "Soft code with __init__ and 2 * 3 * 4"
    )


@pytest.mark.parametrize(
    "statement",
    [
        "Independent or local decision control.",
        "The search engine says it has no preferred length.",
        "Respect prefers-reduced-motion in every view.",
        "A case with problem, constraints, decision trail and tradeoffs.",
    ],
)
def test_a_label_needs_more_than_a_word(statement):
    assert classify_statement(statement) == "fact"


@pytest.mark.parametrize(
    ("statement", "kind"),
    [
        ("Key decision: start with one region.", "decision"),
        ("We have decided to start with one region.", "decision"),
        ("The team learned that short forms convert better.", "lesson"),
    ],
)
def test_a_stated_decision_or_lesson_is_labelled(statement, kind):
    assert classify_statement(statement) == kind


def _capture(client, headers, content=LINKED, sensitivity="internal"):
    source = client.post(
        "/api/v1/sources",
        headers=headers,
        json={
            "title": "Office notes",
            "kind": "note",
            "content": content,
            "sensitivity": sensitivity,
        },
    ).json()
    return [
        p
        for p in client.get("/api/v1/proposals", headers=headers).json()
        if p["source_id"] == source["id"]
    ]


def _bulk_approve(client, headers, proposals):
    ids = [p["id"] for p in proposals]
    body = {"proposal_ids": ids, "action": "approve"}
    result = client.post("/api/v1/proposals/review", headers=headers, json=body).json()
    assert len(result["approved"]) == len(ids)
    return result["approved"]


def _checkup(client, headers):
    response = client.get("/api/v1/knowledge/checkup", headers=headers)
    assert response.status_code == 200
    return response.json()


def _cut_like_the_old_splitter(knowledge_id):
    """Give an item the evidence and wording the previous splitter produced."""
    with SessionLocal() as db:
        item = db.get(Knowledge, knowledge_id)
        cut = LINKED[: LINKED.index(".") + 1]
        span = db.scalar(select(SourceSpan).where(SourceSpan.text == item.source_excerpt))
        span.end_offset, span.text = len(cut), cut
        item.statement = item.source_excerpt = cut
        db.commit()


def test_a_link_stays_whole_in_the_proposal(client, headers):
    assert LINKED.split(" The harbour")[0] in [p["statement"] for p in _capture(client, headers)]


def test_retired_facts_leave_answers_and_can_come_back(client, headers):
    ids = _bulk_approve(client, headers, _capture(client, headers))
    question = {"question": "When does the harbour office open?"}
    ask = lambda: client.post("/api/v1/chat", headers=headers, json=question).json()  # noqa: E731
    answer = ask()
    assert answer["grounded"] and answer["answer"] == OFFICE
    target = answer["citations"][0]["knowledge_id"]
    assert target in ids

    other = next(knowledge_id for knowledge_id in ids if knowledge_id != target)
    with SessionLocal() as db:
        target_item = db.get(Knowledge, target)
        edge = KnowledgeEdge(
            id=new_id("edge"),
            workspace_id=target_item.workspace_id,
            from_knowledge_id=other,
            to_knowledge_id=target,
            relation="extends",
        )
        db.add(edge)
        db.commit()
        edge_id = edge.id

    url = f"/api/v1/knowledge/{target}"
    retired = client.post(f"{url}/retire", headers=headers, json={"reason": "Office closed"})
    assert retired.status_code == 200 and retired.json()["status"] == "retired"
    with SessionLocal() as db:
        assert db.get(KnowledgeEdge, edge_id) is not None
    assert not ask()["grounded"]
    listed = client.get("/api/v1/knowledge?q=harbour", headers=headers).json()
    assert target not in [item["id"] for item in listed]
    history = client.get("/api/v1/knowledge?include_superseded=true", headers=headers).json()
    assert target not in [item["id"] for item in history]
    assert [i["id"] for i in client.get("/api/v1/knowledge/retired", headers=headers).json()] == [
        target
    ]
    # The row, its evidence and its history are all still there.
    assert client.get(url, headers=headers).json()["source_excerpt"] == OFFICE
    assert client.get(f"{url}/revisions", headers=headers).json()

    # A retired item takes no other decision until it is restored.
    assert client.post(f"{url}/retire", headers=headers, json={}).status_code == 409
    assert client.post(f"{url}/reviewed", headers=headers, json={}).status_code == 409
    edit = {"statement": "New words", "change_note": "edit"}
    assert client.post(f"{url}/supersede", headers=headers, json=edit).status_code == 409

    assert client.post(f"{url}/restore", headers=headers).json()["status"] == "canonical"
    with SessionLocal() as db:
        assert db.get(KnowledgeEdge, edge_id) is not None
    assert ask()["grounded"]
    assert client.post(f"{url}/restore", headers=headers).status_code == 409
    with SessionLocal() as db:
        actions = db.scalars(
            select(AuditEvent.action).where(AuditEvent.resource_id == target)
        ).all()
    assert {"knowledge.retired", "knowledge.restored"} <= set(actions)


def test_checkup_lists_unread_items_with_the_cut_ones_first(client, headers):
    ids = _bulk_approve(client, headers, _capture(client, headers))
    cut_id = next(
        k["id"]
        for k in client.get("/api/v1/knowledge", headers=headers).json()
        if "northwind" in k["statement"]
    )
    _cut_like_the_old_splitter(cut_id)

    report = _checkup(client, headers)
    assert (report["remaining"], report["kept"], report["retired"]) == (len(ids), 0, 0)
    first = report["items"][0]
    assert first["knowledge"]["id"] == cut_id
    assert CUT_OFF in first["problems"]
    assert first["suggestion"] == LINKED.split(" The harbour")[0]
    assert report["items"][1]["problems"] == [] and report["items"][1]["suggestion"] is None

    # Fix one, keep one: both are now checked, and the list is empty.
    fix = {"statement": first["suggestion"], "change_note": "Completed a cut sentence"}
    url = "/api/v1/knowledge"
    assert client.post(f"{url}/{cut_id}/supersede", headers=headers, json=fix).status_code == 200
    other = report["items"][1]["knowledge"]["id"]
    assert client.post(f"{url}/{other}/reviewed", headers=headers, json={}).status_code == 200
    report = _checkup(client, headers)
    assert (report["remaining"], report["kept"], report["items"]) == (0, 2, [])


def test_an_item_approved_on_its_own_is_already_checked(client, headers):
    proposal = _capture(client, headers)[0]
    client.post(f"/api/v1/proposals/{proposal['id']}/approve", headers=headers, json={})
    report = _checkup(client, headers)
    assert (report["remaining"], report["kept"]) == (0, 1)


def test_wording_problems():
    assert wording_problems("The offer page is published on northwind.", " ", "e") == [CUT_OFF]
    assert wording_problems("com is where the offer page now lives", ".", "") == [CUT_OFF]
    assert wording_problems("- **Local** control of every single office", "", "\n") == [FORMATTING]
    assert wording_problems("Too short to use.", "", " ") == [SHORT]


def test_a_retired_item_stays_retired_in_a_backup(client, headers):
    ids = _bulk_approve(client, headers, _capture(client, headers))
    client.post(f"/api/v1/knowledge/{ids[0]}/retire", headers=headers, json={})
    backup = client.get("/api/v1/export", headers=headers).json()
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    # Starting again creates the owner in the empty database.
    with TestClient(app) as fresh:
        restored = fresh.post(
            "/api/v1/restore",
            headers=headers,
            json={"backup": backup, "confirm_empty_workspace": True},
        )
        assert restored.status_code == 200, restored.text
        retired = fresh.get("/api/v1/knowledge/retired", headers=headers).json()
        assert [item["id"] for item in retired] == [ids[0]]
        live = fresh.get("/api/v1/knowledge", headers=headers).json()
        assert ids[0] not in [item["id"] for item in live]
