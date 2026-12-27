from __future__ import annotations

import argparse
import io
import json
import urllib.request

import pytest
from openbrain import cli
from openbrain.client import Brain, BrainClient, BrainError


def test_connected_client_methods_use_existing_routes_and_payloads(monkeypatch):
    client = Brain()
    calls = []
    tool_calls = [{"id": "one"}, {"id": "two"}]
    actions = [
        {"id": "pending", "status": "PENDING"},
        {"id": "done", "status": "EXECUTED"},
    ]

    def request(method, path, data=None, params=None, headers=None):
        calls.append((method, path, data, params))
        if path == "/api/v1/tools/GOOGLE_GMAIL_SEARCH":
            return {"risk": "read"}
        if path == "/api/v1/tools/GOOGLE_GMAIL_SEND":
            return {"risk": "external-send"}
        if path == "/api/v1/tool-calls":
            return tool_calls
        if method == "GET" and path == "/api/v1/staged-actions":
            return actions
        return {} if method != "GET" else []

    monkeypatch.setattr(client, "_request", request)

    client.plugins()
    client.set_plugin("google", enabled=True, services=["gmail"])
    client.connections("google")
    client.connect_token("google", "work", "provider-token")
    client.start_oauth("google", "work")
    client.revoke_connection("google", "con_1")
    client.sync_jobs()
    client.create_sync_job("con_1", "gmail", "private", 30)
    client.run_sync_job("syn_1")
    client.delete_sync_job("syn_1")
    client.start_push("syn_1")
    client.stop_push("syn_1")
    client.triggers()
    client.find_tools("gmail", "google")
    client.tool_schema("GOOGLE_GMAIL_SEARCH")
    read_result = client.run_tool(
        "GOOGLE_GMAIL_SEARCH", "con_1", {"query": "from:alice"}
    )
    write_result = client.run_tool(
        "GOOGLE_GMAIL_SEND",
        "con_1",
        {"to": ["alice@example.com"], "subject": "Hello"},
    )
    assert read_result == {}
    assert write_result == {}
    assert client.tool_calls(limit=1) == [{"id": "one"}]
    assert client.staged_actions(status="pending") == [actions[0]]
    client.approve_action("sta_1", "a" * 64)
    client.reject_action("sta_1")
    client.tool_grants()
    client.grant_tools("cred_1", "con_1", ["GOOGLE_GMAIL_SEARCH"])
    client.revoke_grant("tgr_1")
    client.webhooks()
    client.create_webhook("Deploy", "webhook:deploy", "github")
    client.delete_webhook("whk_1")
    client.mcp_servers()
    client.mcp_catalog()
    client.connect_mcp_catalog("notion", "work")
    client.connect_mcp_catalog("linear")
    client.plugin_oauth_app("google")
    client.set_plugin_oauth_app("google", "client-id", "client-secret")
    client.set_plugin_oauth_app("google", "client-id")
    client.delete_plugin_oauth_app("google")
    client.add_mcp_server("GitHub", "github", "https://mcp.example/mcp", "token")
    client.refresh_mcp_server("mcs_1")
    client.set_mcp_tool("mcs_1", "mct_1", "enabled", "read")
    client.enable_mcp_server_tools("mcs_1", "read")
    client.delete_mcp_server("mcs_1")
    client.tool_policies()
    client.create_tool_policy(
        "MCP_GITHUB_*",
        "deny",
        recipient_domains=["example.com"],
        applies_to="agent_keys",
    )
    client.delete_tool_policy("tpl_1")
    client.vault_status()
    client.model_providers()
    client.add_model_provider("main", "https://models.example/v1", "m1", ["sk-1"])
    client.update_model_provider("mprov_1", enabled=False)
    client.order_model_providers(["mprov_1"])
    client.add_model_provider_key("mprov_1", "sk-2", "backup")
    client.delete_model_provider_key("mprov_1", "mkey_1")
    client.test_model_provider("mprov_1")
    client.delete_model_provider("mprov_1")
    client.local_agents()

    assert calls == [
        ("GET", "/api/v1/plugins", None, None),
        (
            "PATCH",
            "/api/v1/plugins/google",
            {"enabled": True, "services": ["gmail"]},
            None,
        ),
        ("GET", "/api/v1/plugins/google/connections", None, None),
        (
            "POST",
            "/api/v1/plugins/google/connections",
            {"alias": "work", "access_token": "provider-token"},
            None,
        ),
        (
            "POST",
            "/api/v1/plugins/google/oauth/start",
            {"alias": "work"},
            None,
        ),
        ("DELETE", "/api/v1/plugins/google/connections/con_1", None, None),
        ("GET", "/api/v1/sync-jobs", None, None),
        (
            "POST",
            "/api/v1/sync-jobs",
            {
                "connection_id": "con_1",
                "service": "gmail",
                "sensitivity": "private",
                "interval_minutes": 30,
            },
            None,
        ),
        ("POST", "/api/v1/sync-jobs/syn_1/run", None, None),
        ("DELETE", "/api/v1/sync-jobs/syn_1", None, None),
        ("POST", "/api/v1/sync-jobs/syn_1/push", None, None),
        ("DELETE", "/api/v1/sync-jobs/syn_1/push", None, None),
        ("GET", "/api/v1/triggers", None, None),
        ("GET", "/api/v1/tools", None, {"query": "gmail", "plugin": "google"}),
        ("GET", "/api/v1/tools/GOOGLE_GMAIL_SEARCH", None, None),
        ("GET", "/api/v1/tools/GOOGLE_GMAIL_SEARCH", None, None),
        (
            "POST",
            "/api/v1/tools/GOOGLE_GMAIL_SEARCH/run",
            {
                "connection_id": "con_1",
                "arguments": {"query": "from:alice"},
            },
            None,
        ),
        ("GET", "/api/v1/tools/GOOGLE_GMAIL_SEND", None, None),
        (
            "POST",
            "/api/v1/staged-actions",
            {
                "tool_name": "GOOGLE_GMAIL_SEND",
                "connection_id": "con_1",
                "payload": {
                    "to": ["alice@example.com"],
                    "subject": "Hello",
                },
            },
            None,
        ),
        ("GET", "/api/v1/tool-calls", None, None),
        ("GET", "/api/v1/staged-actions", None, None),
        (
            "POST",
            "/api/v1/staged-actions/sta_1/approve",
            {"payload_sha256": "a" * 64},
            None,
        ),
        ("POST", "/api/v1/staged-actions/sta_1/reject", None, None),
        ("GET", "/api/v1/tool-grants", None, None),
        (
            "POST",
            "/api/v1/tool-grants",
            {
                "credential_id": "cred_1",
                "connection_id": "con_1",
                "tools": ["GOOGLE_GMAIL_SEARCH"],
            },
            None,
        ),
        ("DELETE", "/api/v1/tool-grants/tgr_1", None, None),
        ("GET", "/api/v1/webhooks", None, None),
        (
            "POST",
            "/api/v1/webhooks",
            {"name": "Deploy", "channel": "webhook:deploy", "format": "github"},
            None,
        ),
        ("DELETE", "/api/v1/webhooks/whk_1", None, None),
        ("GET", "/api/v1/mcp-servers", None, None),
        ("GET", "/api/v1/mcp-catalog", None, None),
        (
            "POST",
            "/api/v1/mcp-catalog/notion/connect",
            {"alias": "work"},
            None,
        ),
        ("POST", "/api/v1/mcp-catalog/linear/connect", {}, None),
        ("GET", "/api/v1/plugins/google/oauth-app", None, None),
        (
            "PUT",
            "/api/v1/plugins/google/oauth-app",
            {"client_id": "client-id", "client_secret": "client-secret"},
            None,
        ),
        (
            "PUT",
            "/api/v1/plugins/google/oauth-app",
            {"client_id": "client-id"},
            None,
        ),
        ("DELETE", "/api/v1/plugins/google/oauth-app", None, None),
        (
            "POST",
            "/api/v1/mcp-servers",
            {
                "name": "GitHub",
                "slug": "github",
                "url": "https://mcp.example/mcp",
                "auth_type": "token",
            },
            None,
        ),
        ("POST", "/api/v1/mcp-servers/mcs_1/refresh", None, None),
        (
            "PATCH",
            "/api/v1/mcp-servers/mcs_1/tools/mct_1",
            {"status": "enabled", "risk": "read"},
            None,
        ),
        (
            "POST",
            "/api/v1/mcp-servers/mcs_1/tools/enable",
            {"scope": "read"},
            None,
        ),
        ("DELETE", "/api/v1/mcp-servers/mcs_1", None, None),
        ("GET", "/api/v1/tool-policies", None, None),
        (
            "POST",
            "/api/v1/tool-policies",
            {
                "name": "MCP_GITHUB_*",
                "tool_pattern": "MCP_GITHUB_*",
                "effect": "deny",
                "recipient_domains": ["example.com"],
                "applies_to": "agent_keys",
                "enabled": True,
            },
            None,
        ),
        ("DELETE", "/api/v1/tool-policies/tpl_1", None, None),
        ("GET", "/api/v1/admin/vault/status", None, None),
        ("GET", "/api/v1/model-providers", None, None),
        (
            "POST",
            "/api/v1/model-providers",
            {
                "name": "main",
                "kind": "openai_chat",
                "base_url": "https://models.example/v1",
                "model": "m1",
                "api_keys": ["sk-1"],
            },
            None,
        ),
        ("PATCH", "/api/v1/model-providers/mprov_1", {"enabled": False}, None),
        ("PUT", "/api/v1/model-providers/order", {"provider_ids": ["mprov_1"]}, None),
        (
            "POST",
            "/api/v1/model-providers/mprov_1/keys",
            {"api_key": "sk-2", "label": "backup"},
            None,
        ),
        ("DELETE", "/api/v1/model-providers/mprov_1/keys/mkey_1", None, None),
        ("POST", "/api/v1/model-providers/mprov_1/test", None, None),
        ("DELETE", "/api/v1/model-providers/mprov_1", None, None),
        ("GET", "/api/v1/model-providers/local-agents", None, None),
    ]


