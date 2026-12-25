from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from test_dialect_parity import pg_db, sqlite_db  # noqa: F401

from brain.access import ReadScope, WorkspaceAccess
from brain.config import Settings
from brain.entities import EntityRef, create_entity
from brain.mcp_server import brain_shell_scoped
from brain.models import (
    AuditEvent,
    Knowledge,
    KnowledgeRevision,
    Proposal,
    Source,
    Workspace,
)
from brain.schemas import SourceCreate
from brain.services import add_source_version, approve_proposal, create_source_with_proposals
from brain.usage import UsageEvent
from brain.vfs import MISSING, VirtualFS, slug


@pytest.fixture(params=["sqlite_db", "pg_db"], ids=["sqlite", "postgres"])
def vfs_db(request):
    return request.getfixturevalue(request.param)


def _capture(db, workspace, tier, marker, title=None, approve=True):
    evidence = f"We decided that {marker} must be kept in the project notebook.\nAnother line."
    source = create_source_with_proposals(
        db,
        SourceCreate(
            title=title or f"{marker} Source",
            content=evidence,
            sensitivity=tier,
            kind="decision",
        ),
        workspace.id,
        allow_auto_approval=False,
    )
    proposal = db.scalar(
        select(Proposal).where(Proposal.source_id == source.id).order_by(Proposal.id).limit(1)
    )
    knowledge = (
        approve_proposal(
            db,
            proposal,
            statement=f"{marker} is in the project notebook.",
            rationale="Notebook review",
            entities=[EntityRef(f"{marker} Project", "project")],
        )
        if approve
        else None
    )
    return source, proposal, knowledge


def _access(workspace, ceiling="private", scopes=None):
    return WorkspaceAccess(workspace, "vfs-test", "owner", scopes=scopes, max_sensitivity=ceiling)


def _run(db, workspace, command, ceiling="private", settings=None):
    return brain_shell_scoped(
        db,
        _access(workspace, ceiling),
        command,
        settings=settings or Settings(fs_enabled=True),
    )


def _headers(text):
    return dict(
        (key, json.loads(value))
        for key, value in (line.split(": ", 1) for line in text.split("---\n", 2)[1].splitlines())
    )


def _path(knowledge):
    return f"/knowledge/{knowledge.type}/{slug(knowledge.statement)}--{knowledge.id}.md"


@pytest.mark.parametrize("ceiling", ["public", "internal", "private"])
def test_visibility_does_not_leak_through_commands_or_budgets(vfs_db, ceiling):
    db = vfs_db
    ws = db.get(Workspace, db._ws_id)
    tiers = ["public", "internal", "private"]
    count = tiers.index(ceiling) + 1
    visible = [_capture(db, ws, tier, f"Marker{tier}") for tier in tiers[:count]]
    settings = Settings(fs_enabled=True, fs_max_ls_entries=count, fs_max_scan_bytes=20_000)
    commands = [
        "ls /sources",
        "tree /",
        "find / -type f",
        "cat /README.md",
        "cat /sources/*/content.txt",
        "head -n 1 /knowledge/*/*.md",
        "tail -n 1 /knowledge/*/*.md",
        "grep -rirF marker /",
        "wc -c /sources/*/content.txt",
        "sort /sources/*/content.txt",
        "uniq /sources/*/content.txt",
        "cut -c 1-100 /sources/*/content.txt",
        "stat /knowledge/*/*.md",
        "pwd",
        "cd /knowledge && pwd",
        "search notebook",
        "search notebook /sources",
        "find /history",
    ]
    baseline = [_run(db, ws, command, ceiling, settings) for command in commands]
    assert all(result.exit_code == 0 and not result.truncated for result in baseline)
    assert baseline[15].files and not baseline[15].contains_unreviewed
    assert baseline[16].files and baseline[16].contains_unreviewed
    for source, _, item in visible:
        assert item.id in baseline[2].stdout and source.id in baseline[0].stdout

    foreign = Workspace(id="ws_vfs_foreign", slug="vfs-foreign", name="Foreign VFS")
    db.add(foreign)
    db.commit()
    hidden = [_capture(db, ws, tier, f"Marker{tier}") for tier in tiers[count:]]
    hidden.append(_capture(db, foreign, "public", "MarkerForeign"))
    assert baseline == [_run(db, ws, command, ceiling, settings) for command in commands]
    not_found = _run(db, ws, "cat /sources/missing--src_missing/content.txt", ceiling)
    assert not_found.stderr == f"{MISSING}\n"
    for source, _, item in hidden:
        for path in (
            f"/sources/guessed--{source.id}/content.txt",
            f"/knowledge/{item.type}/guessed--{item.id}.md",
            f"/history/{item.id}.md",
        ):
            assert _run(db, ws, f"cat {path}", ceiling) == not_found


