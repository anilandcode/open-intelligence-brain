"""Opt-in checks for the memorybench runner: `pytest benchmarks/tests`.

They use small synthetic records in each dataset's shape, so they need no
download and make no network call.
"""

import socket

import pytest
from brain.config import get_settings
from brain.database import SessionLocal
from brain.models import AuditEvent, Knowledge
from run_memorybench import (
    PINS,
    Pin,
    fetch,
    gold_recall,
    locomo_f1,
    locomo_units,
    longmemeval_units,
    run,
)
from sqlalchemy import select

LONGMEMEVAL = [
    {
        "question_id": "q1",
        "question_type": "single-session-user",
        "question": "What degree did I graduate with?",
        "question_date": "2023/05/30 (Tue) 23:40",
        "answer": "Business Administration",
        "answer_session_ids": ["s-degree"],
        "haystack_dates": ["2023/05/20 (Sat) 10:00", "2023/05/01 (Mon) 09:00"],
        "haystack_session_ids": ["s-degree", "s-garden"],
        "haystack_sessions": [
            [
                {
                    "role": "user",
                    "content": "I graduated with a degree in Business Administration.",
                },
                {
                    "role": "assistant",
                    "content": "Congratulations on finishing your studies!",
                },
            ],
            [
                {
                    "role": "user",
                    "content": "My tomato plants in the garden need more sunlight.",
                }
            ],
        ],
    },
    {
        "question_id": "q2_abs",
        "question_type": "single-session-user",
        "question": "Which violin teacher did I hire?",
        "question_date": "2023/06/01 (Thu) 08:00",
        "answer": "You did not mention hiring a violin teacher.",
        "answer_session_ids": [],
        "haystack_dates": ["2023/05/02 (Tue) 09:00"],
        "haystack_session_ids": ["s-other"],
        "haystack_sessions": [
            [
                {
                    "role": "user",
                    "content": "I graduated with a degree in Business Administration.",
                }
            ]
        ],
    },
]

LOCOMO = [
    {
        "sample_id": "conv-x",
        "conversation": {
            "speaker_a": "Caroline",
            "speaker_b": "Melanie",
            "session_1_date_time": "1:56 pm on 8 May, 2023",
            "session_1": [
                {
                    "speaker": "Caroline",
                    "dia_id": "D1:1",
                    "text": "I adopted a beagle puppy and named him Biscuit last weekend.",
                },
                {
                    "speaker": "Melanie",
                    "dia_id": "D1:2",
                    "text": "Biscuit sounds adorable!",
                },
            ],
            "session_2_date_time": "2:10 pm on 20 May, 2023",
            "session_2": [
                {
                    "speaker": "Melanie",
                    "dia_id": "D2:1",
                    "text": "I started evening pottery classes at the studio downtown.",
                }
            ],
        },
        "qa": [
            {
                "question": "What did Caroline name the beagle puppy she adopted?",
                "answer": "Biscuit",
                "evidence": ["D1:1"],
                "category": 4,
            },
            {
                "question": "What did Caroline say about her violin recital?",
                "adversarial_answer": "it went well",
                "evidence": [],
                "category": 5,
            },
        ],
    }
]


@pytest.fixture
def offline(monkeypatch):
    attempts: list[object] = []

    def refuse(*args, **kwargs):
        attempts.append(args)
        raise OSError("the memorybench runner must stay offline by default")

    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket.socket, "connect", refuse)
    return attempts


def test_longmemeval_sessions_are_chronological_and_gold_stays_out():
    unit = longmemeval_units(LONGMEMEVAL, limit=1)[0]
    assert [s.label for s in unit.sessions] == ["s-garden", "s-degree"]
    assert unit.questions[0].evidence == {"s-degree"}
    assert longmemeval_units(LONGMEMEVAL)[1].questions[0].abstain


def test_longmemeval_runs_offline_in_fresh_workspaces(token, offline):
    report = run("longmemeval", longmemeval_units(LONGMEMEVAL), token=token)
    assert offline == []
    assert get_settings().strict_local is True
    assert report["config"]["chat_model"] is None
    first, unanswerable = report["results"]
    assert first["grounded"] and first["hit_rank"] == 1 and first["cited_evidence"]
    assert first["score"] == 1.0
    assert not unanswerable["grounded"]
    overall = report["summary"]["overall"]
    assert overall["abstained_correctly"] == 1.0
    assert overall["evidence_recall_at_5"] == 1.0
    with SessionLocal() as db:
        workspaces = {item.workspace_id for item in db.scalars(select(Knowledge))}
    assert len(workspaces) == 2


def test_every_canonical_item_came_through_the_approval_endpoint(token, offline):
    report = run("locomo", locomo_units(LOCOMO), token=token)
    with SessionLocal() as db:
        approvals = db.scalars(
            select(AuditEvent).where(AuditEvent.action == "knowledge.approved")
        ).all()
        items = db.scalars(select(Knowledge)).all()
    assert report["ingest"]["approved"] == len(approvals) == len(items) > 0
    assert all(event.actor_kind != "system" for event in approvals)
    single_hop, adversarial = report["results"]
    assert single_hop["grounded"] and single_hop["score"] > 0
    assert (
        adversarial["answer"].startswith("Not mentioned")
        and adversarial["score"] == 1.0
    )


def test_locomo_scoring_matches_the_official_categories():
    assert locomo_f1("Biscuit", "Biscuit", 4) == 1.0
    assert locomo_f1("The beagle Biscuit", "Biscuit", 2) == pytest.approx(2 / 3)
    assert locomo_f1("pottery, painting", "painting, pottery", 1) == 1.0
    assert locomo_f1("camping; hiking", "camping; hiking", 3) == pytest.approx(2 / 3)
    assert locomo_f1("That is not mentioned.", "anything", 5) == 1.0
    assert locomo_f1("Biscuit", "anything", 5) == 0.0
    assert (
        gold_recall("You studied Business Administration.", "Business Administration")
        == 1.0
    )


def test_fetch_refuses_a_file_whose_hash_does_not_match_the_pin(tmp_path):
    (tmp_path / "data.json").write_text("[]")
    with pytest.raises(ValueError, match="sha256"):
        fetch(
            Pin("data.json", "https://invalid.example/data.json", "0" * 64, "MIT"),
            tmp_path,
        )


def test_pins_match_memorybench():
    assert PINS["longmemeval_s"].sha256.startswith("d6f21ea9")
    assert PINS["locomo"].sha256.startswith("79fa87e9")
    assert "3eb6f2c585f5e1699204e3c3bdf7adc5c28cb376" in PINS["locomo"].url