def test_client_session_auth_is_exclusive_and_used_for_requests(monkeypatch, tmp_path):
    captured = []

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            pass

        def read(self):
            return b"{}"

    def urlopen(request, timeout):
        captured.append({key.lower(): value for key, value in request.header_items()})
        return Response()

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    client = BrainClient(session="human-session")
    client._request("GET", "/api/v1/plugins")
    upload = tmp_path / "upload.txt"
    upload.write_text("content")
    client._multipart_request("/api/v1/upload", upload)

    assert len(captured) == 2
    assert all(headers["x-brain-session"] == "human-session" for headers in captured)
    assert all("x-brain-token" not in headers for headers in captured)
    assert Brain is BrainClient
    with pytest.raises(ValueError, match="mutually exclusive"):
        BrainClient(api_key="agent-token", session="human-session")


def test_cli_prefers_session_environment_variable(monkeypatch):
    monkeypatch.setenv("BRAIN_SESSION", "human-session")
    monkeypatch.setenv("OPENBRAIN_TOKEN", "agent-token")
    client = cli.get_client(argparse.Namespace(url=None, token=None, workspace=None))
    assert client.session == "human-session"
    assert client.api_key is None


def _parse_args(*argv: str):
    return cli.build_parser().parse_args(list(argv))


def test_connect_reads_provider_token_only_from_stdin(monkeypatch, capsys):
    received = []

    class Client:
        def connect_token(self, plugin_id, alias, token):
            received.append((plugin_id, alias, token))
            return {"id": "con_1", "alias": alias}

    monkeypatch.setattr(cli, "get_client", lambda _: Client())
    monkeypatch.setattr(cli.sys, "stdin", io.StringIO("provider-secret\n"))
    args = _parse_args("connect", "google", "--alias", "work", "--token-stdin")

    assert args.token_stdin is True
    assert not hasattr(args, "provider_token")
    assert cli.cmd_connect(args) == 0
    output = capsys.readouterr().out
    assert received == [("google", "work", "provider-secret")]
    assert "provider-secret" not in output


