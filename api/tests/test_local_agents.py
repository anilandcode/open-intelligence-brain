"""Local coding agents as model providers, against fake vendor programs."""

import json
import os
import sys

import pytest
from test_model_providers import URL, add, ask, registry_env, upstream  # noqa: F401

import brain.llm as llm_module
from brain import local_agents, model_router
from brain.config import get_settings
from brain.database import SessionLocal

FAKE = """\
#!{python}
import json, os, sys
from pathlib import Path

here = Path(__file__).parent
args = sys.argv[1:]
mode = (here / "mode").read_text().strip() if (here / "mode").exists() else "ok"
(here / "calls.jsonl").open("a").write(json.dumps({{
    "argv": args, "cwd": os.getcwd(), "cwd_files": os.listdir("."),
    "env": dict(os.environ), "stdin": "" if args[:1] in (["--version"], ["login"], ["auth"], ["debug"]) else sys.stdin.read(),
}}) + "\\n")
if args == ["--version"]:
    print("{name} 9.9.9"); sys.exit(0)
if mode == "sleep":
    import time; time.sleep(5)
{body}
"""

CODEX = """\
if args[:2] == ["login", "status"]:
    sys.exit(0 if mode != "signed_out" else 1)
if args[:2] == ["debug", "models"]:
    print(json.dumps({"models": [{"slug": "gpt-a"}, {"slug": "gpt-b"}]})); sys.exit(0)
if mode == "signed_out":
    print("Error: Not logged in. Run `codex login` or set CODEX_API_KEY.", file=sys.stderr)
    sys.exit(1)
out = args[args.index("--output-last-message") + 1]
Path(out).write_text('{"ok": 1}')
print(json.dumps({"type": "thread.started"}))
print(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 11, "output_tokens": 3}}))
"""

CLAUDE = """\
if args[:2] == ["auth", "status"]:
    print(json.dumps({"loggedIn": mode != "signed_out"})); sys.exit(0)
if mode == "signed_out":
    print(json.dumps({"type": "result", "is_error": True, "api_error": "no_credential",
                      "result": "Not logged in · Please run /login"}))
    sys.exit(0)
print(json.dumps({"type": "result", "is_error": False, "result": '{"ok": 1}',
                  "usage": {"input_tokens": 7, "output_tokens": 2}}))
"""

AGY = """\
if args[:2] == ["login", "--status"]:
    sys.exit(0 if mode != "signed_out" else 1)
if args == ["models"]:
    print("gemini-a  Gemini A"); print("gemini-b  Gemini B"); sys.exit(0)
if args[:2] == ["usage", "--json"]:
    print(json.dumps({"credits": 5})); sys.exit(0)
print(json.dumps({"status": "SUCCESS", "response": '{"ok": 1}',
                  "usage": {"input_tokens": 5, "output_tokens": 1}}))
"""


@pytest.fixture
def agents(tmp_path, monkeypatch):
    """Fake `codex` and `claude` programs; `calls(kind)` is what each was run with."""
    folders = {}
    for kind, name, body, setting in (
        ("antigravity_cli", "agy", AGY, "agent_antigravity_path"),
        ("codex_cli", "codex", CODEX, "agent_codex_path"),
        ("claude_code", "claude", CLAUDE, "agent_claude_path"),
    ):
        folder = tmp_path / kind
        folder.mkdir()
        program = folder / name
        program.write_text(FAKE.format(python=sys.executable, name=name, body=body))
        program.chmod(0o755)
        monkeypatch.setattr(get_settings(), setting, str(program))
        folders[kind] = folder
    monkeypatch.setenv("BRAIN_OWNER_TOKEN", "must-not-leak")

    class Agents:
        def calls(self, kind):
            path = folders[kind] / "calls.jsonl"
            if not path.exists():
                return []
            return [json.loads(line) for line in path.read_text().splitlines()]

        def mode(self, kind, mode):
            (folders[kind] / "mode").write_text(mode)

    return Agents()


