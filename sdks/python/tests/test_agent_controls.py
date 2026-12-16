from __future__ import annotations

import pytest
from openbrain.cli import build_parser, cmd_agents_create
from openbrain.client import Brain, BrainError


def test_agent_control_methods_use_expected_routes_and_payloads(monkeypatch):
    client = Brain(base_url="https://brain.example", api_key="owner")
    calls = []

    def request(method, path, data=None, params=None, headers=None):
        calls.append((method, path, data, params, headers))
        if path == "/api/v1/workspaces":
            return [{"id": "workspace-id", "slug": "research-team"}]
        return {"principal": "one-time-key"} if method == "POST" else []

    monkeypatch.setattr(client, "_request", request)

    created = client.create_token(
        "Research agent",
        scopes=["brain:read"],
        max_sensitivity="public",
        expires_in_hours=24,
    )
    assert created["principal"] == "one-time-key"
    assert calls[-2:] == [
        ("GET", "/api/v1/workspaces", None, None, None),
        (
            "POST",
            "/api/v1/workspaces/research-team/tokens",
            {
                "name": "Research agent",
                "role": "member",
                "scopes": ["brain:read"],
                "max_sensitivity": "public",
                "expires_in_hours": 24,
            },
            None,
            None,
        ),
    ]
    client.list_tokens()
    assert calls[-2][:2] == ("GET", "/api/v1/workspaces")
    assert calls[-1][:2] == ("GET", "/api/v1/workspaces/research-team/tokens")
    client.revoke_token("credential/one")
    assert calls[-2][:2] == ("GET", "/api/v1/workspaces")
    assert calls[-1][:2] == (
        "DELETE",
        "/api/v1/workspaces/research-team/tokens/credential%2Fone",
    )
    client.agent_activity(actor="agent-preview", limit=25)
    assert calls[-1][:4] == (
        "GET",
        "/api/v1/agents/activity",
        None,
        {"actor": "agent-preview", "limit": 25},
    )


def test_agent_token_routes_resolve_configured_workspace_id(monkeypatch):
    client = Brain(workspace_id="workspace-id")
    calls = []

    def request(method, path, data=None, params=None, headers=None):
        calls.append((method, path))
        if path == "/api/v1/workspaces":
            return [{"id": "workspace-id", "slug": "research-team"}]
        return []

    monkeypatch.setattr(client, "_request", request)
    client.list_tokens()
    assert calls == [
        ("GET", "/api/v1/workspaces"),
        ("GET", "/api/v1/workspaces/research-team/tokens"),
    ]


def test_agent_token_operations_require_workspace_when_access_is_ambiguous(monkeypatch):
    client = Brain()

    def request(method, path, data=None, params=None, headers=None):
        if path == "/api/v1/workspaces":
            raise BrainError(
                "HTTP 401: This Brain token reaches several workspaces; send the X-Brain-Workspace header",
                status_code=401,
            )
        raise AssertionError("token route must not run without a workspace selector")

    monkeypatch.setattr(client, "_request", request)
    with pytest.raises(BrainError, match="--workspace"):
        client.list_tokens()


def test_agent_token_operations_request_workspace_when_none_is_reachable(monkeypatch):
    client = Brain()
    monkeypatch.setattr(client, "_request", lambda *args, **kwargs: [])
    with pytest.raises(BrainError, match="--workspace"):
        client.list_tokens()


def test_agents_cli_accepts_create_options():
    args = build_parser().parse_args(
        [
            "agents",
            "create",
            "--name",
            "Research agent",
            "--scopes",
            "brain:read,sources:read",
            "--max-sensitivity",
            "public",
            "--expires-in-hours",
            "24",
        ]
    )
    assert args.func is cmd_agents_create
    assert args.scopes == "brain:read,sources:read"
    assert args.max_sensitivity == "public"
    assert args.expires_in_hours == 24


def test_agents_cli_shared_options_before_and_after_nested_action():
    args = build_parser().parse_args(
        [
            "--workspace",
            "workspace-root",
            "agents",
            "--url",
            "https://brain.example",
            "create",
            "--name",
            "Research agent",
            "--token",
            "owner-token",
            "--json",
            "--no-color",
        ]
    )
    assert args.workspace == "workspace-root"
    assert args.url == "https://brain.example"
    assert args.token == "owner-token"
    assert args.json is True
    assert args.no_color is True

    defaults = build_parser().parse_args(["agents", "list"])
    assert defaults.workspace is None
    assert defaults.url is None
    assert defaults.token is None
    assert defaults.json is False
    assert defaults.no_color is False