def test_plugin_oauth_app_secret_is_read_from_stdin_and_not_echoed(monkeypatch, capsys):
    calls = []
    secret = "oauth-client-secret"

    class Client:
        def set_plugin_oauth_app(self, plugin_id, client_id, client_secret=None):
            calls.append((plugin_id, client_id, client_secret))
            return {
                "source": "console",
                "client_id": client_id,
                "has_secret": True,
                "redirect_uri": "https://brain.example/callback",
                "scopes": ["scope.read"],
                "setup": None,
            }

    monkeypatch.setattr(cli, "get_client", lambda _: Client())
    monkeypatch.setattr(cli.sys, "stdin", io.StringIO(secret + "\n"))
    args = _parse_args(
        "plugins",
        "oauth-app",
        "set",
        "google",
        "--client-id",
        "client-id",
        "--secret-stdin",
        "--json",
    )

    assert not hasattr(args, "client_secret")
    assert cli.cmd_plugins_oauth_app(args) == 0
    output = capsys.readouterr().out
    assert calls == [("google", "client-id", secret)]
    assert secret not in output
    assert json.loads(output)["has_secret"] is True


def test_tools_run_labels_untrusted_reads_and_staged_writes(monkeypatch, capsys):
    class Client:
        def run_tool(self, name, connection_id, arguments):
            if name.endswith("SEARCH"):
                return {
                    "tool": name,
                    "untrusted": True,
                    "data": {"message": "Provider text"},
                    "screening": {"flags": ["hidden_characters"]},
                }
            return {"id": "sta_1", "status": "PENDING"}

    monkeypatch.setattr(cli, "get_client", lambda _: Client())
    read_args = _parse_args(
        "tools",
        "run",
        "GOOGLE_GMAIL_SEARCH",
        "--connection",
        "con_1",
        "--args",
        '{"query":"from:alice"}',
    )
    assert cli.cmd_tools_run(read_args) == 0
    output = capsys.readouterr().out
    assert "UNTRUSTED PROVIDER CONTENT" in output
    assert "hidden_characters" in output

    write_args = _parse_args(
        "tools",
        "run",
        "GOOGLE_GMAIL_SEND",
        "--connection",
        "con_1",
        'to=["alice@example.com"]',
        "subject=Hello",
    )
    assert cli.cmd_tools_run(write_args) == 0
    output = capsys.readouterr().out
    assert "Staged sta_1 — waiting for approval" in output
    assert "openbrain actions approve sta_1" in output