def add_agent(client, headers, kind, name=None, **extra):
    response = client.post(
        URL, headers=headers, json={"name": name or kind, "kind": kind, "model": "default", **extra}
    )
    assert response.status_code == 201, response.text
    return response.json()


def runs(agents, kind):
    return [
        call
        for call in agents.calls(kind)
        if "-" in call["argv"]
        or "--print" in call["argv"]
        or any(arg.startswith("--print=") for arg in call["argv"])
    ]


def test_codex_runs_with_tools_off_in_an_empty_folder(client, headers, agents):
    row = add_agent(client, headers, "codex_cli", model="gpt-a")
    assert row["base_url"] == "agent://codex_cli"
    assert row["zero_cost"] is True and row["keys"] == [] and row["timeout"] == 180.0
    assert ask() == ({"ok": 1}, "gpt-a")
    [call] = runs(agents, "codex_cli")
    argv = call["argv"]
    assert argv[0] == "exec" and argv[-1] == "-" and "--model=gpt-a" in argv
    for flag in ("--ephemeral", "--ignore-user-config", "--ignore-rules", "--skip-git-repo-check"):
        assert flag in argv
    assert argv[argv.index("--sandbox") + 1] == "read-only"
    assert argv[argv.index("--web-search") + 1] == "disabled"
    disabled = {argv[i + 1] for i, arg in enumerate(argv) if arg == "--disable"}
    assert {"shell_tool", "unified_exec", "apps", "plugins", "multi_agent"} <= disabled
    assert call["cwd_files"] == [] and os.path.basename(call["cwd"]).startswith("brain-agent-")
    assert not os.path.exists(call["cwd"])
    assert call["stdin"].startswith("s\n\n") and call["stdin"].endswith("u")
    assert not any(name.startswith("BRAIN_") for name in call["env"])
    assert "CODEX_API_KEY" not in call["env"]


def test_claude_code_runs_with_no_tools_or_settings(client, headers, agents):
    add_agent(client, headers, "claude_code")
    assert ask() == ({"ok": 1}, "default")
    [call] = runs(agents, "claude_code")
    argv = call["argv"]
    assert argv[argv.index("--tools") + 1] == ""
    assert argv[argv.index("--setting-sources") + 1] == ""
    assert argv[argv.index("--output-format") + 1] == "json"
    assert "--strict-mcp-config" in argv and "--no-session-persistence" in argv
    assert not any(arg.startswith("--model") for arg in argv)
    system = next(arg for arg in argv if arg.startswith("--system-prompt="))
    assert system == "--system-prompt=s" and call["stdin"] == "u"
    assert call["cwd_files"] == []


def test_antigravity_runs_with_every_tool_denied(client, headers, agents):
    add_agent(client, headers, "antigravity_cli", model="gemini-a")
    assert ask() == ({"ok": 1}, "gemini-a")
    [call] = runs(agents, "antigravity_cli")
    argv = call["argv"]
    settings = json.loads(
        next(a for a in argv if a.startswith("--settings="))[len("--settings=") :]
    )
    assert set(settings["permissions"]["deny"]) == {
        "read_file(*)",
        "write_file(*)",
        "read_url(*)",
        "execute_url(*)",
        "command(*)",
        "unsandboxed(*)",
        "mcp(*)",
    }
    assert "--dangerously-skip-permissions" not in argv
    assert "--no-server" in argv and "--disable-slash-commands" in argv
    assert argv[argv.index("--output-format") + 1] == "json" and "--model=gemini-a" in argv
    assert argv[-1] == "--print=s\n\nu" and call["stdin"] == ""
    assert call["cwd_files"] == []
    checks = [
        c["argv"]
        for c in agents.calls("antigravity_cli")
        if c not in runs(agents, "antigravity_cli")
    ]
    assert checks == [["login", "--status"]]


