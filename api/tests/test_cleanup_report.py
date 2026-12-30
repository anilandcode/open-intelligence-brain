import json
from datetime import timedelta

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from brain import mcp_hosted, mcp_server
from brain.access import ReadScope, ensure_default_workspace
from brain.checkup import build_cleanup_report, cleanup_reasons
from brain.cli import main as cli_main
from brain.database import Base, SessionLocal
from brain.models import (
    DEFAULT_WORKSPACE_ID,
    AuditEvent,
    Knowledge,
    KnowledgeRevision,
    Proposal,
    Source,
    Workspace,
    new_id,
    now_utc,
)
from brain.services import backfill_provenance
from brain.usage import UsageEvent

CLEAN = "The operations team publishes the shipping schedule every Monday."
QUESTION = "Where should the team publish the shipping schedule?"
REPORT = "/api/v1/knowledge/cleanup-report"


@pytest.mark.parametrize(
    "statement, kind, before, after, reasons",
    [
        (CLEAN, "fact", "", "", []),
        ("Ops", "fact", "", "", ["low_value_fragment"]),
        ("The operations team publishes ship", "fact", "", "ping", ["cut_off"]),
        ("ations publishes the shipping schedule every Monday.", "fact", "r", "", ["cut_off"]),
        (
            "The schedule is posted at northwind.",
            "fact",
            "",
            "example/offer",
            ["url_cutoff", "cut_off"],
        ),
        ("The schedule is posted at https://", "fact", "", "", ["url_cutoff"]),
        (
            "The schedule is at https://brain.example/v1",
            "fact",
            "",
            "/shipping",
            ["url_cutoff", "cut_off"],
        ),
        ("The schedule is at [this link](https://brain.example/v1", "fact", "", "", ["url_cutoff"]),
        (
            'The schedule is at [this link](https://brain.example "Shipping") today.',
            "fact",
            "",
            "",
            [],
        ),
        (QUESTION, "fact", "", "", ["open_question"]),
        (CLEAN, "question", "", "", ["open_question"]),
        ("Please respond only in JSON.", "fact", "", "", ["prompt_instruction"]),
        ("https://brain.example/shipping", "fact", "", "", ["link_only"]),
        (
            "[Shipping schedule](https://brain.example/shipping)",
            "fact",
            "",
            "",
            ["link_only", "formatting"],
        ),
        ("- [ ] Publish the shipping schedule", "fact", "", "", ["task_fragment", "formatting"]),
        ("TODO: Publish the shipping schedule", "fact", "", "", ["task_fragment"]),
        ("## Shipping schedule", "fact", "", "", ["heading_or_label"]),
        ("Shipping schedule:", "fact", "", "", ["heading_or_label"]),
        ("Monday | Shipping | Alice", "fact", "", "", ["formatting"]),
        (
            "The **operations team** publishes the shipping schedule every Monday.",
            "fact",
            "",
            "",
            ["formatting"],
        ),
    ],
)
def test_cleanup_reason_categories(statement, kind, before, after, reasons):
    assert cleanup_reasons(statement, kind, before, after) == reasons


def _seed(
    db, statement, *, content=None, workspace=DEFAULT_WORKSPACE_ID, sensitivity="public", **kwargs
):
    source = Source(
        id=new_id("src"),
        workspace_id=workspace,
        title="Legacy source",
        kind="note",
        sensitivity=sensitivity,
        content=statement if content is None else content,
    )
    db.add(source)
    db.flush()
    proposal = Proposal(
        id=new_id("prop"),
        workspace_id=workspace,
        source_id=source.id,
        statement=statement,
        type="fact",
        rationale="",
        source_excerpt=statement,
        status="approved",
    )
    db.add(proposal)
    db.flush()
    item = Knowledge(
        id=new_id("know"),
        workspace_id=workspace,
        proposal_id=proposal.id,
        source_id=source.id,
        statement=statement,
        type="fact",
        source_excerpt=statement,
        **kwargs,
    )
    db.add(item)
    db.flush()
    return item.id


def _snapshot():
    with SessionLocal() as db:
        return tuple(
            db.execute(select(model.__table__).order_by(model.id)).all()
            for model in (Knowledge, KnowledgeRevision, Source, Proposal, UsageEvent, AuditEvent)
        )


def test_active_counts_review_filter_and_read_only(client, headers):
    with SessionLocal() as db:
        question = _seed(db, QUESTION)
        table = _seed(db, "Monday | Shipping | Alice", last_reviewed_at=now_utc())
        heading = _seed(db, "## Shipping schedule", approved_at=now_utc() + timedelta(seconds=1))
        old = _seed(db, "Another label:", approved_at=now_utc() - timedelta(seconds=1))
        _seed(db, CLEAN)
        _seed(db, QUESTION, status="retired")
        _seed(db, QUESTION, status="superseded")
        _seed(db, QUESTION, expires_at=now_utc() - timedelta(days=1))
        db.commit()

    before = _snapshot()
    response = client.get(REPORT, headers=headers, params={"limit": 2})
    assert response.status_code == 200, response.text
    report = response.json()
    assert report["scanned"] == 5
    assert report["flagged"] == 4
    assert report["by_reason"] == {"formatting": 1, "heading_or_label": 2, "open_question": 1}
    assert [row["knowledge_id"] for row in report["items"]] == [old, question]
    assert all(row["recommended_action"] == "retire" for row in report["items"])
    assert all(row["suggestion"] is None for row in report["items"])

    unreviewed = client.get(REPORT, headers=headers, params={"include_reviewed": False}).json()
    assert (unreviewed["scanned"], unreviewed["flagged"]) == (4, 3)
    assert [row["knowledge_id"] for row in unreviewed["items"]] == [old, question, heading]
    assert table not in [row["knowledge_id"] for row in unreviewed["items"]]
    assert "formatting" not in unreviewed["by_reason"]
    assert _snapshot() == before


