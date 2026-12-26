"""MCP OAuth tokens minted from a legacy workspace grant die with that grant."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import anyio
import pytest
from sqlalchemy import select

from brain.access import grant_workspace, token_preview
from brain.config import Settings
from brain.database import SessionLocal
from brain.deploy_guard import report_or_retire_stale_owner_grants
from brain.mcp_oauth import (
    SCOPE_DEFAULT,
    BrainTokenVerifier,
    McpOAuthTokenRow,
    _hash_secret,
)
from brain.migrate import backfill_mcp_oauth_grant_links
from brain.models import DEFAULT_WORKSPACE_ID, Workspace, WorkspaceGrant

REDIRECT = "http://127.0.0.1:9999/callback"
RESOURCE = "http://127.0.0.1:8000/mcp"
VERIFIER = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"
CHALLENGE = "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"
LEGACY = "legacy-grant-secret-0123456789"


def _add_grant(role: str = "owner", expires_at: datetime | None = None) -> str:
    with SessionLocal() as db:
        grant = grant_workspace(
            db, db.get(Workspace, DEFAULT_WORKSPACE_ID), LEGACY, role=role, expires_at=expires_at
        )
        db.commit()
        return grant.id


def _connect(client, brain_token: str) -> tuple[str, dict]:
    reg = client.post(
        "/register",
        json={
            "client_name": "legacy-client",
            "redirect_uris": [REDIRECT],
            "token_endpoint_auth_method": "none",
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
        },
    )
    client_id = reg.json()["client_id"]
    auth = client.get(
        "/authorize",
        params={
            "client_id": client_id,
            "response_type": "code",
            "code_challenge": CHALLENGE,
            "code_challenge_method": "S256",
            "redirect_uri": REDIRECT,
            "state": "s",
            "scope": SCOPE_DEFAULT,
            "resource": RESOURCE,
        },
        follow_redirects=False,
    )
    rid = auth.headers["location"].split("rid=")[1].split("&")[0]
    consent = client.post(
        "/mcp/consent", data={"rid": rid, "token": brain_token}, follow_redirects=False
    )
    assert consent.status_code in (302, 307), consent.text
    code = consent.headers["location"].split("code=")[1].split("&")[0]
    tokens = client.post(
        "/token",
        data={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": REDIRECT,
            "client_id": client_id,
            "code_verifier": VERIFIER,
            "resource": RESOURCE,
        },
    )
    assert tokens.status_code == 200, tokens.text
    return client_id, tokens.json()


def _verify(access_token: str):
    return anyio.run(BrainTokenVerifier(resource_url=RESOURCE).verify_token, access_token)


def _refresh(client, client_id: str, refresh_token: str):
    return client.post(
        "/token",
        data={
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "client_id": client_id,
        },
    )


def _oauth_rows() -> list[McpOAuthTokenRow]:
    with SessionLocal() as db:
        return list(db.scalars(select(McpOAuthTokenRow)).all())


def test_live_legacy_grant_keeps_working_and_refreshing(client):
    grant_id = _add_grant()
    client_id, tokens = _connect(client, LEGACY)
    assert [row.grant_id for row in _oauth_rows()] == [grant_id]
    assert _verify(tokens["access_token"]).claims["role"] == "owner"

    refreshed = _refresh(client, client_id, tokens["refresh_token"])
    assert refreshed.status_code == 200, refreshed.text
    assert _verify(refreshed.json()["access_token"]) is not None
    assert _verify(tokens["access_token"]) is None  # rotated out


def test_revoking_the_grant_kills_access_and_refresh(client, headers):
    grant_id = _add_grant()
    client_id, tokens = _connect(client, LEGACY)

    revoked = client.delete(f"/api/v1/workspaces/default/tokens/{grant_id}", headers=headers)
    assert revoked.status_code == 204, revoked.text

    assert _oauth_rows() == []
    assert _verify(tokens["access_token"]) is None
    assert _refresh(client, client_id, tokens["refresh_token"]).status_code == 400


def test_deleted_grant_is_refused_even_if_rows_remain(client):
    grant_id = _add_grant()
    client_id, tokens = _connect(client, LEGACY)
    with SessionLocal() as db:
        db.delete(db.get(WorkspaceGrant, grant_id))
        db.commit()

    assert len(_oauth_rows()) == 1
    assert _verify(tokens["access_token"]) is None
    assert _refresh(client, client_id, tokens["refresh_token"]).status_code == 400


def test_expired_grant_is_refused(client):
    _add_grant()
    client_id, tokens = _connect(client, LEGACY)
    _add_grant(expires_at=datetime.now(UTC) - timedelta(minutes=1))

    assert _verify(tokens["access_token"]) is None
    assert _refresh(client, client_id, tokens["refresh_token"]).status_code == 400


def test_demoted_grant_is_refused(client):
    _add_grant(role="owner")
    client_id, tokens = _connect(client, LEGACY)
    _add_grant(role="member")

    assert _verify(tokens["access_token"]) is None
    assert _refresh(client, client_id, tokens["refresh_token"]).status_code == 400


def test_owner_token_rotation_retires_oauth_rows(client):
    _connect(client, "test-token")
    assert len(_oauth_rows()) == 1
    with SessionLocal() as db:
        removed = report_or_retire_stale_owner_grants(
            db, Settings(owner_token="rotated-owner-token", retire_legacy_owner_grants=True)
        )
        db.commit()
    assert removed == 1
    assert _oauth_rows() == []


@pytest.fixture
def unlinked_owner_token(client):
    """A token row as minted before grant tracking: no credential, no grant."""
    client_id, tokens = _connect(client, "test-token")
    with SessionLocal() as db:
        row = db.get(McpOAuthTokenRow, _hash_secret(tokens["access_token"]))
        row.grant_id = None
        db.commit()
    return client_id, tokens


def test_unlinked_rows_are_refused(client, unlinked_owner_token):
    client_id, tokens = unlinked_owner_token
    assert _verify(tokens["access_token"]) is None
    assert _refresh(client, client_id, tokens["refresh_token"]).status_code == 400


def test_backfill_links_unlinked_rows_to_their_live_grant(client, unlinked_owner_token):
    _, tokens = unlinked_owner_token
    assert backfill_mcp_oauth_grant_links() == 1
    with SessionLocal() as db:
        owner = db.scalar(select(WorkspaceGrant).where(WorkspaceGrant.principal == "test-token"))
        row = db.get(McpOAuthTokenRow, _hash_secret(tokens["access_token"]))
        assert row.grant_id == owner.id
        assert row.principal_preview == token_preview("test-token")
    assert _verify(tokens["access_token"]) is not None


def test_backfill_leaves_rows_of_a_vanished_grant_unlinked(client, unlinked_owner_token):
    _, tokens = unlinked_owner_token
    with SessionLocal() as db:
        for grant in db.scalars(select(WorkspaceGrant)).all():
            db.delete(grant)
        db.commit()
    assert backfill_mcp_oauth_grant_links() == 0
    assert _verify(tokens["access_token"]) is None
