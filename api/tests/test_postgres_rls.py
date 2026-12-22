from __future__ import annotations

from datetime import UTC, datetime

import pytest
from sqlalchemy import event, text

from brain.access import set_workspace_context
from brain.config import get_settings
from brain.database import SessionLocal, engine
from brain.migrate import apply_workspace_rls
from brain.models import Workspace, new_id
from brain.plugins.models import PluginConnection, PluginOAuthApp, ToolGrant, VaultEntry

pytestmark = pytest.mark.skipif(
    engine.dialect.name != "postgresql",
    reason="workspace row-level security requires PostgreSQL",
)


def _workspaces(db):
    now = datetime.now(UTC)
    workspace_a_id = new_id("ws")
    workspace_b_id = new_id("ws")
    workspace_a = Workspace(
        id=workspace_a_id,
        slug=f"rls-a-{workspace_a_id[-8:]}",
        name="RLS workspace A",
        created_at=now,
    )
    workspace_b = Workspace(
        id=workspace_b_id,
        slug=f"rls-b-{workspace_b_id[-8:]}",
        name="RLS workspace B",
        created_at=now,
    )
    db.add_all([workspace_a, workspace_b])
    db.flush()

    connections = [
        PluginConnection(
            id=new_id("con"),
            workspace_id=workspace.id,
            user_id=f"user:{workspace.id}",
            plugin_id="google",
            alias="rls",
            status="active",
            scopes="[]",
            account_label="",
        )
        for workspace in (workspace_a, workspace_b)
    ]
    db.add_all(connections)
    db.flush()
    grants = [
        ToolGrant(
            id=new_id("tgr"),
            workspace_id=workspace.id,
            credential_id=f"credential-{workspace.id}",
            connection_id=connection.id,
            tool_name="GOOGLE_GMAIL_SEARCH",
            granted_by="test",
        )
        for workspace, connection in zip((workspace_a, workspace_b), connections, strict=True)
    ]
    entries = [
        VaultEntry(
            connection_id=connection.id,
            workspace_id=workspace.id,
            user_id=connection.user_id,
            ciphertext="sealed",
            key_id="test-key",
            format=2,
        )
        for workspace, connection in zip((workspace_a, workspace_b), connections, strict=True)
    ]
    oauth_apps = [
        PluginOAuthApp(
            id=new_id("poa"),
            workspace_id=workspace.id,
            plugin_id="google",
            client_id=f"rls-client-{workspace.id}",
            secret_ciphertext="sealed",
        )
        for workspace in (workspace_a, workspace_b)
    ]
    db.add_all([*grants, *entries, *oauth_apps])
    db.commit()
    return workspace_a, workspace_b, grants[1], entries[1], oauth_apps[1]


def test_workspace_rls_blocks_cross_workspace_grant_and_vault_reads_and_updates(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "db_rls", True)
    assert "plugin_oauth_apps" in apply_workspace_rls()

    with SessionLocal() as db:
        workspace_a, _workspace_b, grant_b, entry_b, oauth_app_b = _workspaces(db)
        set_workspace_context(db, workspace_a.id)
        assert (
            db.execute(
                text("SELECT id FROM tool_grants WHERE id = :id"),
                {"id": grant_b.id},
            ).all()
            == []
        )
        assert (
            db.execute(
                text("UPDATE tool_grants SET tool_name = 'changed' WHERE id = :id"),
                {"id": grant_b.id},
            ).rowcount
            == 0
        )
        assert (
            db.execute(
                text("SELECT connection_id FROM vault_entries WHERE connection_id = :id"),
                {"id": entry_b.connection_id},
            ).all()
            == []
        )
        assert (
            db.execute(
                text("UPDATE vault_entries SET ciphertext = 'changed' WHERE connection_id = :id"),
                {"id": entry_b.connection_id},
            ).rowcount
            == 0
        )
        assert (
            db.execute(
                text("SELECT id FROM plugin_oauth_apps WHERE id = :id"),
                {"id": oauth_app_b.id},
            ).all()
            == []
        )
        assert (
            db.execute(
                text("UPDATE plugin_oauth_apps SET client_id = 'changed' WHERE id = :id"),
                {"id": oauth_app_b.id},
            ).rowcount
            == 0
        )
        db.commit()
        assert (
            db.execute(text("SELECT current_setting('brain.workspace_id', true)")).scalar()
            == workspace_a.id
        )


def test_unset_workspace_context_sees_both_workspaces(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "db_rls", True)
    apply_workspace_rls()
    with SessionLocal() as db:
        _workspaces(db)
    with SessionLocal() as db:
        assert db.execute(text("SELECT current_setting('brain.workspace_id', true)")).scalar() == ""
        assert db.execute(text("SELECT count(*) FROM tool_grants")).scalar() == 2
        assert db.execute(text("SELECT count(*) FROM vault_entries")).scalar() == 2
        assert db.execute(text("SELECT count(*) FROM plugin_oauth_apps")).scalar() == 2


def test_pooled_connection_resets_workspace_context_on_checkin(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "db_rls", True)
    apply_workspace_rls()

    checked_in = []

    def record_workspace_context(dbapi_connection, _connection_record):
        if dbapi_connection is None:
            return
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute("SELECT pg_backend_pid(), current_setting('brain.workspace_id', true)")
            checked_in.append(cursor.fetchone())
            dbapi_connection.commit()
        finally:
            cursor.close()

    event.listen(engine.pool, "checkin", record_workspace_context)
    try:
        with SessionLocal() as db:
            workspace_a, _workspace_b, _grant_b, _entry_b, _oauth_app_b = _workspaces(db)
            set_workspace_context(db, workspace_a.id)
            db.commit()
            backend_pid = db.execute(text("SELECT pg_backend_pid()")).scalar()
    finally:
        event.remove(engine.pool, "checkin", record_workspace_context)

    assert (backend_pid, "") in checked_in
