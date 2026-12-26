"""Transfer: an admin-confirmed import of a backup into a new, empty workspace.

Restore refuses a backup from another workspace (see test_workspaces.py); the
transfer path is the one way to move a Brain, and these tests prove it carries
the evidence chain and nothing that grants access.
"""

import base64
from datetime import UTC, datetime

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from brain.access import ensure_default_workspace, grant_workspace
from brain.database import engine
from brain.models import (
    ApiCredential,
    AuditEvent,
    Knowledge,
    KnowledgeRevision,
    Proposal,
    ProposalEvidence,
    Source,
    SourceSpan,
    SourceVersion,
    Workspace,
    WorkspaceGrant,
)
from brain.services import encrypt_backup_data, restore_preview

ACME = {"X-Brain-Token": "token-a", "X-Brain-Workspace": "acme"}
NOVA = {"X-Brain-Token": "token-n", "X-Brain-Workspace": "nova"}
NOVA_MEMBER = {"X-Brain-Token": "token-n-member", "X-Brain-Workspace": "nova"}


def _seed() -> None:
    with Session(engine) as db:
        ensure_default_workspace(db)
        for workspace_id, slug, name in (("ws_acme", "acme", "Acme"), ("ws_nova", "nova", "Nova")):
            if db.get(Workspace, workspace_id) is None:
                db.add(Workspace(id=workspace_id, slug=slug, name=name))
        db.flush()
        grant_workspace(db, db.get(Workspace, "ws_acme"), "token-a", role="owner")
        grant_workspace(db, db.get(Workspace, "ws_nova"), "token-n", role="owner")
        grant_workspace(db, db.get(Workspace, "ws_nova"), "token-n-member", role="member")
        db.commit()


def _acme_backup(client) -> dict:
    """Approve a fact in Acme, revise it, mint a key, and export."""
    client.post(
        "/api/v1/sources",
        headers=ACME,
        json={
            "title": "Retention decision",
            "kind": "decision",
            "sensitivity": "internal",
            "content": "We decided that customer audit logs are retained for seven years.",
        },
    )
    proposal = client.get("/api/v1/proposals", headers=ACME).json()[0]
    item = client.post(f"/api/v1/proposals/{proposal['id']}/approve", headers=ACME, json={}).json()
    revised = client.post(
        f"/api/v1/knowledge/{item['id']}/supersede",
        headers=ACME,
        json={
            "statement": "Customer audit logs are retained for seven years, then deleted.",
            "rationale": "Deletion after retention is part of the decision.",
            "change_note": "Clarified deletion",
        },
    )
    assert revised.status_code == 200, revised.text
    minted = client.post(
        "/api/v1/workspaces/acme/tokens", headers=ACME, json={"role": "owner", "name": "ci"}
    )
    assert minted.status_code == 201, minted.text
    backup = client.get("/api/v1/export", headers=ACME).json()
    assert backup["workspace"]["id"] == "ws_acme"
    return backup


def _confirmed(backup, **extra) -> dict:
    return {
        "backup": backup,
        "confirm_empty_workspace": True,
        "confirm_source_workspace": "ws_acme",
        **extra,
    }


def _evidence_chain(db: Session, workspace_id: str) -> list[tuple]:
    """Everything a citation depends on, without ids, so two workspaces compare."""
    chain = []
    for item in db.scalars(select(Knowledge).where(Knowledge.workspace_id == workspace_id)):
        source = db.get(Source, item.source_id)
        assert source.workspace_id == workspace_id
        proposal = db.get(Proposal, item.proposal_id)
        assert proposal.workspace_id == workspace_id
        evidence = db.get(ProposalEvidence, proposal.id)
        version = db.get(SourceVersion, evidence.source_version_id)
        span = db.get(SourceSpan, evidence.source_span_id)
        assert db.get(Source, version.source_id).workspace_id == workspace_id
        assert span.source_version_id == version.id
        revisions = db.scalars(
            select(KnowledgeRevision)
            .where(KnowledgeRevision.knowledge_id == item.id)
            .order_by(KnowledgeRevision.revision)
        ).all()
        for revision in revisions:
            assert db.get(Source, revision.source_id).workspace_id == workspace_id
            assert db.get(SourceVersion, revision.source_version_id).source_id == revision.source_id
        chain.append(
            (
                item.statement,
                item.source_excerpt,
                item.version,
                source.content,
                version.content_hash,
                span.text,
                span.span_hash,
                proposal.source_excerpt,
                [(r.revision, r.statement, r.source_excerpt, r.change_note) for r in revisions],
            )
        )
    return sorted(chain)


