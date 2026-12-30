"""Answers that need more than one approved item, without loosening abstention."""

import pytest
from test_intake_and_answers import _approve_all, _capture, _other_workspace

PRICING = "The platform costs 900 dollars per seat each year."
MARKET = "Flowmarc sells mainly to logistics companies."


def _ask(client, headers, question):
    response = client.post("/api/v1/chat", headers=headers, json={"question": question})
    assert response.status_code == 200, response.text
    return response.json()


def _cited(answer):
    return sorted(citation["excerpt"] for citation in answer["citations"])


@pytest.fixture
def brain(client, headers):
    _capture(client, headers, PRICING, title="Flowmarc pricing sheet")
    _capture(client, headers, MARKET)
    _capture(client, headers, "Dana Lee owns the billing migration.")
    _capture(client, headers, "Omar Haddad owns the mobile app.")
    _approve_all(client, headers)


@pytest.mark.parametrize(
    ("question", "excerpts"),
    [
        # Two items about one subject, one of them naming it only in its title.
        (
            "What does Flowmarc cost per seat and which companies does it sell to?",
            [MARKET, PRICING],
        ),
        # A near match whose source title supplies the name.
        ("What does Flowmarc cost per seat?", [PRICING]),
    ],
)
def test_items_that_together_cover_the_question_are_cited(
    client, headers, brain, question, excerpts
):
    answer = _ask(client, headers, question)
    assert answer["grounded"] is True
    assert _cited(answer) == sorted(excerpts)
    assert not {c["knowledge_id"] for c in answer["citations"]} & {
        c["knowledge_id"] for c in answer["near_matches"]
    }


@pytest.mark.parametrize(
    "question",
    [
        # A term no item covers.
        "What revenue did Flowmarc book per seat from logistics companies?",
        # A false premise assembled from two subjects.
        "Does Dana Lee own the mobile app?",
        # An unknown subject.
        "What does Zentrix cost per seat and which companies does it sell to?",
        # A number no item states.
        "Does Flowmarc cost 500 dollars per seat and sell to logistics companies?",
    ],
)
def test_partial_or_unrelated_coverage_still_abstains(client, headers, brain, question):
    answer = _ask(client, headers, question)
    assert answer["grounded"] is False
    assert answer["citations"] == []


def test_combined_answers_never_cross_workspaces(client, headers):
    other = _other_workspace("combined")
    _capture(client, headers, PRICING, title="Flowmarc pricing sheet")
    _approve_all(client, headers)
    _capture(client, other, MARKET)
    _approve_all(client, other)
    question = "What does Flowmarc cost per seat and which companies does it sell to?"
    for caller in (headers, other):
        answer = _ask(client, caller, question)
        assert answer["grounded"] is False
        assert answer["citations"] == []
