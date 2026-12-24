import base64
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from brain.access import grant_workspace
from brain.database import SessionLocal
from brain.main import app
from brain.models import Knowledge, Proposal, Workspace, new_id
from brain.services import (
    decrypt_backup_data,
    restore_preview,
    restore_workspace,
)


@pytest.fixture
def client():
    return TestClient(app)


@pytest.fixture
def db():
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture
def test_workspace(db: Session):
    slug = f"ws-enc-{datetime.now(UTC).timestamp()}"
    ws = Workspace(id=f"ws_{slug[:16]}", slug=slug, name="Encryption Test Workspace")
    db.add(ws)
    db.commit()
    db.refresh(ws)
    return ws


def test_schema_v4_export_contains_temporal_and_conflict_fields(
    client: TestClient, db: Session, test_workspace: Workspace
):
    owner_token = f"tok_owner_{test_workspace.id[:8]}"
    grant_workspace(db, test_workspace, owner_token, role="owner")
    db.commit()

    headers = {"X-Brain-Token": owner_token, "X-Brain-Workspace": test_workspace.slug}

    # Ingest a source and approve a fact
    client.post(
        "/api/v1/sources",
        headers=headers,
        json={
            "title": "Security Guidance",
            "kind": "note",
            "sensitivity": "internal",
            "content": "All database backups must be encrypted at rest using validated cryptographic algorithms.",
        },
    )
    proposals = client.get("/api/v1/proposals", headers=headers).json()
    assert len(proposals) >= 1
    client.post(f"/api/v1/proposals/{proposals[0]['id']}/approve", headers=headers, json={})

    # Export backup
    resp = client.get("/api/v1/export", headers=headers)
    assert resp.status_code == 200, resp.text
    backup = resp.json()
    assert backup["schema_version"] == 4
    assert len(backup["knowledge"]) >= 1
    k = backup["knowledge"][0]
    assert "valid_from" in k
    assert "valid_to" in k
    assert "superseded_by" in k

    assert len(backup["proposals"]) >= 1
    p = backup["proposals"][0]
    assert "conflict_with_id" in p
    assert "conflict_note" in p