def test_transfer_into_a_new_empty_workspace_preserves_evidence_and_drops_credentials(client):
    _seed()
    backup = _acme_backup(client)
    transferred_proposal = backup["proposals"][0]
    transferred_proposal["suggested_expires_at"] = "2027-01-05T23:59:59.999999+00:00"
    transferred_proposal["expiry_phrase"] = "until Jan 5"
    # A hand-built or foreign archive may smuggle access material; none of it travels.
    backup["workspace_grants"] = [{"principal": "token-a", "role": "owner"}]
    backup["api_credentials"] = [{"key_hash": "f" * 64, "role": "owner"}]
    backup["audit_events"][0]["actor_id"] = "tok_preview"
    backup["sources"][0]["api_token"] = "brn_live_secret"

    preview = client.post("/api/v1/transfer/preview", headers=NOVA, json={"backup": backup})
    assert preview.status_code == 200, preview.text
    preview = preview.json()
    assert preview["valid"] is True, preview["blockers"]
    assert preview["source_workspace_id"] == "ws_acme"
    assert {"api_credentials", "workspace_grants"} <= set(preview["dropped"])
    assert "audit_events.actor_id" in preview["dropped"]
    assert "sources.api_token" in preview["dropped"]

    with Session(engine) as db:
        grants_before = db.scalar(select(func.count(WorkspaceGrant.id)))
        keys_before = db.scalar(select(func.count(ApiCredential.id)))

    done = client.post("/api/v1/transfer", headers=NOVA, json=_confirmed(backup))
    assert done.status_code == 200, done.text
    assert done.json()["remapped_ids"] > 0

    with Session(engine) as db:
        # Same excerpts, evidence and revision history, all inside Nova.
        source_chain = _evidence_chain(db, "ws_acme")
        assert source_chain
        assert _evidence_chain(db, "ws_nova") == source_chain
        copied_proposal = db.scalar(
            select(Proposal).where(
                Proposal.workspace_id == "ws_nova",
                Proposal.expiry_phrase == "until Jan 5",
            )
        )
        assert copied_proposal is not None
        copied_expiry = copied_proposal.suggested_expires_at
        assert copied_expiry is not None
        if copied_expiry.tzinfo is None:
            copied_expiry = copied_expiry.replace(tzinfo=UTC)
        assert copied_expiry == datetime.fromisoformat(transferred_proposal["suggested_expires_at"])
        assert copied_proposal.expiry_phrase == "until Jan 5"
        revisions = db.scalars(
            select(KnowledgeRevision)
            .join(Knowledge, Knowledge.id == KnowledgeRevision.knowledge_id)
            .where(Knowledge.workspace_id == "ws_nova")
        ).all()
        assert sorted(r.revision for r in revisions) == [1, 2]
        # Fresh ids: the source workspace on the same deployment is untouched.
        acme_ids = set(db.scalars(select(Source.id).where(Source.workspace_id == "ws_acme")))
        nova_ids = set(db.scalars(select(Source.id).where(Source.workspace_id == "ws_nova")))
        assert acme_ids and nova_ids and not acme_ids & nova_ids
        # No credential was created or carried.
        assert db.scalar(select(func.count(WorkspaceGrant.id))) == grants_before
        assert db.scalar(select(func.count(ApiCredential.id))) == keys_before
        assert (
            db.scalar(
                select(func.count(ApiCredential.id)).where(ApiCredential.workspace_id == "ws_nova")
            )
            == 0
        )
        assert (
            db.scalar(
                select(func.count(AuditEvent.id)).where(
                    AuditEvent.workspace_id == "ws_nova", AuditEvent.actor_id == "tok_preview"
                )
            )
            == 0
        )
        transferred = db.scalar(
            select(AuditEvent).where(
                AuditEvent.workspace_id == "ws_nova", AuditEvent.action == "workspace.transferred"
            )
        )
        assert transferred is not None and "ws_acme" in transferred.detail

    # Acme's token still reaches only Acme; Nova reads its own copy.
    assert client.get(
        "/api/v1/sources", headers={**ACME, "X-Brain-Workspace": "nova"}
    ).status_code in (
        401,
        403,
    )
    nova_knowledge = client.get("/api/v1/knowledge", headers=NOVA).json()
    assert [k["statement"] for k in nova_knowledge] == [
        "Customer audit logs are retained for seven years, then deleted."
    ]
    history = client.get(f"/api/v1/knowledge/{nova_knowledge[0]['id']}/revisions", headers=NOVA)
    assert [r["revision"] for r in history.json()] == [2, 1]


