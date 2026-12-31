"""Answers that need more than one approved item, without loosening abstention."""

import pytest
from test_intake_and_answers import _approve_all, _capture, _other_workspace

from brain.access import ReadScope
from brain.mcp_server import ask_brain_scoped
from brain.models import DEFAULT_WORKSPACE_ID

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
        "What does zentrix cost per seat and which companies does it sell to?",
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


POSITIONING = "Flowmarc positions itself as an AI search visibility partner, not a Webflow agency."
TOOLING = "Flowmarc uses Webflow for marketing pages and custom code for application logic."
DISCOVERY = "Hunt OS is the layer-0 discovery system upstream of the CRM."
BATCHING = "Hunt OS uses metro batches to concentrate outreach instead of a national spray."


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        (
            "How should Flowmarc position itself instead of a Webflow agency, "
            "and when does Flowmarc use Webflow versus custom code?",
            [POSITIONING, TOOLING],
        ),
        (
            "What is Hunt OS's layer-0 role vs a CRM, and why use metro batches "
            "instead of a national spray?",
            [DISCOVERY, BATCHING],
        ),
        (
            "How should Flowmarc position itself instead of a Webflow agency? "
            "When does Flowmarc use Webflow versus custom code?",
            [POSITIONING, TOOLING],
        ),
        ("What was Flowmarc's Series A valuation?", []),
        ("When did Hunt OS migrate to AWS EKS?", []),
        (
            "When does Flowmarc use Webflow versus custom code, and what was its Series A valuation?",
            [],
        ),
        (
            "Why use metro batches instead of a national spray? When did Hunt OS migrate to AWS EKS?",
            [],
        ),
    ],
)
def test_ask_brain_requires_evidence_for_every_question(client, headers, question, expected):
    for statement in (POSITIONING, TOOLING, DISCOVERY, BATCHING):
        _capture(client, headers, statement)
    _approve_all(client, headers)

    answer = ask_brain_scoped(question, ReadScope(DEFAULT_WORKSPACE_ID, "owner"))

    assert answer.grounded is bool(expected)
    assert sorted(citation.excerpt for citation in answer.citations) == sorted(expected)
    assert all(statement in answer.answer for statement in expected)