def test_signed_out_antigravity_is_never_started(client, headers, agents, upstream):  # noqa: F811
    agents.mode("antigravity_cli", "signed_out")
    add(client, headers, "paid")
    add_agent(client, headers, "antigravity_cli")
    assert ask() == ({"ok": 1}, "paid-model")
    assert runs(agents, "antigravity_cli") == []


def test_antigravity_prompt_too_long_for_an_argument(agents):
    request = model_router.ChatRequest("s", "u" * (local_agents.MAX_ARGUMENT_BYTES + 1))
    with pytest.raises(model_router.EndpointError, match="prompt_too_long_for_agent"):
        local_agents.run_agent("antigravity_cli", request)
    assert runs(agents, "antigravity_cli") == []


def test_usage_is_reported(agents):
    endpoint = model_router.Endpoint(
        None, "c", "agent://codex_cli", "default", 30, kind="codex_cli"
    )
    request = model_router.ChatRequest("s", "u", json_mode=True)
    result = model_router.complete([endpoint], request)
    assert local_agents.JSON_INSTRUCTION in runs(agents, "codex_cli")[0]["stdin"]
    assert (result.text, result.input_tokens, result.output_tokens) == ('{"ok": 1}', 11, 3)
    endpoint = model_router.Endpoint(None, "c", "agent://x", "default", 30, kind="claude_code")
    result = model_router.complete([endpoint], request)
    assert (result.input_tokens, result.output_tokens) == (7, 2)
    endpoint = model_router.Endpoint(None, "a", "agent://x", "default", 30, kind="antigravity_cli")
    result = model_router.complete([endpoint], request)
    assert (result.input_tokens, result.output_tokens) == (5, 1)


def test_agents_go_ahead_of_paid_keys(client, headers, agents, upstream):  # noqa: F811
    paid = add(client, headers, "paid")
    codex = add_agent(client, headers, "codex_cli")
    claude = add_agent(client, headers, "claude_code")
    rows = client.get(URL, headers=headers).json()
    assert [row["id"] for row in rows] == [codex["id"], claude["id"], paid["id"]]
    assert [row["position"] for row in rows] == [0, 1, 2]
    assert [row["zero_cost"] for row in rows] == [True, True, False]
    with SessionLocal() as db:
        chain = model_router.registry_chain(db, "ws_default")
    assert [model_router.is_zero_cost(link) for link in chain] == [True, True, False]


@pytest.mark.parametrize("kind", ["codex_cli", "claude_code"])
def test_signed_out_agent_falls_back_to_the_next_provider(client, headers, agents, upstream, kind):  # noqa: F811
    _, calls = upstream
    agents.mode(kind, "signed_out")
    add(client, headers, "paid")
    row = add_agent(client, headers, kind)
    assert ask() == ({"ok": 1}, "paid-model")
    assert len(runs(agents, kind)) == 1 and len(calls) == 1
    assert model_router.cooldown_seconds(row["id"]) > 0
    tested = client.post(f"{URL}/{row['id']}/test", headers=headers).json()
    assert tested == {
        "ok": False,
        "attempts": [{"key_id": None, "ok": False, "error": "agent_not_signed_in"}],
    }


def test_missing_program_and_timeout(client, headers, agents, monkeypatch):
    request = model_router.ChatRequest("s", "u")
    agents.mode("codex_cli", "sleep")
    with pytest.raises(model_router.EndpointError, match="agent_timeout"):
        local_agents.run_agent("codex_cli", request, timeout=0.5)
    monkeypatch.setattr(get_settings(), "agent_claude_path", "")
    monkeypatch.setattr(local_agents.shutil, "which", lambda name: None)
    with pytest.raises(model_router.EndpointError, match="agent_not_installed"):
        local_agents.run_agent("claude_code", request)
    with pytest.raises(model_router.EndpointError, match="invalid_agent_model"):
        local_agents.run_agent("codex_cli", request, model="--dangerously-bypass")