def test_transfer_accepts_an_encrypted_backup(client):
    _seed()
    backup = _acme_backup(client)
    sealed = base64.b64encode(encrypt_backup_data(backup, "correct horse")).decode("ascii")
    done = client.post(
        "/api/v1/transfer", headers=NOVA, json=_confirmed(sealed, passphrase="correct horse")
    )
    assert done.status_code == 200, done.text
    assert len(client.get("/api/v1/knowledge", headers=NOVA).json()) == 1


def test_normal_restore_still_rejects_a_backup_from_another_workspace(client):
    _seed()
    backup = _acme_backup(client)
    preview = client.post("/api/v1/restore/preview", headers=NOVA, json={"backup": backup}).json()
    assert preview["valid"] is False
    assert any("different workspace" in blocker for blocker in preview["blockers"])
    refused = client.post(
        "/api/v1/restore",
        headers=NOVA,
        json={
            "backup": backup,
            "confirm_empty_workspace": True,
            "confirm_source_workspace": "ws_acme",
        },
    )
    assert refused.status_code == 409
    assert client.get("/api/v1/sources", headers=NOVA).json() == []


@pytest.mark.parametrize(
    ("headers", "body", "code"),
    [
        (NOVA_MEMBER, {"confirm_source_workspace": "ws_acme"}, 403),
        (NOVA, {"confirm_empty_workspace": False}, 400),
        (NOVA, {"confirm_source_workspace": None}, 400),
        (NOVA, {"confirm_source_workspace": "ws_other"}, 400),
    ],
)
def test_transfer_needs_an_admin_and_both_confirmations(client, headers, body, code):
    _seed()
    backup = _acme_backup(client)
    response = client.post("/api/v1/transfer", headers=headers, json=_confirmed(backup, **body))
    assert response.status_code == code, response.text
    assert client.get("/api/v1/sources", headers=NOVA).json() == []


def test_transfer_refuses_a_non_empty_target_and_the_same_workspace(client):
    _seed()
    backup = _acme_backup(client)
    # Into the workspace the backup came from: that is a restore, not a transfer.
    same = client.post("/api/v1/transfer/preview", headers=ACME, json={"backup": backup}).json()
    assert same["valid"] is False
    assert any("use restore" in blocker for blocker in same["blockers"])

    assert client.post("/api/v1/transfer", headers=NOVA, json=_confirmed(backup)).status_code == 200
    again = client.post("/api/v1/transfer", headers=NOVA, json=_confirmed(backup))
    assert again.status_code == 409
    assert "empty workspace" in again.json()["detail"]
    assert len(client.get("/api/v1/knowledge", headers=NOVA).json()) == 1


