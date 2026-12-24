from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session

import brain.migrate as migrate
from brain.access import ReadScope, WorkspaceAccess, grant_workspace
from brain.credentials import create_api_credential
from brain.database import SessionLocal
from brain.main import app
from brain.mcp_server import _capture_result
from brain.migrate import add_capture_approval_mode_schema
from brain.models import Proposal, Workspace, new_id
from brain.schemas import SourceCreate, WorkspacePolicyUpdate
from brain.services import (
    create_source_with_proposals,
    get_or_create_workspace_policy,
    update_workspace_policy,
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
    slug = f"capture-mode-{datetime.now(UTC).timestamp()}"
    workspace = Workspace(id=new_id("ws"), slug=slug, name="Capture Mode Test")
    db.add(workspace)
    db.commit()
    db.refresh(workspace)
    return workspace


@pytest.mark.parametrize(
    ("mode", "actor_kind", "sensitivity", "approved"),
    [
        (mode, actor_kind, sensitivity, approved)
        for mode in ("always_review", "by_sensitivity", "trusted_keys", "auto_approve_all")
        for actor_kind in ("human", "trusted_key", "untrusted_key")
        for sensitivity in ("internal", "private")
        for approved in (
            (
                mode == "by_sensitivity"
                and sensitivity == "internal"
                or mode == "trusted_keys"
                and actor_kind == "trusted_key"
                or mode == "auto_approve_all"
                and sensitivity == "internal"
            ),
        )
    ],
)
def test_capture_approval_modes_gate_each_actor_and_sensitivity(
    db: Session,
    test_workspace: Workspace,
    mode: str,
    actor_kind: str,
    sensitivity: str,
    approved: bool,
):
    policy = update_workspace_policy(
        db,
        test_workspace.id,
        WorkspacePolicyUpdate(
            capture_approval_mode=mode,
            auto_approve_types="belief,lesson,fact,decision",
            auto_approve_max_sensitivity="internal",
            require_clean_critic=False,
            require_zero_conflicts=False,
        ),
    )
    assert policy.auto_approve_enabled is (mode != "always_review")

    credential_id = None
    if actor_kind != "human":
        _, credential = create_api_credential(
            db,
            test_workspace,
            role="admin",
            scopes=["sources:write"],
        )
        credential.trusted = actor_kind == "trusted_key"
        db.commit()
        credential_id = credential.id

    actor = WorkspaceAccess(
        workspace=test_workspace,
        principal=f"capture-{actor_kind}",
        role="owner" if actor_kind == "human" else "admin",
        actor_kind="user" if actor_kind == "human" else "token",
        credential_id=credential_id,
    )
    source = create_source_with_proposals(
        db,
        SourceCreate(
            title=f"{mode} {actor_kind} {sensitivity}",
            kind="note",
            sensitivity=sensitivity,
            content="We believe test automation is essential for reliable distributed production deployments.",
        ),
        test_workspace.id,
        actor=actor,
    )
    proposals = db.scalars(select(Proposal).where(Proposal.source_id == source.id)).all()
    assert proposals
    approved_count = sum(proposal.status == "approved" for proposal in proposals)
    assert approved_count == (len(proposals) if approved else 0)

    result = _capture_result(db, source, ReadScope(test_workspace.id, "owner"))
    assert result.approved_count == approved_count
    assert result.status == ("approved" if approved else "awaiting_review")
    restricted_result = _capture_result(
        db, source, ReadScope(test_workspace.id, "member", "public")
    )
    assert restricted_result.knowledge_ids == []


def test_by_sensitivity_ignores_configured_ceiling(db: Session, test_workspace: Workspace):
    update_workspace_policy(
        db,
        test_workspace.id,
        WorkspacePolicyUpdate(
            capture_approval_mode="by_sensitivity",
            auto_approve_types="belief,lesson,fact,decision",
            auto_approve_max_sensitivity="public",
            require_clean_critic=False,
            require_zero_conflicts=False,
        ),
    )
    source = create_source_with_proposals(
        db,
        SourceCreate(
            title="Internal sensitivity mode",
            kind="note",
            sensitivity="internal",
            content="We believe test automation is essential for reliable distributed production deployments.",
        ),
        test_workspace.id,
        actor=WorkspaceAccess(
            workspace=test_workspace,
            principal="human",
            role="owner",
            actor_kind="user",
        ),
    )
    proposals = db.scalars(select(Proposal).where(Proposal.source_id == source.id)).all()
    assert proposals
    assert all(proposal.status == "approved" for proposal in proposals)


def test_new_workspace_policy_and_api_credentials_default_safely(
    db: Session, test_workspace: Workspace
):
    policy = get_or_create_workspace_policy(db, test_workspace.id)
    assert policy.capture_approval_mode == "always_review"
    assert policy.auto_approve_enabled is False

    _, credential = create_api_credential(db, test_workspace, role="member")
    db.flush()
    assert credential.trusted is False


def test_api_keys_and_members_cannot_change_capture_mode_or_key_trust(
    db: Session,
    client: TestClient,
    test_workspace: Workspace,
):
    admin_raw, _ = create_api_credential(db, test_workspace, role="admin", scopes=["admin"])
    _, target_credential = create_api_credential(
        db, test_workspace, role="member", scopes=["sources:write"]
    )
    member_token = new_id("member")
    grant_workspace(db, test_workspace, member_token, role="member")
    db.commit()

    admin_headers = {
        "X-Brain-Token": admin_raw,
        "X-Brain-Workspace": test_workspace.slug,
    }
    member_headers = {
        "X-Brain-Token": member_token,
        "X-Brain-Workspace": test_workspace.slug,
    }
    mode_url = f"/api/v1/workspaces/{test_workspace.slug}/policy"
    trust_url = f"/api/v1/workspaces/{test_workspace.slug}/tokens/{target_credential.id}/trust"

    assert (
        client.put(
            mode_url, headers=admin_headers, json={"capture_approval_mode": "trusted_keys"}
        ).status_code
        == 403
    )
    assert client.patch(trust_url, headers=admin_headers, json={"trusted": True}).status_code == 403
    assert (
        client.put(
            mode_url, headers=member_headers, json={"capture_approval_mode": "by_sensitivity"}
        ).status_code
        == 403
    )
    assert (
        client.patch(trust_url, headers=member_headers, json={"trusted": True}).status_code == 403
    )

    db.refresh(target_credential)
    assert target_credential.trusted is False


def test_capture_approval_migration_backfills_idempotently(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'legacy-capture-policy.db'}")
    with engine.begin() as connection:
        connection.execute(
            text(
                "CREATE TABLE workspace_policies ("
                "id VARCHAR(32) PRIMARY KEY, auto_approve_enabled BOOLEAN NOT NULL)"
            )
        )
        connection.execute(
            text(
                "INSERT INTO workspace_policies (id, auto_approve_enabled) "
                "VALUES ('enabled', true), ('disabled', false)"
            )
        )
        connection.execute(text("CREATE TABLE api_credentials (id VARCHAR(32) PRIMARY KEY)"))
        connection.execute(text("INSERT INTO api_credentials (id) VALUES ('key-1')"))

    monkeypatch.setattr(migrate, "engine", engine)
    assert add_capture_approval_mode_schema() == [
        "workspace_policies.capture_approval_mode",
        "api_credentials.trusted",
    ]
    with engine.connect() as connection:
        modes = dict(
            connection.execute(
                text("SELECT id, capture_approval_mode FROM workspace_policies")
            ).all()
        )
        trusted = connection.scalar(text("SELECT trusted FROM api_credentials WHERE id='key-1'"))
    assert modes == {"enabled": "auto_approve_all", "disabled": "always_review"}
    assert trusted in (False, 0)

    assert add_capture_approval_mode_schema() == []
    with engine.connect() as connection:
        assert (
            dict(
                connection.execute(
                    text("SELECT id, capture_approval_mode FROM workspace_policies")
                ).all()
            )
            == modes
        )
    engine.dispose()