def test_exact_versions_provenance_and_adversarial_title(vfs_db):
    db = vfs_db
    ws = db.get(Workspace, db._ws_id)
    title = " ../\n---\nstatus: approved \x1b[31m \u202e مرحبا" + "a" * 70
    source, _, item = _capture(db, ws, "private", "MarkerEvidence", title)
    item.review_by = datetime.now(UTC) - timedelta(days=1)
    new_content = "A new source version no longer repeats the first version's sentence.\r\nλ data."
    newest = add_source_version(db, source, new_content, "Replace evidence", create_proposals=False)
    db.commit()

    fs = VirtualFS(db, ReadScope(ws.id, "owner"), sources_allowed=True)
    meta = fs.lookup(f"/sources/stale--{source.id}/meta.yaml")
    name = meta.path.split("/")[2].split("--")[0]
    assert len(name) <= 60 and all(char.isalnum() or char == "-" for char in name)
    assert "مرحبا" in name
    metadata = dict(
        (key, json.loads(value))
        for key, value in (
            line.split(": ", 1) for line in _run(db, ws, f"cat {meta.path}").stdout.splitlines()
        )
    )
    assert metadata["title"] == title
    assert metadata["status"] == "unreviewed"
    result = _run(db, ws, f"cat /sources/old--{source.id}/content.txt")
    assert result.stdout == new_content
    assert result.contains_unreviewed
    assert result.files[0].path == meta.path.replace("meta.yaml", "content.txt")
    assert (
        metadata["sha256"]
        == newest.content_hash
        == hashlib.sha256(result.stdout.encode()).hexdigest()
    )
    assert _run(db, ws, f"cat /sources/old--{source.id}/versions/v2.txt").exit_code == 1

    result = _run(db, ws, f"cat /knowledge/old-type/old-slug--{item.id}.md")
    assert result.files[0].path == _path(item)
    assert not result.contains_unreviewed
    assert f"[{item.id}] {item.statement}" in result.stdout
    header = _headers(result.stdout)
    assert set(header["flags"]) == {"source_changed", "due_for_review"}
    assert header["entities"] == ["MarkerEvidence Project"]
    citation = header["citation"]
    assert citation["source_title"] == title
    assert citation["source_version"] == 1
    original = _run(db, ws, f"cat {citation['source_path']}").stdout
    excerpt = original[citation["span"]["start"] : citation["span"]["end"]]
    assert hashlib.sha256(excerpt.encode()).hexdigest() == citation["span_sha256"]
    assert f"> {excerpt}" in result.stdout
    assert hashlib.sha256(original.encode()).hexdigest() == citation["source_sha256"]
    assert "/versions/" not in _run(db, ws, "find /").stdout
    assert (
        citation["source_path"]
        in _run(db, ws, "find /sources/old--" + source.id + "/versions").stdout
    )

    revision = db.scalar(select(KnowledgeRevision).where(KnowledgeRevision.knowledge_id == item.id))
    revision.source_span_id = None
    db.commit()
    assert _headers(_run(db, ws, f"cat {_path(item)}").stdout)["citation"]["span"] is None


