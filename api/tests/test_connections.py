"""Connections hub + staged action queue: the Open Brain side of the bridge.

The bridge is stubbed at the client seam so these tests pin Open Brain's own
contract: 503 when the bridge is not configured, credential-free connection
reads, exactly-once approval, 404 for foreign/unknown rows (never 403), and
the URN recorded on the executed row.
"""

from __future__ import annotations

from typing import Any

import pytest

from brain import connections_api
from brain.access import WorkspaceAccess, token_preview
from brain.models import Workspace


class FakeBridge:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def list_accounts(self, user_id: str) -> list[dict[str, Any]]:
        self.calls.append(("list", {"user_id": user_id}))
        return [
            {
                "connected_account_id": "cac_1",
                "toolkit_slug": "x",
                "alias": "personal-x",
                "provider_account_id": "x-user-1",
                "display_name": "anil",
                "status": "ACTIVE",
                "expires_at": None,
                "access_token": "REDACTED",
            }
        ]

    def start_link(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("link", kwargs))
        return {"authorization_url": "https://mock.example/authorize", "session_uri": "su_1"}

    def complete_auth(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("verify", kwargs))
        return {"connected_account_id": "cac_1", "status": "ACTIVE"}

    def rename_alias(self, account_id: str, alias: str) -> None:
        self.calls.append(("rename", {"account_id": account_id, "alias": alias}))

    def set_app_credentials(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("set_app_credentials", kwargs))
        return {
            "toolkit_slug": kwargs["toolkit_slug"],
            "client_id": kwargs["client_id"],
            "environment": kwargs.get("environment", "production"),
            "saved": True,
        }

    def call_tool(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("call_tool", kwargs))
        return {
            "jsonrpc": "2.0",
            "id": 1,
            "result": {
                "content": [{"type": "text", "text": '{"data": {"id": "urn:li:share:abc123"}}'}],
                "isError": False,
            },
        }


def _enable_posting(client, headers) -> None:  # type: ignore[no-untyped-def]
    for plugin_id in ("x", "linkedin"):
        response = client.patch(
            f"/api/v1/plugins/{plugin_id}",
            headers=headers,
            json={"enabled": True, "services": ["posts"]},
        )
        assert response.status_code == 200


@pytest.fixture
def key_headers(client, headers) -> dict[str, str]:  # type: ignore[no-untyped-def]
    # Bridge accounts belong to a hashed key or a person, never a legacy grant.
    minted = client.post(
        "/api/v1/workspaces/default/tokens", headers=headers, json={"role": "admin"}
    )
    assert minted.status_code == 201, minted.text
    return {"X-Brain-Token": minted.json()["principal"]}


def _use_fake(monkeypatch: Any) -> FakeBridge:
    fake = FakeBridge()
    monkeypatch.setattr(connections_api, "get_bridge", lambda: fake)
    return fake


def test_bridge_not_configured_is_503(client, headers, key_headers) -> None:  # type: ignore[no-untyped-def]
    # No BRAIN_MAB_* in the test environment: the surface stays offline.
    response = client.get("/api/v1/connections", headers=key_headers)
    assert response.status_code == 503
    assert response.json()["detail"] == "bridge_not_configured"