def test_scope_and_mcp_tools(client, headers, monkeypatch):
    with SessionLocal() as db:
        db.add(Workspace(id="other", slug="other", name="Other"))
        db.flush()
        public = _seed(db, QUESTION)
        internal = _seed(db, QUESTION, sensitivity="internal")
        private = _seed(db, QUESTION, sensitivity="private")
        foreign = _seed(db, QUESTION, workspace="other")
        db.commit()

    def mint(scopes):
        response = client.post(
            "/api/v1/workspaces/default/tokens",
            headers=headers,
            json={"role": "member", "max_sensitivity": "public", "scopes": scopes},
        )
        assert response.status_code == 201, response.text
        return {"X-Brain-Token": response.json()["principal"]}

    assert client.get(REPORT).status_code == 401
    assert client.get(REPORT, headers=mint(["sources:read"])).status_code == 403
    reader = mint(["brain:read"])
    assert client.get(REPORT, headers=reader, params={"limit": 0}).status_code == 422
    assert client.get(REPORT, headers=reader, params={"limit": 501}).status_code == 422
    assert client.get(REPORT, headers={**reader, "X-Brain-Workspace": "other"}).status_code == 401
    report = client.get(REPORT, headers=reader).json()
    assert (report["scanned"], report["flagged"], report["by_reason"]) == (
        1,
        1,
        {"open_question": 1},
    )
    assert [row["knowledge_id"] for row in report["items"]] == [public]
    with SessionLocal() as db:
        local_member = build_cleanup_report(db, ReadScope(DEFAULT_WORKSPACE_ID, "member"))
    assert {row.item.id for row in local_member.items} == {public, internal}
    assert {row.knowledge_id for row in mcp_server.cleanup_report().items} == {
        public,
        internal,
        private,
    }

    denied = ReadScope("other", "member", operation_scopes=frozenset({"sources:read"}))
    with pytest.raises(PermissionError, match="brain:read"):
        mcp_server.cleanup_report_scoped(100, True, denied)
    allowed = ReadScope("other", "member", "public", operation_scopes=frozenset({"brain:read"}))
    scoped = mcp_server.cleanup_report_scoped(1, False, allowed)
    assert [row.knowledge_id for row in scoped.items] == [foreign]
    monkeypatch.setattr(mcp_hosted, "_caller_scope", lambda: allowed)
    tool = mcp_hosted.build_hosted_mcp()._tool_manager.get_tool("cleanup_report")
    assert tool is not None
    assert tool.fn(limit=1, include_reviewed=False) == scoped


def test_empty_report(client, headers):
    response = client.get(REPORT, headers=headers)
    assert response.status_code == 200, response.text
    assert response.json() == {"scanned": 0, "flagged": 0, "by_reason": {}, "items": []}


@pytest.mark.parametrize(
    "opening, closing, separator, expected_action",
    [
        ('"', '"', " ", "supersede"),
        ("“", "”", "\n", "supersede"),
        ("“", "”", "", "retire"),
    ],
)
def test_cleanup_report_does_not_match_a_stray_quote_to_the_previous_sentence(
    client, headers, opening, closing, separator, expected_action
):
    actual = "Google's Article schema guidance prefers accurate author identities and author URLs."
    statement = closing + (separator + actual if separator else "")
    content = f"All posts use {opening}Flowmarc Editorial Team.{statement}"
    with SessionLocal() as db:
        item_id = _seed(db, statement, content=content)
        db.commit()
        backfill_provenance(db, DEFAULT_WORKSPACE_ID)

    response = client.get(REPORT, headers=headers)
    assert response.status_code == 200, response.text
    (item,) = response.json()["items"]
    assert item["knowledge_id"] == item_id
    assert "cut_off" in item["reasons"]
    assert item["recommended_action"] == expected_action
    assert item["suggestion"] == (actual if separator else None)


def test_cli_reads_existing_database_without_credentials(tmp_path, capsys):
    data_dir = tmp_path / "brain data"
    data_dir.mkdir(mode=0o700)
    path = data_dir / "brain.db"
    engine = create_engine(f"sqlite:///{path}")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        ensure_default_workspace(db)
        db.add(Workspace(id="second", slug="team", name="Team"))
        db.flush()
        _seed(db, QUESTION, last_reviewed_at=now_utc())
        selected = _seed(db, "Shipping schedule:", workspace="second")
        db.commit()
    engine.dispose()
    before = path.read_bytes()

    args = ["cleanup-report", "--data-dir", str(data_dir)]
    assert cli_main(args) == 0
    text = capsys.readouterr().out
    assert "1 flagged of 1 scanned" in text and QUESTION in text and "retire" in text
    assert cli_main([*args, "--unreviewed-only"]) == 0
    assert "No cleanup candidates" in capsys.readouterr().out
    assert cli_main([*args, "--workspace", "team", "--json", "--limit", "1"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["scanned"] == report["flagged"] == 1
    assert [row["knowledge_id"] for row in report["items"]] == [selected]
    assert cli_main([*args, "--workspace", "missing"]) == 1
    assert "workspace not found" in capsys.readouterr().err
    assert cli_main([*args, "--limit", "0"]) == 2
    assert "--limit must be between" in capsys.readouterr().err
    assert path.read_bytes() == before
    assert set(data_dir.iterdir()) == {path}


def test_cli_does_not_create_missing_database(tmp_path, capsys):
    missing = tmp_path / "missing"
    assert cli_main(["cleanup-report", "--data-dir", str(missing)]) == 1
    assert "No existing Brain database" in capsys.readouterr().err
    assert not missing.exists()