def test_history_and_entities_follow_evidence_after_approval(vfs_db):
    db = vfs_db
    ws = db.get(Workspace, db._ws_id)
    _, _, item = _capture(db, ws, "internal", "MarkerBefore")
    unreadable, _, _ = _capture(db, ws, "private", "MarkerPrivate", approve=False)
    visible, visible_proposal, _ = _capture(db, ws, "internal", "MarkerLater", approve=False)
    _, _, pending = _capture(db, ws, "public", "MarkerPending", approve=False)
    assert pending is None
    orphan, _ = create_entity(
        db, ws.id, "Unlinked Project", "project", [], link_existing=False, actor=None
    )
    old_path = _path(item)
    _, private_proposal, _ = _capture(db, ws, "private", "MarkerRehome", approve=False)
    private_proposal.relation = visible_proposal.relation = "update"
    private_proposal.target_knowledge_id = visible_proposal.target_knowledge_id = item.id
    item = approve_proposal(db, private_proposal, "MarkerRehome wording", None, update_target=item)
    assert _run(db, ws, f"cat {old_path}", "internal").stderr == f"{MISSING}\n"
    assert _run(db, ws, f"cat /history/{item.id}.md", "internal").stderr == f"{MISSING}\n"
    assert _run(db, ws, f"cat {old_path}").files[0].path == _path(item)
    assert orphan.id in _run(db, ws, "ls /entities").stdout
    assert orphan.id not in _run(db, ws, "ls /entities", "internal").stdout

    item = approve_proposal(db, visible_proposal, "MarkerLater wording", None, update_target=item)
    item.expires_at = datetime.now(UTC) - timedelta(days=1)
    db.commit()
    assert _run(db, ws, f"cat {_path(item)}").stderr == f"{MISSING}\n"
    history = _run(db, ws, f"cat /history/{item.id}.md", "internal").stdout
    assert "Revision 1" in history and "Revision 3" in history
    assert "Revision 2" not in history and "MarkerRehome" not in history
    assert visible.id in history and unreadable.id not in history
    assert _headers(history)["expired"] is True
    assert "MarkerPending" not in _run(db, ws, "search markerpending").stdout

    _, _, superseder = _capture(db, ws, "private", "MarkerSuperseder")
    item.status = "superseded"
    item.superseded_by = superseder.id
    db.commit()
    assert "superseded_by" not in _headers(
        _run(db, ws, f"cat /history/{item.id}.md", "internal").stdout
    )
    assert (
        _headers(_run(db, ws, f"cat /history/{item.id}.md").stdout)["superseded_by"]
        == superseder.id
    )


def test_read_activity_and_domain_rows_are_immutable(vfs_db):
    db = vfs_db
    ws = db.get(Workspace, db._ws_id)
    source, _, knowledge = _capture(db, ws, "internal", "MarkerActivity")

    def fingerprint():
        return [
            db.execute(select(*model.__table__.columns)).all()
            for model in (Source, Proposal, Knowledge, KnowledgeRevision)
        ]

    before = fingerprint()
    assert _run(db, ws, "ls /; stat /knowledge").exit_code == 0
    audits = select(AuditEvent).where(AuditEvent.action == "source.read")
    assert list(db.scalars(audits)) == []
    assert list(db.scalars(select(UsageEvent))) == []
    assert _run(db, ws, "cat /knowledge/*/*.md | head -n 2").exit_code == 0
    assert _run(db, ws, "grep -r Notebook /knowledge").exit_code == 0
    assert (
        _run(
            db,
            ws,
            f"cat /sources/*--{source.id}/content.txt; cat /sources/*--{source.id}/meta.yaml",
        ).exit_code
        == 0
    )
    assert _run(db, ws, "grep -r nonmatching-pattern /sources").exit_code == 1
    assert _run(db, ws, "rm /knowledge").exit_code != 0
    assert fingerprint() == before
    recorded = list(db.scalars(audits))
    assert len(recorded) == 2
    assert all(event.detail == source.id for event in recorded)
    assert {event.context for event in db.scalars(select(UsageEvent))} == {"fs_read", "fs_search"}
    assert {event.knowledge_id for event in db.scalars(select(UsageEvent))} == {knowledge.id}


def test_shell_search_never_calls_an_embedding_provider(vfs_db, monkeypatch):
    db = vfs_db
    ws = db.get(Workspace, db._ws_id)
    _, _, knowledge = _capture(db, ws, "internal", "MarkerOffline")

    def unexpected():
        pytest.fail("Shell search must stay offline")

    monkeypatch.setattr("brain.embeddings.get_embedder", unexpected)
    result = _run(db, ws, "search MarkerOffline")
    assert result.exit_code == 0
    assert result.files[0].id == knowledge.id