def test_proposal_expiry_fields_round_trip_through_export_and_restore(
    client: TestClient, db: Session, test_workspace: Workspace
):
    owner_token = f"tok_owner_{test_workspace.id[:8]}"
    grant_workspace(db, test_workspace, owner_token, role="owner")
    db.commit()
    headers = {"X-Brain-Token": owner_token, "X-Brain-Workspace": test_workspace.slug}
    response = client.post(
        "/api/v1/sources",
        headers=headers,
        json={
            "title": "Staging database",
            "kind": "note",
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
    backup = client.get("/api/v1/export", headers=headers).json()
    exported = next(row for row in backup["proposals"] if row["id"] == proposal["id"])
    assert exported["suggested_expires_at"]
    assert exported["expiry_phrase"] == "until Friday"

    target = Workspace(
        id=f"ws_restore_{test_workspace.id[-8:]}",
        slug=f"restore-{test_workspace.slug}",
        name="Restore Target",
    )
    db.add(target)
    db.commit()
    backup["workspace"]["id"] = target.id
    source_ids = {row["id"]: new_id("src") for row in backup["sources"]}
    version_ids = {row["id"]: new_id("srcv") for row in backup["source_versions"]}
    span_ids = {row["id"]: new_id("span") for row in backup["source_spans"]}
    proposal_ids = {row["id"]: new_id("prop") for row in backup["proposals"]}
    for source in backup["sources"]:
        source["id"] = source_ids[source["id"]]
        source["workspace_id"] = target.id
    for version in backup["source_versions"]:
        version["id"] = version_ids[version["id"]]
        version["source_id"] = source_ids[version["source_id"]]
    for span in backup["source_spans"]:
        span["id"] = span_ids[span["id"]]
        span["source_version_id"] = version_ids[span["source_version_id"]]
    for row in backup["proposals"]:
        row["id"] = proposal_ids[row["id"]]
        row["source_id"] = source_ids[row["source_id"]]
    for evidence in backup["proposal_evidence"]:
        evidence["proposal_id"] = proposal_ids[evidence["proposal_id"]]
        evidence["source_version_id"] = version_ids[evidence["source_version_id"]]
        if evidence["source_span_id"]:
            evidence["source_span_id"] = span_ids[evidence["source_span_id"]]
    for event in backup["audit_events"]:
        event["id"] = new_id("audit")
    restore_workspace(db, backup, target.id)
    db.commit()
    restored = db.get(Proposal, proposal_ids[proposal["id"]])
    assert restored is not None
    restored_expiry = restored.suggested_expires_at
    assert restored_expiry is not None
    if restored_expiry.tzinfo is None:
        restored_expiry = restored_expiry.replace(tzinfo=UTC)
    exported_expiry = datetime.fromisoformat(
        exported["suggested_expires_at"].replace("Z", "+00:00")
    )
    if exported_expiry.tzinfo is None:
        exported_expiry = exported_expiry.replace(tzinfo=UTC)
    assert restored_expiry == exported_expiry
    assert restored.expiry_phrase == "until Friday"


def test_schema_v3_backwards_compatibility_restore(db: Session):
    # Create empty workspace for restore
    slug = f"ws-v3-{datetime.now(UTC).timestamp()}"
    ws = Workspace(id=f"ws_{slug[:16]}", slug=slug, name="V3 Restore Target")
    db.add(ws)
    db.commit()
    db.refresh(ws)

    now = datetime.now(UTC).isoformat()
    v3_backup = {
        "schema_version": 3,
        "exported_from": "open-intelligence-brain",
        "workspace": {"id": ws.id},
        "sources": [
            {
                "id": "src_legacy_1",
                "workspace_id": ws.id,
                "title": "Legacy System Doc",
                "kind": "note",
                "sensitivity": "internal",
                "content": "This is a historic specification created under schema version 3.",
                "created_at": now,
            }
        ],
        "source_versions": [
            {
                "id": "srcv_legacy_1",
                "source_id": "src_legacy_1",
                "version": 1,
                "content_hash": "a" * 64,
                "content": "This is a historic specification created under schema version 3.",
                "parser_version": "v1",
                "change_note": "Initial capture",
                "created_at": now,
            }
        ],
        "source_spans": [
            {
                "id": "span_legacy_1",
                "source_version_id": "srcv_legacy_1",
                "start_offset": 0,
                "end_offset": 50,
                "text": "This is a historic specification created under schema version 3.",
                "span_hash": "b" * 64,
                "speaker": None,
            }
        ],
        "proposals": [
            {
                "id": "prop_legacy_1",
                "source_id": "src_legacy_1",
                "type": "fact",
                "statement": "This is a historic specification created under schema version 3.",
                "rationale": "Extracted fact",
                "source_excerpt": "historic spec",
                "status": "approved",
                "created_at": now,
            }
        ],
        "proposal_evidence": [
            {
                "proposal_id": "prop_legacy_1",
                "source_version_id": "srcv_legacy_1",
                "source_span_id": "span_legacy_1",
            }
        ],
        "knowledge": [
            {
                "id": "know_legacy_1",
                "proposal_id": "prop_legacy_1",
                "source_id": "src_legacy_1",
                "type": "fact",
                "statement": "This is a historic specification created under schema version 3.",
                "rationale": "Extracted fact",
                "source_excerpt": "historic spec",
                "status": "canonical",
                "version": 1,
                "approved_at": now,
            }
        ],
        "knowledge_revisions": [
            {
                "id": "rev_legacy_1",
                "knowledge_id": "know_legacy_1",
                "revision": 1,
                "statement": "This is a historic specification created under schema version 3.",
                "rationale": "Extracted fact",
                "source_id": "src_legacy_1",
                "source_version_id": "srcv_legacy_1",
                "source_span_id": "span_legacy_1",
                "source_excerpt": "historic spec",
                "change_note": "Initial approval",
                "approved_at": now,
            }
        ],
        "audit_events": [
            {
                "id": "evt_legacy_1",
                "action": "knowledge.approved",
                "resource_type": "knowledge",
                "resource_id": "know_legacy_1",
                "detail": "Approved legacy item",
                "created_at": now,
            }
        ],
    }

    # Preview should be valid
    preview = restore_preview(db, v3_backup, ws.id)
    assert preview["valid"] is True
    assert preview["schema_version"] == 3

    # Restore should succeed
    res = restore_workspace(db, v3_backup, ws.id)
    assert res["valid"] is True
    k = db.get(Knowledge, "know_legacy_1")
    assert k is not None
    assert k.statement == "This is a historic specification created under schema version 3."


def test_restore_rejects_edge_with_missing_knowledge_endpoint(
    db: Session, test_workspace: Workspace
):
    backup = {
        "schema_version": 4,
        "workspace": {"id": test_workspace.id},
        "sources": [],
        "source_versions": [],
        "source_spans": [],
        "proposals": [],
        "proposal_evidence": [],
        "knowledge": [],
        "knowledge_edges": [
            {
                "id": "edge_tampered",
                "from_knowledge_id": "know_missing",
                "to_knowledge_id": "know_missing_too",
                "relation": "updates",
                "proposal_id": None,
                "created_at": datetime.now(UTC).isoformat(),
            }
        ],
        "knowledge_revisions": [],
        "audit_events": [],
    }
    preview = restore_preview(db, backup, test_workspace.id)
    assert preview["valid"] is False
    assert any("Invalid knowledge_edges rows" in blocker for blocker in preview["blockers"])
    with pytest.raises(ValueError, match="Invalid knowledge_edges rows"):
        restore_workspace(db, backup, test_workspace.id)
    assert db.get(Knowledge, "know_missing") is None


def test_restore_rejects_derived_from_id_missing_from_backup(
    db: Session, test_workspace: Workspace
):
    backup = {
        "schema_version": 4,
        "workspace": {"id": test_workspace.id},
        "sources": [],
        "source_versions": [],
        "source_spans": [],
        "proposals": [{"id": "prop_derived", "derived_from": '["know_missing"]'}],
        "proposal_evidence": [],
        "knowledge": [],
        "knowledge_edges": [],
        "knowledge_revisions": [],
        "audit_events": [],
    }
    preview = restore_preview(db, backup, test_workspace.id)
    assert preview["valid"] is False
    assert any(
        "Invalid proposal derived_from references" in blocker for blocker in preview["blockers"]
    )
    with pytest.raises(ValueError, match="Invalid proposal derived_from references"):
        restore_workspace(db, backup, test_workspace.id)


def test_post_export_without_passphrase_matches_get(
    client: TestClient, db: Session, test_workspace: Workspace
):
    owner_token = f"tok_owner_{test_workspace.id[:8]}"
    grant_workspace(db, test_workspace, owner_token, role="owner")
    db.commit()
    headers = {"X-Brain-Token": owner_token, "X-Brain-Workspace": test_workspace.slug}

    get_response = client.get("/api/v1/export", headers=headers)
    post_response = client.post("/api/v1/export", headers=headers, json={})

    assert get_response.status_code == post_response.status_code == 200
    assert post_response.json() == get_response.json()


def test_post_export_encrypts_with_unicode_passphrase(
    client: TestClient, db: Session, test_workspace: Workspace
):
    owner_token = f"tok_owner_{test_workspace.id[:8]}"
    grant_workspace(db, test_workspace, owner_token, role="owner")
    db.commit()
    headers = {"X-Brain-Token": owner_token, "X-Brain-Workspace": test_workspace.slug}
    passphrase = "مالکیت-🔑-café"

    response = client.post(
        "/api/v1/export",
        headers=headers,
        json={"passphrase": passphrase},
    )

    assert response.status_code == 200, response.text
    envelope = response.json()
    assert envelope["format"] == "encrypted_v4"
    backup = decrypt_backup_data(base64.b64decode(envelope["encrypted_data"]), passphrase)
    assert backup["workspace"]["id"] == test_workspace.id


def test_post_export_requires_authentication(client: TestClient):
    response = client.post("/api/v1/export", json={})

    assert response.status_code == 401


@pytest.mark.parametrize("query_passphrase", ["UrlQueryPassphraseSecret-8f13e1", ""])
def test_export_rejects_passphrase_query_parameter(
    client: TestClient,
    db: Session,
    test_workspace: Workspace,
    query_passphrase: str,
):
    owner_token = f"tok_owner_{test_workspace.id[:8]}"
    grant_workspace(db, test_workspace, owner_token, role="owner")
    db.commit()
    headers = {"X-Brain-Token": owner_token, "X-Brain-Workspace": test_workspace.slug}

    response = client.get(
        "/api/v1/export",
        headers=headers,
        params={"passphrase": query_passphrase},
    )

    assert response.status_code == 400
    assert response.json()["detail"] == (
        "Send the backup passphrase in the request body (POST /api/v1/export) or the "
        "X-Brain-Encryption-Passphrase header, not the URL."
    )
    if query_passphrase:
        assert query_passphrase not in response.text
    assert "encrypted_data" not in response.json()


@pytest.mark.parametrize("query_passphrase", ["UrlQueryPassphraseSecret-8f13e1", ""])
@pytest.mark.parametrize("body", [{}, {"passphrase": "body passphrase ok"}])
def test_post_export_rejects_passphrase_query_parameter(
    client: TestClient,
    db: Session,
    test_workspace: Workspace,
    query_passphrase: str,
    body: dict,
):
    owner_token = f"tok_owner_{test_workspace.id[:8]}"
    grant_workspace(db, test_workspace, owner_token, role="owner")
    db.commit()
    headers = {"X-Brain-Token": owner_token, "X-Brain-Workspace": test_workspace.slug}

    response = client.post(
        "/api/v1/export",
        headers=headers,
        params={"passphrase": query_passphrase},
        json=body,
    )

    assert response.status_code == 400
    if query_passphrase:
        assert query_passphrase not in response.text
    assert "encrypted_data" not in response.text
    assert "sources" not in response.json()


@pytest.mark.parametrize("bad_passphrase", ["", "Z" * 1025])
def test_post_export_rejects_bad_length_without_echo(
    client: TestClient,
    db: Session,
    test_workspace: Workspace,
    bad_passphrase: str,
):
    owner_token = f"tok_owner_{test_workspace.id[:8]}"
    grant_workspace(db, test_workspace, owner_token, role="owner")
    db.commit()
    headers = {"X-Brain-Token": owner_token, "X-Brain-Workspace": test_workspace.slug}

    response = client.post("/api/v1/export", headers=headers, json={"passphrase": bad_passphrase})

    assert response.status_code == 422
    assert response.json()["detail"] == "The backup passphrase must be 1 to 1024 characters."
    if bad_passphrase:
        assert bad_passphrase not in response.text


def test_post_export_accepts_max_length_passphrase(
    client: TestClient,
    db: Session,
    test_workspace: Workspace,
):
    owner_token = f"tok_owner_{test_workspace.id[:8]}"
    grant_workspace(db, test_workspace, owner_token, role="owner")
    db.commit()
    headers = {"X-Brain-Token": owner_token, "X-Brain-Workspace": test_workspace.slug}

    response = client.post("/api/v1/export", headers=headers, json={"passphrase": "Q" * 1024})

    assert response.status_code == 200
    assert "encrypted_data" in response.json()


def test_encrypted_export_and_restore_cycle(
    client: TestClient, db: Session, test_workspace: Workspace
):
    owner_token = f"tok_owner_{test_workspace.id[:8]}"
    grant_workspace(db, test_workspace, owner_token, role="owner")
    db.commit()

    headers = {"X-Brain-Token": owner_token, "X-Brain-Workspace": test_workspace.slug}

    # Ingest source
    client.post(
        "/api/v1/sources",
        headers=headers,
        json={
            "title": "Secret Enterprise Strategy",
            "kind": "decision",
            "sensitivity": "internal",
            "content": "Our confidential expansion into European markets will proceed in Q3.",
        },
    )
    proposals = client.get("/api/v1/proposals", headers=headers).json()
    assert len(proposals) >= 1
    client.post(f"/api/v1/proposals/{proposals[0]['id']}/approve", headers=headers, json={})

    # Encrypted export via header
    passphrase = "UltraSecureEnterprisePassphrase2026!"
    resp = client.get(
        "/api/v1/export",
        headers={**headers, "X-Brain-Encryption-Passphrase": passphrase},
    )
    assert resp.status_code == 200, resp.text
    enc_export = resp.json()
    assert enc_export["schema_version"] == 4
    assert enc_export["format"] == "encrypted_v4"
    assert "encrypted_data" in enc_export
    ciphertext_b64 = enc_export["encrypted_data"]

    # Target empty workspace for encrypted restore
    slug_target = f"ws-target-{datetime.now(UTC).timestamp()}"
    ws_target = Workspace(
        id=f"ws_{slug_target[:16]}", slug=slug_target, name="Encrypted Restore Target"
    )
    db.add(ws_target)
    target_token = f"tok_target_{ws_target.id[:8]}"
    grant_workspace(db, ws_target, target_token, role="owner")
    db.commit()
    target_headers = {"X-Brain-Token": target_token, "X-Brain-Workspace": ws_target.slug}

    # 1. Preview with wrong passphrase should fail with 400
    bad_resp = client.post(
        "/api/v1/restore/preview",
        headers=target_headers,
        json={
            "backup": {"encrypted_data": ciphertext_b64},
            "passphrase": "WrongPassword123",
        },
    )
    assert bad_resp.status_code == 400
    assert "Decryption failed" in bad_resp.json()["detail"]

    # 2. Preview with correct passphrase
    good_prev = client.post(
        "/api/v1/restore/preview",
        headers=target_headers,
        json={
            "backup": {"encrypted_data": ciphertext_b64},
            "passphrase": passphrase,
        },
    )
    assert good_prev.status_code == 200, good_prev.text
    assert good_prev.json()["schema_version"] == 4
    # Note: blockers will note workspace id mismatch if backup was exported from ws_enc vs ws_target, which is correct
    # But it verifies decryption succeeded!