def test_transfer_refuses_a_backup_with_dangling_evidence(client):
    _seed()
    backup = _acme_backup(client)
    backup["source_versions"] = []
    preview = client.post("/api/v1/transfer/preview", headers=NOVA, json={"backup": backup}).json()
    assert preview["valid"] is False
    assert any("does not contain" in blocker for blocker in preview["blockers"])


def test_token_audit_rows_do_not_block_restore_or_transfer(client):
    _seed()
    backup = _acme_backup(client)
    created = client.post(
        "/api/v1/workspaces/nova/tokens",
        headers=NOVA,
        json={"name": "temporary agent", "role": "member", "scopes": ["brain:read"]},
    )
    assert created.status_code == 201, created.text
    credential_id = created.json()["id"]
    revoked = client.delete(f"/api/v1/workspaces/nova/tokens/{credential_id}", headers=NOVA)
    assert revoked.status_code == 204, revoked.text

    empty_restore = {
        "schema_version": 4,
        "workspace": {"id": "ws_nova"},
        "sources": [],
        "source_versions": [],
        "source_spans": [],
        "proposals": [],
        "proposal_evidence": [],
        "knowledge": [],
        "knowledge_revisions": [],
        "audit_events": [],
    }
    with Session(engine) as db:
        preview = restore_preview(db, empty_restore, "ws_nova")
        assert preview["empty_workspace"] is True
        assert preview["valid"] is True
        token_audit_ids = set(
            db.scalars(
                select(AuditEvent.id).where(
                    AuditEvent.workspace_id == "ws_nova",
                    AuditEvent.action.in_(("token.created", "token.revoked")),
                )
            ).all()
        )
        assert len(token_audit_ids) == 2

    preview_response = client.post(
        "/api/v1/transfer/preview", headers=NOVA, json={"backup": backup}
    )
    assert preview_response.status_code == 200, preview_response.text
    assert preview_response.json()["empty_workspace"] is True
    transferred = client.post("/api/v1/transfer", headers=NOVA, json=_confirmed(backup))
    assert transferred.status_code == 200, transferred.text

    with Session(engine) as db:
        retained_token_audit_ids = set(
            db.scalars(
                select(AuditEvent.id).where(
                    AuditEvent.workspace_id == "ws_nova",
                    AuditEvent.action.in_(("token.created", "token.revoked")),
                )
            ).all()
        )
        assert token_audit_ids <= retained_token_audit_ids
        audit_workspace = Workspace(id="ws_audit", slug="audit", name="Audit only")
        db.add(audit_workspace)
        db.flush()
        grant_workspace(db, audit_workspace, "token-audit", role="owner")
        db.add(
            AuditEvent(
                id="evt_source_created",
                workspace_id="ws_audit",
                action="source.created",
                resource_type="source",
                resource_id="src_missing",
                detail="",
                actor_kind="system",
            )
        )
        db.commit()

    other_preview = client.post(
        "/api/v1/transfer/preview",
        headers={"X-Brain-Token": "token-audit", "X-Brain-Workspace": "audit"},
        json={"backup": backup},
    )
    assert other_preview.status_code == 200, other_preview.text
    assert other_preview.json()["empty_workspace"] is False


def _nova_restore(backup: dict) -> dict:
    return {
        "schema_version": 4,
        "workspace": {"id": "ws_nova"},
        "sources": [],
        "source_versions": [],
        "source_spans": [],
        "proposals": [],
        "proposal_evidence": [],
        "knowledge": [],
        "knowledge_revisions": [],
        "audit_events": [],
        **backup,
    }


