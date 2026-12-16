from __future__ import annotations

from openbrain.cli import build_parser, cmd_agents_create
from openbrain.client import Brain


def test_agent_control_methods_use_expected_routes_and_payloads(monkeypatch):
    client = Brain(base_url="https://brain.example", api_key="owner")
    calls = []

    def request(method, path, data=None, params=None, headers=None):
        calls.append((method, path, data, params, headers))
        return {"principal": "one-time-key"} if method == "POST" else []

    monkeypatch.setattr(client, "_request", request)

    created = client.create_token(
        "Research agent",
        scopes=["brain:read"],
        max_sensitivity="public",
        expires_in_hours=24,
    )
    assert created["principal"] == "one-time-key"
    assert calls[-1] == (
        "POST",
        "/api/v1/workspaces/default/tokens",
        {
            "name": "Research agent",
            "role": "member",
            "scopes": ["brain:read"],
            "max_sensitivity": "public",
            "expires_in_hours": 24,
        },
        None,
        None,
    )
    client.list_tokens()
    assert calls[-1][:2] == ("GET", "/api/v1/workspaces/default/tokens")
    client.revoke_token("credential/one")
    assert calls[-1][:2] == (
        "DELETE",
        "/api/v1/workspaces/default/tokens/credential%2Fone",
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
