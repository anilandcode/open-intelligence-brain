"""Coding agents installed on this machine, used as model endpoints.

Each run hands one chat request to an official, unmodified vendor program
(Codex, Claude Code) signed in on the user's own plan. The Brain never reads,
copies or replays the program's sign-in. Documents are untrusted text, so
every run happens in a new empty folder with the agent's tools, MCP servers,
plugins, memories and user config switched off. The prompt goes in on stdin,
and the program gets only the environment it needs to find its own sign-in.

A hosted Brain never starts local programs. `run_agent` takes no database
session, so a laptop-side bridge can call it directly.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from . import model_router
from .config import get_settings
from .model_router import ChatRequest, Completion, Endpoint, EndpointError

DEFAULT_MODEL = "default"
DEFAULT_TIMEOUT = 180.0
PROBE_TIMEOUT = 15.0
JSON_INSTRUCTION = "Reply with a single JSON object and nothing else."
MODEL_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/\[\]-]{0,199}$")

# Variables a vendor program needs to find itself, its sign-in and the network.
PASSED_ENV = (
    "PATH",
    "HOME",
    "USER",
    "LOGNAME",
    "LANG",
    "LC_ALL",
    "TMPDIR",
    "XDG_CONFIG_HOME",
    "XDG_DATA_HOME",
    "XDG_CACHE_HOME",
    "XDG_STATE_HOME",
    "CODEX_HOME",
    "CLAUDE_CONFIG_DIR",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "NO_PROXY",
    "http_proxy",
    "https_proxy",
    "no_proxy",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
    "NODE_EXTRA_CA_CERTS",
    "SYSTEMROOT",
    "APPDATA",
    "LOCALAPPDATA",
    "USERPROFILE",
)

Parsed = tuple[str, int | None, int | None]


@dataclass(frozen=True)
class AgentSpec:
    kind: str
    label: str
    program: str
    # Settings attribute that overrides the program's path.
    path_setting: str
    # Where an optional API key from the provider's pool is passed; empty: never.
    key_env: str
    command: Callable[[str, str, ChatRequest, Path], list[str]]
    stdin: Callable[[ChatRequest], str]
    parse: Callable[[subprocess.CompletedProcess[str], Path], Parsed]
    signed_in: Callable[[str], bool | None]
    models: Callable[[str], list[str]]
    # Checked before each run, for a program that waits for a browser sign-in.
    needs_sign_in_check: bool = False
    quota: Callable[[str], dict | None] = lambda binary: None


def _model_flag(model: str) -> list[str]:
    # `--model=` keeps a value that starts with `-` from being read as a flag.
    return [] if model == DEFAULT_MODEL else [f"--model={model}"]


def _system(request: ChatRequest) -> str:
    return f"{request.system}\n\n{JSON_INSTRUCTION}" if request.json_mode else request.system


def _failure(text: str) -> EndpointError:
    lowered = text.lower()
    signed_out = ("not logged in", "no_credential", "/login", "codex login", "not signed in")
    if any(word in lowered for word in (*signed_out, "authentication")):
        return EndpointError("agent_not_signed_in")
    if any(word in lowered for word in ("usage limit", "rate limit", "rate_limit", "quota")):
        return EndpointError("agent_usage_limit")
    return EndpointError("agent_failed")


def _probe(argv: list[str]) -> subprocess.CompletedProcess[str] | None:
    try:
        return subprocess.run(
            argv,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=PROBE_TIMEOUT,
            env=_env(None, ""),
            stdin=subprocess.DEVNULL,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None


# Codex: `codex exec`, one turn, nothing persisted.
CODEX_DISABLED = (
    "shell_tool",
    "unified_exec",
    "apps",
    "plugins",
    "browser_use",
    "computer_use",
    "image_generation",
    "multi_agent",
    "view_image",
    "hooks",
)


def _codex_command(binary: str, model: str, request: ChatRequest, folder: Path) -> list[str]:
    return [
        binary,
        "exec",
        "--skip-git-repo-check",
        "--ephemeral",
        "--ignore-user-config",
        "--ignore-rules",
        "--no-read-memories",
        "--no-subagents",
        "--sandbox",
        "read-only",
        "--web-search",
        "disabled",
        *(arg for feature in CODEX_DISABLED for arg in ("--disable", feature)),
        "--color",
        "never",
        "--cd",
        str(folder),
        "--output-last-message",
        str(folder / "reply.txt"),
        "--json",
        *_model_flag(model),
        "-",
    ]


def _codex_stdin(request: ChatRequest) -> str:
    # `codex exec` has no system prompt flag; the instructions lead the prompt.
    return f"{_system(request)}\n\n{request.user}"


def _codex_parse(result: subprocess.CompletedProcess[str], folder: Path) -> Parsed:
    input_tokens = output_tokens = None
    errors: list[str] = []
    for line in result.stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        if event.get("type") == "turn.completed" and isinstance(event.get("usage"), dict):
            input_tokens = event["usage"].get("input_tokens")
            output_tokens = event["usage"].get("output_tokens")
        elif event.get("type") in {"error", "turn.failed"}:
            errors.append(json.dumps(event))
    reply = folder / "reply.txt"
    text = reply.read_text(encoding="utf-8", errors="replace").strip() if reply.exists() else ""
    if result.returncode != 0 or not text:
        raise _failure(" ".join(errors) + result.stderr)
    return text, input_tokens, output_tokens


def _codex_signed_in(binary: str) -> bool | None:
    result = _probe([binary, "login", "status"])
    return None if result is None else result.returncode == 0


def _codex_models(binary: str) -> list[str]:
    result = _probe([binary, "debug", "models"])
    if result is None or result.returncode != 0:
        return []
    try:
        catalog = json.loads(result.stdout)
    except ValueError:
        return []
    rows = catalog.get("models", []) if isinstance(catalog, dict) else []
    return [str(row["slug"]) for row in rows if isinstance(row, dict) and row.get("slug")]


# Claude Code: `claude -p`, no built-in tools, no settings files or MCP servers.
def _claude_command(binary: str, model: str, request: ChatRequest, folder: Path) -> list[str]:
    return [
        binary,
        "--print",
        "--output-format",
        "json",
        "--tools",
        "",
        "--strict-mcp-config",
        "--setting-sources",
        "",
        "--disable-slash-commands",
        "--no-session-persistence",
        f"--system-prompt={_system(request)}",
        *_model_flag(model),
    ]


def _claude_stdin(request: ChatRequest) -> str:
    return request.user


def _claude_parse(result: subprocess.CompletedProcess[str], folder: Path) -> Parsed:
    try:
        body = json.loads(result.stdout)
    except ValueError:
        raise _failure(result.stderr) from None
    if not isinstance(body, dict):
        raise EndpointError("unreadable_reply")
    if body.get("is_error") or result.returncode != 0:
        raise _failure(f"{body.get('api_error') or ''} {body.get('result') or ''}")
    text = str(body.get("result") or "").strip()
    if not text:
        raise EndpointError("no_text_in_reply")
    usage = body.get("usage") if isinstance(body.get("usage"), dict) else {}
    return text, usage.get("input_tokens"), usage.get("output_tokens")


def _claude_signed_in(binary: str) -> bool | None:
    result = _probe([binary, "auth", "status"])
    if result is None:
        return None
    try:
        return bool(json.loads(result.stdout).get("loggedIn"))
    except (ValueError, AttributeError):
        return None


def _claude_models(binary: str) -> list[str]:
    # Aliases `claude --help` documents; full model names also work.
    return ["sonnet", "opus"]


# Antigravity: one stream-json turn, every tool action denied.
ANTIGRAVITY_DENY = (
    "read_file(*)",
    "write_file(*)",
    "read_url(*)",
    "execute_url(*)",
    "command(*)",
    "unsandboxed(*)",
    "mcp(*)",
)
ANTIGRAVITY_SETTINGS = json.dumps({"permissions": {"deny": list(ANTIGRAVITY_DENY)}})


def _antigravity_command(binary: str, model: str, request: ChatRequest, folder: Path) -> list[str]:
    return [
        binary,
        "--no-server",
        "--disable-slash-commands",
        f"--settings={ANTIGRAVITY_SETTINGS}",
        "--input-format",
        "stream-json",
        "--output-format",
        "stream-json",
        *_model_flag(model),
    ]


def _antigravity_stdin(request: ChatRequest) -> str:
    prompt = f"{_system(request)}\n\n{request.user}"
    return json.dumps({"event": "user", "message": {"content": prompt}}) + "\n"


def _antigravity_parse(result: subprocess.CompletedProcess[str], folder: Path) -> Parsed:
    body = None
    for line in result.stdout.split("\n"):
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict) and event.get("event") == "result":
            body = event.get("result")
    if body is None:
        raise _failure(result.stderr) from None
    if not isinstance(body, dict):
        raise EndpointError("unreadable_reply")
    if body.get("status") != "SUCCESS" or result.returncode != 0:
        raise _failure(f"{body.get('error') or ''} {result.stderr}")
    text = str(body.get("response") or "").strip()
    if not text:
        raise EndpointError("no_text_in_reply")
    usage = body.get("usage") if isinstance(body.get("usage"), dict) else {}
    return text, usage.get("input_tokens"), usage.get("output_tokens")


def _antigravity_signed_in(binary: str) -> bool | None:
    result = _probe([binary, "login", "--status"])
    return None if result is None else result.returncode == 0


def _antigravity_models(binary: str) -> list[str]:
    result = _probe([binary, "models"])
    if result is None or result.returncode != 0:
        return []
    return [line.split()[0] for line in result.stdout.splitlines() if line.strip()]


def _antigravity_quota(binary: str) -> dict | None:
    result = _probe([binary, "usage", "--json"])
    if result is None or result.returncode != 0:
        return None
    try:
        body = json.loads(result.stdout)
    except ValueError:
        return None
    return body if isinstance(body, dict) else None


AGENTS: dict[str, AgentSpec] = {
    spec.kind: spec
    for spec in (
        AgentSpec(
            kind="antigravity_cli",
            label="Antigravity",
            program="agy",
            path_setting="agent_antigravity_path",
            # `GEMINI_API_KEY` alone does not switch `agy` off its sign-in.
            key_env="",
            command=_antigravity_command,
            stdin=_antigravity_stdin,
            parse=_antigravity_parse,
            signed_in=_antigravity_signed_in,
            models=_antigravity_models,
            needs_sign_in_check=True,
            quota=_antigravity_quota,
        ),
        AgentSpec(
            kind="codex_cli",
            label="Codex",
            program="codex",
            path_setting="agent_codex_path",
            key_env="CODEX_API_KEY",
            command=_codex_command,
            stdin=_codex_stdin,
            parse=_codex_parse,
            signed_in=_codex_signed_in,
            models=_codex_models,
        ),
        AgentSpec(
            kind="claude_code",
            label="Claude Code",
            program="claude",
            path_setting="agent_claude_path",
            key_env="ANTHROPIC_API_KEY",
            command=_claude_command,
            stdin=_claude_stdin,
            parse=_claude_parse,
            signed_in=_claude_signed_in,
            models=_claude_models,
        ),
    )
}


def program_path(spec: AgentSpec) -> str | None:
    configured = str(getattr(get_settings(), spec.path_setting, "") or "").strip()
    return configured if configured else shutil.which(spec.program)


def availability_issue(endpoint: Endpoint) -> str | None:
    """Why a local agent cannot be used, without sending it a prompt."""
    if model_router.hosted():
        return "local_agent_on_hosted_brain"
    spec = AGENTS[endpoint.kind]
    binary = program_path(spec)
    if binary is None or shutil.which(binary) is None:
        return "agent_not_installed"
    if spec.key_env and any(key.value for key in endpoint.keys):
        return None
    if spec.signed_in(binary) is False:
        return "agent_not_signed_in"
    return None


def _env(spec: AgentSpec | None, api_key: str) -> dict[str, str]:
    env = {name: os.environ[name] for name in PASSED_ENV if name in os.environ}
    if spec is not None and spec.key_env and api_key:
        env[spec.key_env] = api_key
    return env


def check_model(model: str) -> str:
    """The model name, or ValueError: it is passed to a local program."""
    model = model.strip()
    if not MODEL_PATTERN.match(model):
        raise ValueError("invalid_agent_model")
    return model


def run_agent(
    kind: str,
    request: ChatRequest,
    *,
    model: str = DEFAULT_MODEL,
    timeout: float = DEFAULT_TIMEOUT,
    api_key: str = "",
) -> Parsed:
    """One run of a local agent: (text, input tokens, output tokens), or EndpointError."""
    spec = AGENTS.get(kind)
    if spec is None:
        raise EndpointError("unknown_agent")
    if model_router.hosted():
        raise EndpointError("local_agent_on_hosted_brain")
    try:
        model = check_model(model)
    except ValueError as exc:
        raise EndpointError(str(exc)) from None
    binary = program_path(spec)
    if binary is None:
        raise EndpointError("agent_not_installed")
    if spec.needs_sign_in_check and spec.signed_in(binary) is False:
        raise EndpointError("agent_not_signed_in")
    with tempfile.TemporaryDirectory(prefix="brain-agent-") as name:
        folder = Path(name)
        try:
            result = subprocess.run(
                spec.command(binary, model, request, folder),
                input=spec.stdin(request),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                cwd=folder,
                env=_env(spec, api_key),
                check=False,
            )
        except subprocess.TimeoutExpired:
            raise EndpointError("agent_timeout") from None
        except (OSError, ValueError):
            raise EndpointError("agent_not_runnable") from None
        return spec.parse(result, folder)


def _adapter(kind: str) -> model_router.Adapter:
    def adapter(endpoint: Endpoint, api_key: str, request: ChatRequest) -> Completion:
        text, input_tokens, output_tokens = run_agent(
            kind, request, model=endpoint.model, timeout=endpoint.timeout, api_key=api_key
        )
        return Completion(
            text=text,
            endpoint_id=endpoint.id,
            endpoint_name=endpoint.name,
            model=endpoint.model,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
        )

    return adapter


@dataclass(frozen=True)
class AgentStatus:
    kind: str
    label: str
    installed: bool
    path: str | None
    version: str | None
    signed_in: bool | None
    models: list[str]
    # None: the program does not report remaining plan usage headlessly.
    quota: dict | None = None


def agent_status(kind: str) -> AgentStatus:
    """What is installed and signed in. Sends no prompt and no workspace text."""
    spec = AGENTS[kind]
    binary = program_path(spec)
    if binary is None:
        return AgentStatus(kind, spec.label, False, None, None, None, [])
    version = _probe([binary, "--version"])
    return AgentStatus(
        kind=kind,
        label=spec.label,
        installed=True,
        path=binary,
        version=version.stdout.strip() if version and version.returncode == 0 else None,
        signed_in=spec.signed_in(binary),
        models=spec.models(binary),
        quota=spec.quota(binary),
    )


for _kind in AGENTS:
    model_router.ADAPTERS[_kind] = _adapter(_kind)
    model_router.LOCAL_AGENT_KINDS.add(_kind)