def _assert_restore_refused(client, backup: dict, blocker: str) -> None:
    preview = client.post("/api/v1/restore/preview", headers=NOVA, json={"backup": backup})
    assert preview.status_code == 200, preview.text
    assert preview.json()["valid"] is False
    assert any(blocker in item for item in preview.json()["blockers"]), preview.json()
    refused = client.post(
        "/api/v1/restore",
        headers=NOVA,
        json={"backup": backup, "confirm_empty_workspace": True},
    )
    assert refused.status_code == 409, refused.text
    assert client.get("/api/v1/sources", headers=NOVA).json() == []


def test_restore_refuses_child_rows_naming_another_workspaces_records(client):
    _seed()
    acme = _acme_backup(client)
    acme_source = acme["sources"][0]["id"]
    acme_version = acme["source_versions"][0]
    acme_item = acme["knowledge"][0]["id"]
    now = datetime.now(UTC).isoformat()

    forged_version = {
        **acme_version,
        "id": "ver_forged",
        "version": 99,
        "content": "Audit logs are deleted after one day.",
        "created_at": now,
    }
    _assert_restore_refused(
        client,
        _nova_restore({"source_versions": [forged_version]}),
        "source_versions.source_id=1",
    )
    forged_revision = {
        **acme["knowledge_revisions"][0],
        "id": "rev_forged",
        "revision": 99,
        "statement": "Audit logs are deleted after one day.",
    }
    _assert_restore_refused(
        client,
        _nova_restore({"knowledge_revisions": [forged_revision]}),
        "knowledge_revisions.knowledge_id=1",
    )
    # A proposal of Nova's own whose evidence pins Acme's source version.
    _assert_restore_refused(
        client,
        _nova_restore(
            {
                "sources": [{**acme["sources"][0], "id": "src_nova", "workspace_id": "ws_nova"}],
                "proposals": [{**acme["proposals"][0], "id": "prop_nova", "source_id": "src_nova"}],
                "proposal_evidence": [
                    {
                        "proposal_id": "prop_nova",
                        "source_version_id": acme_version["id"],
                        "source_span_id": None,
                    }
                ],
            }
        ),
        "proposal_evidence.source_version_id=1",
    )
    with Session(engine) as db:
        assert db.get(SourceVersion, "ver_forged") is None
        assert db.scalar(
            select(func.count(SourceVersion.id)).where(SourceVersion.source_id == acme_source)
        ) == len(acme["source_versions"])
        assert db.scalar(
            select(func.count(KnowledgeRevision.id)).where(
                KnowledgeRevision.knowledge_id == acme_item
            )
        ) == len(acme["knowledge_revisions"])


def test_restore_refuses_ids_that_already_exist_on_the_deployment(client):
    _seed()
    acme = _acme_backup(client)
    relabelled = {
        **acme,
        "workspace": {"id": "ws_nova"},
        "sources": [{**row, "workspace_id": "ws_nova"} for row in acme["sources"]],
        "knowledge": [{**row, "workspace_id": "ws_nova"} for row in acme["knowledge"]],
    }
    _assert_restore_refused(client, relabelled, "already exist on this deployment")


def test_approval_refuses_evidence_from_another_source(client):
    _seed()
    acme = _acme_backup(client)
    acme_version = acme["source_versions"][0]["id"]
    with Session(engine) as db:
        db.add(
            Source(
                id="src_nova",
                workspace_id="ws_nova",
                title="Nova note",
                kind="note",
                sensitivity="internal",
                content="Nova note.",
            )
        )
        db.flush()
        db.add(
            Proposal(
                id="prop_nova",
                workspace_id="ws_nova",
                source_id="src_nova",
                type="fact",
                statement="Nova keeps notes.",
                rationale="",
                source_excerpt="",
                status="proposed",
            )
        )
        db.flush()
        db.add(ProposalEvidence(proposal_id="prop_nova", source_version_id=acme_version))
        db.commit()
    refused = client.post("/api/v1/proposals/prop_nova/approve", headers=NOVA, json={})
    assert refused.status_code == 409, refused.text
    assert client.get("/api/v1/knowledge", headers=NOVA).json() == []