def test_actions_approve_pins_hash_and_requires_confirmation(monkeypatch, capsys):
    calls = []

    class Client:
        def staged_actions(self):
            return [
                {
                    "id": "sta_1",
                    "tool_name": "GOOGLE_GMAIL_SEND",
                    "risk": "external-send",
                    "connection_id": "con_1",
                    "payload_sha256": "b" * 64,
                    "payload": {"to": ["alice@example.com"]},
                }
            ]

        def approve_action(self, action_id, payload_sha256=None):
            calls.append((action_id, payload_sha256))
            return {"id": action_id, "status": "EXECUTED"}

    monkeypatch.setattr(cli, "get_client", lambda _: Client())
    args = _parse_args("actions", "approve", "sta_1", "--yes")
    assert cli.cmd_actions_approve(args) == 0
    assert calls == [("sta_1", "b" * 64)]
    assert "Payload SHA-256:" in capsys.readouterr().out

    calls.clear()
    monkeypatch.setattr(cli.sys, "stdin", io.StringIO(""))
    args = _parse_args("actions", "approve", "sta_1")
    assert cli.cmd_actions_approve(args) == 1
    assert calls == []
    assert "--yes" in capsys.readouterr().err

    class TTYInput(io.StringIO):
        def isatty(self):
            return True

    monkeypatch.setattr(cli.sys, "stdin", TTYInput("n\n"))
    assert cli.cmd_actions_approve(args) == 1
    assert calls == []
    assert "cancelled" in capsys.readouterr().err.lower()


def test_webhook_creation_prints_one_time_secret_and_json(monkeypatch, capsys):
    class Client:
        def create_webhook(self, name, channel, format):
            return {
                "id": "whk_1",
                "url": "https://brain.example/hooks/whk_1",
                "secret": "one-time-secret",
            }

    monkeypatch.setattr(cli, "get_client", lambda _: Client())
    args = _parse_args(
        "webhooks",
        "create",
        "--name",
        "Deploy",
        "--channel",
        "webhook:deploy",
    )
    assert cli.cmd_webhooks_create(args) == 0
    output = capsys.readouterr().out
    assert output.count("one-time-secret") == 1
    assert "will not be shown again" in output

    args = _parse_args(
        "webhooks",
        "create",
        "--name",
        "Deploy",
        "--channel",
        "webhook:deploy",
        "--json",
    )
    assert cli.cmd_webhooks_create(args) == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out)["secret"] == "one-time-secret"
    assert "will not be shown again" in captured.err


def test_connected_cli_json_and_api_error_output(monkeypatch, capsys):
    class Client:
        def plugins(self):
            return [{"id": "google", "enabled": True}]

    monkeypatch.setattr(cli, "get_client", lambda _: Client())
    args = _parse_args("plugins", "list", "--json")
    assert cli.cmd_plugins_list(args) == 0
    assert json.loads(capsys.readouterr().out) == [{"id": "google", "enabled": True}]

    class RateLimitedClient:
        def plugins(self):
            raise BrainError(
                "rate limited",
                status_code=429,
                detail={"detail": "tool_rate_limited"},
                headers={"Retry-After": "17"},
            )

    monkeypatch.setattr(cli, "get_client", lambda _: RateLimitedClient())
    args = _parse_args("plugins", "list")
    assert cli.cmd_plugins_list(args) == 1
    error = capsys.readouterr().err
    assert "tool_rate_limited" in error
    assert "Retry-After: 17" in error


def test_mcp_server_url_option_does_not_override_brain_api_url():
    args = _parse_args(
        "mcp-servers",
        "--url",
        "https://brain.example",
        "add",
        "--name",
        "GitHub",
        "--slug",
        "github",
        "--url",
        "https://mcp.example/mcp",
        "--auth",
        "token",
        "--json",
    )
    assert args.url == "https://brain.example"
    assert args.server_url == "https://mcp.example/mcp"
    assert args.json is True