def test_a_pool_key_is_passed_to_the_program(client, headers, agents):
    add_agent(client, headers, "codex_cli", api_keys=["sk-codex"])
    assert ask()[0] == {"ok": 1}
    [call] = runs(agents, "codex_cli")
    assert call["env"]["CODEX_API_KEY"] == "sk-codex"


def test_antigravity_gets_no_pool_key(client, headers, agents):
    add_agent(client, headers, "antigravity_cli", api_keys=["key-a"])
    assert ask()[0] == {"ok": 1}
    [call] = runs(agents, "antigravity_cli")
    assert "key-a" not in json.dumps(call)


def test_management_rules_for_agents(client, headers, agents, monkeypatch):
    post = lambda body: client.post(URL, headers=headers, json=body)  # noqa: E731
    bad = post({"name": "x", "kind": "codex_cli", "model": "--yolo"})
    assert bad.json()["detail"] == "invalid_agent_model"
    assert post({"name": "x", "model": "m"}).json()["detail"] == "base_url_required"
    row = add_agent(client, headers, "codex_cli")
    patch = lambda body: client.patch(f"{URL}/{row['id']}", headers=headers, json=body)  # noqa: E731
    assert patch({"kind": "openai_chat"}).json()["detail"] == "kind_change_between_agent_and_url"
    assert (
        patch({"base_url": "https://x.example"}).json()["detail"] == "local_agent_has_no_base_url"
    )
    assert patch({"model": "a b"}).json()["detail"] == "invalid_agent_model"
    moved = patch({"kind": "claude_code", "model": "sonnet"}).json()
    assert (moved["kind"], moved["base_url"], moved["model"]) == (
        "claude_code",
        "agent://claude_code",
        "sonnet",
    )


def test_hosted_brain_never_runs_local_agents(client, headers, agents, monkeypatch):
    add_agent(client, headers, "codex_cli")
    monkeypatch.setattr(get_settings(), "public_base_url", "https://brain.example.com")
    refused = client.post(
        URL, headers=headers, json={"name": "c", "kind": "claude_code", "model": "default"}
    )
    assert refused.json()["detail"] == "local_agents_need_a_local_brain"
    assert client.get(f"{URL}/local-agents", headers=headers).status_code == 409
    with SessionLocal() as db:
        assert model_router.registry_chain(db, "ws_default") == []
    with pytest.raises(model_router.EndpointError, match="local_agent_on_hosted_brain"):
        local_agents.run_agent("codex_cli", model_router.ChatRequest("s", "u"))
    assert runs(agents, "codex_cli") == []


def test_strict_local_skips_agents(client, headers, agents, monkeypatch):
    add_agent(client, headers, "codex_cli")
    monkeypatch.setattr(get_settings(), "strict_local", True)
    llm_module.reset_chat_model()
    assert ask() is None
    assert runs(agents, "codex_cli") == []


def test_local_agents_lists_what_is_installed(client, headers, agents):
    rows = {row["kind"]: row for row in client.get(f"{URL}/local-agents", headers=headers).json()}
    assert rows["codex_cli"]["installed"] and rows["codex_cli"]["version"] == "codex 9.9.9"
    assert rows["codex_cli"]["signed_in"] is True
    assert rows["codex_cli"]["models"] == ["gpt-a", "gpt-b"]
    assert rows["claude_code"]["signed_in"] is True and rows["claude_code"]["quota"] is None
    assert rows["antigravity_cli"]["models"] == ["gemini-a", "gemini-b"]
    assert rows["antigravity_cli"]["quota"] == {"credits": 5}
    agents.mode("claude_code", "signed_out")
    rows = {row["kind"]: row for row in client.get(f"{URL}/local-agents", headers=headers).json()}
    assert rows["claude_code"]["signed_in"] is False
    assert all(not runs(agents, kind) for kind in local_agents.AGENTS)