def test_connections_list_is_credential_free(client, headers, key_headers, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    fake = _use_fake(monkeypatch)
    response = client.get("/api/v1/connections", headers=key_headers)
    assert response.status_code == 200
    body = response.text
    assert "REDACTED" not in body or "credential_state" in body
    assert "access_token" not in body
    item = response.json()[0]
    assert item["alias"] == "personal-x"
    assert item["credential_state"] == "present"
    assert fake.calls[0][0] == "list"


def test_link_start_and_verify_redeem(client, headers, key_headers, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    fake = _use_fake(monkeypatch)
    response = client.post(
        "/api/v1/connections/link",
        headers=key_headers,
        json={"toolkit_slug": "x", "alias": "work-x"},
    )
    assert response.status_code == 200
    assert response.json()["session_uri"] == "su_1"
    link_call = fake.calls[0][1]
    assert link_call["alias"] == "work-x"
    assert link_call["user_id"].startswith(("user:", "token:"))

    response = client.post(
        "/api/v1/oauth/verify", headers=key_headers, json={"session_uri": "su_1"}
    )
    assert response.status_code == 200
    assert response.json() == {"connected_account_id": "cac_1", "status": "ACTIVE"}
    assert fake.calls[1][1]["session_uri"] == "su_1"


def test_staged_approval_executes_exactly_once(client, headers, key_headers, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    fake = _use_fake(monkeypatch)
    _enable_posting(client, headers)
    response = client.post(
        "/api/v1/staged-actions",
        headers=key_headers,
        json={
            "tool_name": "X_CREATE_POST",
            "account_alias": "personal-x",
            "payload": {"text": "hello"},
        },
    )
    assert response.status_code == 201
    action = response.json()
    assert action["status"] == "PENDING"

    response = client.post(f"/api/v1/staged-actions/{action['id']}/approve", headers=key_headers)
    assert response.status_code == 200
    executed = response.json()
    assert executed["status"] == "EXECUTED"
    assert executed["result_urn"] == "urn:li:share:abc123"

    # A second approve can never fire the post again.
    response = client.post(f"/api/v1/staged-actions/{action['id']}/approve", headers=key_headers)
    assert response.status_code == 409
    tool_calls = [c for c in fake.calls if c[0] == "call_tool"]
    assert len(tool_calls) == 1
    assert tool_calls[0][1]["arguments"]["account"] == "personal-x"


def test_reject_then_approve_conflicts(client, headers, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    _use_fake(monkeypatch)
    _enable_posting(client, headers)
    action = client.post(
        "/api/v1/staged-actions",
        headers=headers,
        json={
            "tool_name": "LINKEDIN_CREATE_POST",
            "account_alias": "personal-li",
            "payload": {"text": "hi"},
        },
    ).json()
    response = client.post(f"/api/v1/staged-actions/{action['id']}/reject", headers=headers)
    assert response.status_code == 200
    assert response.json()["status"] == "REJECTED"
    response = client.post(f"/api/v1/staged-actions/{action['id']}/approve", headers=headers)
    assert response.status_code == 409


def test_unknown_action_is_404_never_403(client, headers, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    _use_fake(monkeypatch)
    response = client.post("/api/v1/staged-actions/sta_missing/approve", headers=headers)
    assert response.status_code == 404


def test_shared_app_credentials_require_admin(client, headers, monkeypatch) -> None:
    fake = _use_fake(monkeypatch)
    member = client.post(
        "/api/v1/workspaces/default/tokens",
        headers=headers,
        json={"role": "member", "scopes": ["connectors:manage"]},
    )
    assert member.status_code == 201, member.text

    payload = {
        "toolkit_slug": "x",
        "client_id": "client",
        "client_secret": "secret",
        "environment": "production",
    }
    denied = client.put(
        "/api/v1/connections/app-credentials",
        headers={"X-Brain-Token": member.json()["principal"]},
        json=payload,
    )
    assert denied.status_code == 403
    assert fake.calls == []

    admin = client.post(
        "/api/v1/workspaces/default/tokens",
        headers=headers,
        json={"role": "admin"},
    )
    assert admin.status_code == 201, admin.text
    allowed = client.put(
        "/api/v1/connections/app-credentials",
        headers={"X-Brain-Token": admin.json()["principal"]},
        json=payload,
    )
    assert allowed.status_code != 403


def test_rename_connection_only_targets_callers_account(
    client, headers, key_headers, monkeypatch
) -> None:
    fake = _use_fake(monkeypatch)
    response = client.patch(
        "/api/v1/connections/cac_other",
        headers=key_headers,
        json={"alias": "renamed"},
    )

    assert response.status_code == 404
    assert response.json()["detail"] == "Connection not found"
    assert any(call[0] == "list" for call in fake.calls)
    assert not any(call[0] == "rename" for call in fake.calls)


def test_app_credentials_save_never_echoes_the_secret(client, headers, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    fake = _use_fake(monkeypatch)
    response = client.put(
        "/api/v1/connections/app-credentials",
        headers=headers,
        json={
            "toolkit_slug": "x",
            "client_id": "real-x-client",
            "client_secret": "shh-secret",
            "environment": "production",
            "scopes": "tweet.read tweet.write",
        },
    )
    assert response.status_code == 200
    assert "shh-secret" not in response.text
    call = fake.calls[-1]
    assert call[0] == "set_app_credentials"
    assert call[1]["client_id"] == "real-x-client"
    assert call[1]["environment"] == "production"
    assert call[1]["scopes"] == "tweet.read tweet.write"


def test_app_config_returns_the_broker_redirect_uri(client, headers) -> None:  # type: ignore[no-untyped-def]
    response = client.get("/api/v1/connections/app-config", headers=headers)
    assert response.status_code == 200
    assert response.json()["redirect_uri"].endswith("/oauth/callback")


def test_unknown_tool_is_not_staged(client, headers, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    _use_fake(monkeypatch)
    response = client.post(
        "/api/v1/staged-actions",
        headers=headers,
        json={"tool_name": "BRAIN_SEARCH", "account_alias": "personal-x", "payload": {}},
    )
    assert response.status_code == 400


def _key_access(workspace_id: str, credential_id: str) -> WorkspaceAccess:
    prefix = f"brn_live_{credential_id.removeprefix('key_')}"
    return WorkspaceAccess(
        workspace=Workspace(id=workspace_id, slug=workspace_id, name=workspace_id),
        principal=prefix,
        role="admin",
        actor_kind="token",
        actor_id=token_preview(prefix),
        credential_id=credential_id,
    )


def test_bridge_user_is_unique_per_workspace_and_key() -> None:
    globex = _key_access("ws_globex", "key_0123456789ab1f2e")
    mallory = _key_access("ws_mallory", "key_fedcba9876541f2e")
    # The display previews collide (same last 4 hex chars) ...
    assert globex.actor_id == mallory.actor_id
    # ... but the bridge identities never do.
    assert connections_api._bridge_user(globex) == "token:ws_globex:key_0123456789ab1f2e"
    assert connections_api._bridge_user(mallory) == "token:ws_mallory:key_fedcba9876541f2e"
    same_key_other_workspace = _key_access("ws_mallory", "key_0123456789ab1f2e")
    assert connections_api._bridge_user(same_key_other_workspace) != connections_api._bridge_user(
        globex
    )

    person = WorkspaceAccess(
        workspace=Workspace(id="ws_globex", slug="globex", name="Globex"),
        principal="usr_alice",
        role="member",
        actor_kind="user",
        actor_id="usr_alice",
    )
    assert connections_api._bridge_user(person) == "user:ws_globex:usr_alice"


def test_minted_keys_get_distinct_workspace_bound_bridge_users(
    client, headers, monkeypatch
) -> None:  # type: ignore[no-untyped-def]
    fake = _use_fake(monkeypatch)
    principals = []
    for _ in range(2):
        minted = client.post(
            "/api/v1/workspaces/default/tokens", headers=headers, json={"role": "admin"}
        )
        assert minted.status_code == 201, minted.text
        principals.append(minted.json()["principal"])
    for principal in principals:
        assert (
            client.get("/api/v1/connections", headers={"X-Brain-Token": principal}).status_code
            == 200
        )
    users = [call[1]["user_id"] for call in fake.calls if call[0] == "list"]
    assert len(set(users)) == 2
    assert all(user.startswith("token:") and ":key_" in user for user in users)
    assert not any("brn_live" in user for user in users)


def test_legacy_grant_cannot_reach_bridge_accounts(client, headers, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    fake = _use_fake(monkeypatch)
    assert client.get("/api/v1/connections", headers=headers).status_code == 403
    response = client.post(
        "/api/v1/connections/link", headers=headers, json={"toolkit_slug": "x", "alias": "work-x"}
    )
    assert response.status_code == 403
    assert response.json()["detail"] == "bridge_requires_api_key_or_session"
    assert fake.calls == []


def test_listing_connections_requires_connectors_manage(client, headers, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    fake = _use_fake(monkeypatch)
    reader = client.post(
        "/api/v1/workspaces/default/tokens",
        headers=headers,
        json={"role": "member", "scopes": ["brain:read"]},
    )
    assert reader.status_code == 201, reader.text
    response = client.get(
        "/api/v1/connections", headers={"X-Brain-Token": reader.json()["principal"]}
    )
    assert response.status_code == 403
    assert fake.calls == []


def _mint(client, headers, role: str, scopes: list[str] | None = None) -> dict[str, str]:  # type: ignore[no-untyped-def]
    body: dict[str, Any] = {"role": role}
    if scopes is not None:
        body["scopes"] = scopes
    minted = client.post("/api/v1/workspaces/default/tokens", headers=headers, json=body)
    assert minted.status_code == 201, minted.text
    return {"X-Brain-Token": minted.json()["principal"]}


def test_sources_write_key_cannot_list_staged_actions_or_connections(
    client, headers, key_headers, monkeypatch
) -> None:  # type: ignore[no-untyped-def]
    fake = _use_fake(monkeypatch)
    _enable_posting(client, headers)
    staged = client.post(
        "/api/v1/staged-actions",
        headers=key_headers,
        json={
            "tool_name": "X_CREATE_POST",
            "account_alias": "personal-x",
            "payload": {"text": "private deal details"},
        },
    )
    assert staged.status_code == 201, staged.text
    ingest = _mint(client, headers, "member", ["sources:write"])
    for path in ("/api/v1/staged-actions", "/api/v1/connections"):
        response = client.get(path, headers=ingest)
        assert response.status_code == 403, path
        assert "private deal details" not in response.text
    assert [call for call in fake.calls if call[0] == "list"] == []


def test_members_list_only_their_own_staged_actions(client, headers, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    _use_fake(monkeypatch)
    _enable_posting(client, headers)
    alice = _mint(client, headers, "member", ["reviews:write"])
    mallory = _mint(client, headers, "member", ["reviews:write"])

    def stage(who: dict[str, str], text: str) -> str:
        response = client.post(
            "/api/v1/staged-actions",
            headers=who,
            json={
                "tool_name": "X_CREATE_POST",
                "account_alias": "personal-x",
                "payload": {"text": text},
            },
        )
        assert response.status_code == 201, response.text
        return response.json()["id"]

    alice_id = stage(alice, "alice draft")
    mallory_id = stage(mallory, "mallory draft")

    seen = client.get("/api/v1/staged-actions", headers=mallory)
    assert seen.status_code == 200
    assert [row["id"] for row in seen.json()] == [mallory_id]
    assert "alice draft" not in seen.text

    everything = client.get("/api/v1/staged-actions", headers=headers)
    assert everything.status_code == 200
    assert {row["id"] for row in everything.json()} == {alice_id, mallory_id}
