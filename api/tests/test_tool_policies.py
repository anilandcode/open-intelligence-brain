"""Workspace tool-policy administration and runtime evaluation."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import delete, select

from brain.access import WorkspaceAccess, ensure_default_workspace
from brain.database import SessionLocal
from brain.models import DEFAULT_WORKSPACE_ID, User, Workspace, WorkspaceMember, new_id
from brain.plugins.models import ToolCall, ToolPolicy
from brain.plugins.policies import check_policy
from brain.sessions import create_session

OWNER = {"X-Brain-Token": "test-token"}


def _human_session(role: str = "owner") -> tuple[str, dict[str, str]]:
    with SessionLocal() as db:
        workspace = db.get(Workspace, DEFAULT_WORKSPACE_ID)
        user = User(
            id=new_id("usr"),
            provider="test",
            provider_subject=new_id("subject"),
            display_name=f"Test {role}",
        )
        db.add(user)
        db.flush()
        db.add(
            WorkspaceMember(
                id=new_id("wm"),
                workspace_id=workspace.id,
                user_id=user.id,
                role=role,
            )
        )
        raw, _ = create_session(db, user)
        db.commit()
        return user.id, {"X-Brain-Session": raw}


def _access(db, role: str = "owner", *, credential_id: str | None = None) -> WorkspaceAccess:
    return WorkspaceAccess(
        workspace=ensure_default_workspace(db),
        principal=f"{role}-principal",
        role=role,
        actor_kind="user",
        actor_id=f"{role}-actor",
        credential_id=credential_id,
    )


def _resolved():
    return SimpleNamespace(
        manifest=SimpleNamespace(id="google"),
        spec=SimpleNamespace(name="GOOGLE_GMAIL_SEND_EMAIL", risk="external-send"),
    )


def _policy(db, *, effect="deny", domains=None, applies_to="all", pattern="GOOGLE_GMAIL_*"):
    row = ToolPolicy(
        id=new_id("tpl"),
        workspace_id=DEFAULT_WORKSPACE_ID,
        name="Mail rule",
        tool_pattern=pattern,
        effect=effect,
        recipient_domains=json.dumps(domains) if domains is not None else None,
        applies_to=applies_to,
        enabled=True,
        created_by="owner",
    )
    db.add(row)
    db.commit()
    return row


def test_tool_policy_api_is_person_admin_only_audited_and_validates_domains(client):
    _, owner_headers = _human_session()
    _, member_headers = _human_session("member")

    assert client.get("/api/v1/tool-policies", headers=OWNER).status_code == 403
    assert (
        client.post(
            "/api/v1/tool-policies",
            headers=OWNER,
            json={
                "name": "Block mail",
                "tool_pattern": "GOOGLE_GMAIL_*",
                "effect": "deny",
            },
        ).status_code
        == 403
    )
    assert client.get("/api/v1/tool-policies", headers=member_headers).status_code == 403

    invalid = client.post(
        "/api/v1/tool-policies",
        headers=owner_headers,
        json={
            "name": "Allowed recipients",
            "tool_pattern": "GOOGLE_GMAIL_*",
            "effect": "deny",
            "recipient_domains": ["Example.com"],
        },
    )
    assert invalid.status_code == 422

    created = client.post(
        "/api/v1/tool-policies",
        headers=owner_headers,
        json={
            "name": "Allowed recipients",
            "tool_pattern": "GOOGLE_GMAIL_*",
            "effect": "owner_admin_approval",
            "recipient_domains": ["example.com"],
            "applies_to": "agent_keys",
        },
    )
    assert created.status_code == 201, created.text
    assert created.json()["id"].startswith("tpl_")
    assert created.json()["recipient_domains"] == ["example.com"]

    listed = client.get("/api/v1/tool-policies", headers=owner_headers)
    assert listed.status_code == 200
    assert [row["id"] for row in listed.json()] == [created.json()["id"]]
    updated = client.patch(
        f"/api/v1/tool-policies/{created.json()['id']}",
        headers=owner_headers,
        json={"enabled": False, "recipient_domains": None},
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["enabled"] is False
    assert updated.json()["recipient_domains"] is None
    deleted = client.delete(
        f"/api/v1/tool-policies/{created.json()['id']}",
        headers=owner_headers,
    )
    assert deleted.status_code == 204


def test_discovery_hides_pattern_denies_and_notes_conditional_rules():
    with SessionLocal() as db:
        access = _access(db)
        _policy(db, effect="deny")
        result = check_policy(db, access, _resolved(), {}, "discover")
        assert result.hidden is True
        db.execute(delete(ToolPolicy))
        db.commit()

    with SessionLocal() as db:
        access = _access(db)
        _policy(db, effect="owner_admin_approval")
        result = check_policy(db, access, _resolved(), {}, "discover")
        assert result.hidden is False
        assert result.notes == ["Mail rule — Owner or admin approval required"]
        db.execute(delete(ToolPolicy))
        db.commit()

    with SessionLocal() as db:
        access = _access(db)
        _policy(db, domains=["example.com"])
        result = check_policy(db, access, _resolved(), {}, "discover")
        assert result.hidden is False
        assert "allowed domains example.com" in result.notes[0]


def test_recipient_rules_allow_listed_domains_and_log_blocked_arguments_redacted():
    with SessionLocal() as db:
        access = _access(db)
        _policy(db, domains=["example.com"])
        assert check_policy(
            db,
            access,
            _resolved(),
            {"to": ["person@example.com"]},
            "stage",
        ).matched

        with pytest.raises(HTTPException, match="blocked_by_policy"):
            check_policy(
                db,
                access,
                _resolved(),
                {"to": ["secret-address@outside.test"]},
                "stage",
            )
        row = db.scalars(select(ToolCall)).one()
        assert row.status == "blocked"
        assert json.loads(row.arg_names) == ["to"]
        assert "secret-address@outside.test" not in row.arg_names


def test_agent_key_only_rules_and_owner_admin_approval_are_rechecked():
    with SessionLocal() as db:
        member = _access(db, "member")
        _policy(db, applies_to="agent_keys")
        assert not check_policy(db, member, _resolved(), {}, "run").matched

        key_access = WorkspaceAccess(
            workspace=db.get(Workspace, DEFAULT_WORKSPACE_ID),
            principal="agent-key",
            role="member",
            actor_kind="token",
            actor_id="agent-key",
            credential_id="cred_agent",
        )
        with pytest.raises(HTTPException, match="blocked_by_policy"):
            check_policy(db, key_access, _resolved(), {}, "run")

    with SessionLocal() as db:
        member = _access(db, "member")
        _policy(db, effect="owner_admin_approval")
        with pytest.raises(HTTPException, match="owner_admin_approval_required"):
            check_policy(db, member, _resolved(), {}, "approve")
        owner = _access(db, "owner")
        assert check_policy(db, owner, _resolved(), {}, "approve").matched
