"""Hermetic tests for openbrain CLI."""

from __future__ import annotations

import importlib
import json
import os
import signal
import socket
import stat
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import uvicorn
from openbrain.cli import build_parser
from starlette.testclient import TestClient

from brain import cli as personal_cli
from brain.access import ensure_default_workspace
from brain.database import SessionLocal


@pytest.fixture
def cli_bridge(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("OPENBRAIN_TOKEN", "test-token")
    monkeypatch.setenv("NO_COLOR", "1")
    with SessionLocal() as db:
        ensure_default_workspace(db)
        db.commit()

    def fake_urlopen(req, timeout=30.0):
        method = req.get_method()
        url = req.full_url.replace("http://localhost:8000", "")
        data = req.data.decode("utf-8") if req.data else None
        req_headers = dict(req.headers)
        json_body = None
        if data:
            json_body = json.loads(data)

        response = client.request(method, url, json=json_body, headers=req_headers)

        class FakeResponse:
            def __init__(self, r):
                self.status = r.status_code
                self._content = r.content

            def read(self):
                return self._content

            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

        return FakeResponse(response)

    with patch("urllib.request.urlopen", side_effect=fake_urlopen):
        yield


class TestOpenBrainCLI:
    def test_cli_parser_builds(self):
        parser = build_parser()
        args = parser.parse_args(["search", "test query", "--limit", "5"])
        assert args.command == "search"
        assert args.query == "test query"
        assert args.limit == 5

    def test_cli_status(self, cli_bridge, capsys):
        parser = build_parser()
        args = parser.parse_args(["status", "--json"])
        ret = args.func(args)
        assert ret == 0
        captured = capsys.readouterr()
        data = json.loads(captured.out)
        assert data["status"] == "online"

    def test_cli_ingest_and_search(self, cli_bridge, capsys):
        parser = build_parser()

        # 1. Ingest
        ingest_args = parser.parse_args(
            [
                "ingest",
                "Redis cache cluster is designated for distributed caching and session storage.",
                "--title",
                "Cache Architecture",
            ]
        )
        ret = ingest_args.func(ingest_args)
        assert ret == 0
        captured = capsys.readouterr()
        assert "Ingested source:" in captured.out

        # 2. Review list
        review_args = parser.parse_args(["review", "--json"])
        ret = review_args.func(review_args)
        assert ret == 0
        captured = capsys.readouterr()
        proposals = json.loads(captured.out)
        assert len(proposals) >= 1
        pid = proposals[0]["id"]

        # 3. Approve
        approve_args = parser.parse_args(["review", "--approve", pid])
        ret = approve_args.func(approve_args)
        assert ret == 0
        captured = capsys.readouterr()
        assert "Approved proposal" in captured.out

        # 4. Search
        search_args = parser.parse_args(["search", "Redis", "--json"])
        ret = search_args.func(search_args)
        assert ret == 0
        captured = capsys.readouterr()
        results = json.loads(captured.out)
        assert len(results) >= 1
        assert "Redis" in results[0]["statement"]

        # 5. Ask
        ask_args = parser.parse_args(["ask", "What cache do we use?", "--json"])
        ret = ask_args.func(ask_args)
        assert ret == 0
        captured = capsys.readouterr()
        ask_data = json.loads(captured.out)
        assert "answer" in ask_data
        assert "grounded" in ask_data

    def test_cli_policy(self, cli_bridge, capsys):
        parser = build_parser()

        # Policy get
        args_get = parser.parse_args(["policy", "get", "--json"])
        ret = args_get.func(args_get)
        assert ret == 0
        captured = capsys.readouterr()
        policy = json.loads(captured.out)
        assert "auto_approve_enabled" in policy
        assert "capture_approval_mode" in policy

        # Machine tokens cannot change capture approval policy.
        args_set = parser.parse_args(
            ["policy", "set", "--capture-approval-mode", "auto_approve_all", "--json"]
        )
        ret = args_set.func(args_set)
        assert ret == 1
        captured = capsys.readouterr()
        updated = json.loads(captured.out)
        assert "Only a human owner or admin" in updated["detail"]

    def test_cli_graph(self, cli_bridge, capsys):
        parser = build_parser()
        args = parser.parse_args(["graph", "--json"])
        ret = args.func(args)
        assert ret == 0
        captured = capsys.readouterr()
        graph = json.loads(captured.out)
        assert "nodes" in graph or "documents" in graph
        assert "edges" in graph

    def test_cli_delete_source(self, cli_bridge, capsys):
        parser = build_parser()
        ingest_args = parser.parse_args(
            [
                "ingest",
                "Temporary scratch note that will be deleted before approval.",
                "--title",
                "Scratch Note",
                "--json",
            ]
        )
        assert ingest_args.func(ingest_args) == 0
        src = json.loads(capsys.readouterr().out)
        sid = src["id"]

        preview_args = parser.parse_args(["delete-source", sid, "--preview", "--json"])
        assert preview_args.func(preview_args) == 0
        prev = json.loads(capsys.readouterr().out)
        assert prev["blocked"] is False

        del_args = parser.parse_args(["delete-source", sid, "--json"])
        assert del_args.func(del_args) == 0
        deleted = json.loads(capsys.readouterr().out)
        assert deleted["deleted"] is True
        assert deleted["source_id"] == sid


def test_personal_data_dir_and_token_are_private_and_reused(tmp_path, capsys):
    data_dir = tmp_path / "brain-data"

    assert personal_cli.main(["token", "--data-dir", str(data_dir)]) == 0
    first_token = capsys.readouterr().out.strip()

    assert len(first_token) >= 40
    assert stat.S_IMODE(data_dir.stat().st_mode) == 0o700
    assert stat.S_IMODE((data_dir / "owner_token").stat().st_mode) == 0o600

    assert personal_cli.main(["token", "--data-dir", str(data_dir)]) == 0
    assert capsys.readouterr().out.strip() == first_token


def test_default_data_dir_uses_open_brain_home_or_home_directory(tmp_path, monkeypatch):
    configured = tmp_path / "configured-home"
    monkeypatch.setenv("OPEN_BRAIN_HOME", str(configured))
    assert personal_cli.default_data_dir() == configured.resolve()

    monkeypatch.delenv("OPEN_BRAIN_HOME")
    monkeypatch.setattr(Path, "home", classmethod(lambda _: tmp_path))
    assert personal_cli.default_data_dir() == (tmp_path / ".open-brain").resolve()


def test_group_readable_token_is_refused_with_fix(tmp_path, monkeypatch, capsys):
    data_dir = tmp_path / "brain-data"
    data_dir.mkdir(mode=0o700)
    token_path = data_dir / "owner_token"
    token_path.write_text("not-for-output", encoding="utf-8")
    token_path.chmod(0o644)
    monkeypatch.setattr(personal_cli, "_is_windows", lambda: False)

    assert personal_cli.main(["token", "--data-dir", str(data_dir)]) == 1
    result = capsys.readouterr()
    assert result.out == ""
    assert "chmod 600" in result.err
    assert "not-for-output" not in result.err


def test_windows_accepts_readable_token_and_skips_data_dir_warning(tmp_path, monkeypatch, capsys):
    data_dir = tmp_path / "brain-data"
    data_dir.mkdir(mode=0o755)
    data_dir.chmod(0o755)
    token_path = data_dir / "owner_token"
    token_path.write_text("windows-readable-token", encoding="utf-8")
    token_path.chmod(0o644)
    monkeypatch.setattr(personal_cli, "_is_windows", lambda: True)

    assert personal_cli.main(["token", "--data-dir", str(data_dir)]) == 0
    captured = capsys.readouterr()
    assert captured.out == "windows-readable-token\n"
    assert captured.err == ""


def test_windows_token_creation_skips_fchmod(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(personal_cli, "_is_windows", lambda: True)
    monkeypatch.setattr(
        os,
        "fchmod",
        lambda *_: pytest.fail("os.fchmod must not be used on Windows"),
        raising=False,
    )

    assert personal_cli.main(["token", "--data-dir", str(tmp_path / "brain-data")]) == 0
    assert capsys.readouterr().out.strip()


def test_existing_data_dir_permissions_are_refused_with_fix(tmp_path, capsys):
    data_dir = tmp_path / "brain-data"
    data_dir.mkdir(mode=0o755)
    data_dir.chmod(0o755)

    assert personal_cli.main(["token", "--data-dir", str(data_dir)]) == 2
    assert stat.S_IMODE(data_dir.stat().st_mode) == 0o755
    assert "chmod 700" in capsys.readouterr().err


def test_personal_env_uses_absolute_database_path_and_local_defaults(tmp_path):
    data_dir = tmp_path / "My Brain"

    environment = personal_cli.personal_env(data_dir, "127.0.0.1", 8765, "secret-token")

    assert environment == {
        "BRAIN_DATABASE_URL": f"sqlite:///{data_dir.resolve()}/brain.db",
        "BRAIN_OWNER_TOKEN": "secret-token",
        "BRAIN_SEED_DEMO": "false",
        "BRAIN_PUBLIC_BASE_URL": "http://127.0.0.1:8765",
        "BRAIN_ENV": "development",
    }
    assert "%20" not in environment["BRAIN_DATABASE_URL"]


@pytest.mark.parametrize("character", ["?", "#"])
def test_data_dir_rejects_url_query_and_fragment_characters(tmp_path, character, capsys):
    data_dir = tmp_path / f"brain{character}invalid"

    assert personal_cli.main(["token", "--data-dir", str(data_dir)]) == 2
    assert not data_dir.exists()
    assert character in capsys.readouterr().err


def test_database_with_spaces_is_created_in_selected_data_dir(tmp_path):
    data_dir = tmp_path / "My Brain"
    script = """
import sys
from pathlib import Path
from brain.cli import _configure_personal_env, _initialize_storage

data_dir = Path(sys.argv[1])
_configure_personal_env(data_dir, "127.0.0.1", 8765, "space-test-owner")
_initialize_storage()
"""
    environment = os.environ.copy()
    environment.pop("BRAIN_ENV", None)
    api_dir = str(Path(__file__).resolve().parents[1])
    environment["PYTHONPATH"] = os.pathsep.join(
        part for part in (api_dir, environment.get("PYTHONPATH", "")) if part
    )
    result = subprocess.run(
        [sys.executable, "-c", script, str(data_dir)],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert (data_dir / "brain.db").is_file()
    assert not (tmp_path / "My%20Brain").exists()


def test_personal_env_uses_actual_host_and_formats_ipv6(tmp_path):
    environment = personal_cli.personal_env(tmp_path, "2001:db8::1", 8000, "token")

    assert environment["BRAIN_PUBLIC_BASE_URL"] == "http://[2001:db8::1]:8000"


def test_personal_environment_preserves_existing_brain_environment(tmp_path):
    with patch.dict(
        os.environ,
        {
            "BRAIN_ENV": "test",
            "BRAIN_LLM_API_KEY": "keep-this-value",
            "BRAIN_DATABASE_URL": "sqlite:///wrong.db",
            "BRAIN_OWNER_TOKEN": "wrong-token",
            "BRAIN_SEED_DEMO": "true",
            "BRAIN_PUBLIC_BASE_URL": "https://wrong.example",
        },
        clear=False,
    ):
        personal_cli._configure_personal_env(tmp_path, "127.0.0.1", 8000, "token")

        assert os.environ["BRAIN_ENV"] == "test"
        assert os.environ["BRAIN_LLM_API_KEY"] == "keep-this-value"
        assert os.environ["BRAIN_DATABASE_URL"] == f"sqlite:///{tmp_path.resolve()}/brain.db"
        assert os.environ["BRAIN_OWNER_TOKEN"] == "token"
        assert os.environ["BRAIN_SEED_DEMO"] == "false"
        assert os.environ["BRAIN_PUBLIC_BASE_URL"] == "http://127.0.0.1:8000"


def test_stray_cwd_env_cannot_override_personal_database_url(tmp_path, monkeypatch):
    from brain.config import Settings

    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text(
        "BRAIN_DATABASE_URL=sqlite:///stray.db\n",
        encoding="utf-8",
    )
    database_url = personal_cli.personal_env(tmp_path / "personal", "127.0.0.1", 8000, "token")[
        "BRAIN_DATABASE_URL"
    ]
    monkeypatch.setenv("BRAIN_DATABASE_URL", database_url)

    assert Settings().database_url == database_url


def test_non_loopback_host_requires_allow_network(tmp_path, capsys):
    data_dir = tmp_path / "should-not-exist"

    assert (
        personal_cli.main(
            [
                "serve",
                "--host",
                "0.0.0.0",
                "--data-dir",
                str(data_dir),
                "--no-open",
            ]
        )
        == 2
    )
    assert not data_dir.exists()
    error = capsys.readouterr().err
    assert "plain HTTP" in error
    assert "owner token would cross the network" in error


def test_mcp_config_is_json_without_a_token(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(personal_cli.shutil, "which", lambda _: "/opt/bin/open-brain")
    data_dir = tmp_path / "personal"

    assert personal_cli.main(["mcp-config", "--data-dir", str(data_dir)]) == 0
    output = capsys.readouterr().out
    config = json.loads(output)

    assert config == {
        "mcpServers": {
            "open-brain": {
                "command": str(Path("/opt/bin/open-brain").resolve()),
                "args": ["mcp", "--data-dir", str(data_dir.resolve())],
            }
        }
    }
    assert "token" not in output.lower()
    assert not data_dir.exists()


def test_mcp_config_refuses_existing_shared_data_dir(tmp_path, capsys):
    data_dir = tmp_path / "shared-brain"
    data_dir.mkdir(mode=0o755)
    data_dir.chmod(0o755)

    assert personal_cli.main(["mcp-config", "--data-dir", str(data_dir)]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert f"chmod 700 {data_dir}" in captured.err


def test_local_claim_returns_owner_token_once(client, monkeypatch):
    from brain import local_claim

    app_main = importlib.import_module("brain.main")
    monkeypatch.setattr(app_main.settings, "owner_token", "owner-token-from-settings")
    local_claim.register_claim_code("single-use-code")

    wrong = client.post("/api/v1/local/claim", json={"code": "wrong-code"})
    assert wrong.status_code == 404
    assert wrong.json()["detail"] == "Local claim code not found or expired"

    response = client.post("/api/v1/local/claim", json={"code": "single-use-code"})
    assert response.status_code == 200
    assert response.json() == {"token": "owner-token-from-settings"}

    second = client.post("/api/v1/local/claim", json={"code": "single-use-code"})
    assert second.status_code == 404
    assert second.json()["detail"] == "Local claim code not found or expired"


def test_local_claim_rejects_expired_and_unregistered_codes(client):
    from brain import local_claim

    local_claim.clear_claim_code()
    unregistered = client.post("/api/v1/local/claim", json={"code": "unknown"})
    assert unregistered.status_code == 404
    assert unregistered.json()["detail"] == "Local claim code not found or expired"

    local_claim.register_claim_code("expired-code", ttl_seconds=-1)
    expired = client.post("/api/v1/local/claim", json={"code": "expired-code"})
    assert expired.status_code == 404
    assert expired.json()["detail"] == "Local claim code not found or expired"
    assert client.post("/api/v1/local/claim", json={"code": "expired-code"}).status_code == 404


def test_uvicorn_opens_browser_only_after_server_started(monkeypatch):
    events = []
    browser_opened = threading.Event()

    class FakeServer:
        started = False
        should_exit = False

        def __init__(self, config):
            self.config = config

        def run(self, sockets):
            events.append("server.run")
            self.started = True

    def open_browser(url):
        events.append(("browser", url))
        browser_opened.set()

    monkeypatch.setattr(uvicorn, "Config", lambda *args, **kwargs: (args, kwargs))
    monkeypatch.setattr(uvicorn, "Server", FakeServer)
    monkeypatch.setattr(personal_cli.webbrowser, "open", open_browser)

    assert personal_cli._run_uvicorn(
        "127.0.0.1",
        8765,
        SimpleNamespace(),
        "http://127.0.0.1:8765/#claim=claim-code",
    )
    assert browser_opened.wait(timeout=1)
    assert events == ["server.run", ("browser", "http://127.0.0.1:8765/#claim=claim-code")]


def test_uvicorn_does_not_open_browser_when_startup_fails(monkeypatch):
    opened_urls = []

    class FakeServer:
        started = False
        should_exit = False

        def __init__(self, config):
            self.config = config

        def run(self, sockets):
            self.should_exit = True

    monkeypatch.setattr(uvicorn, "Config", lambda *args, **kwargs: (args, kwargs))
    monkeypatch.setattr(uvicorn, "Server", FakeServer)
    monkeypatch.setattr(personal_cli.webbrowser, "open", opened_urls.append)

    assert not personal_cli._run_uvicorn(
        "127.0.0.1",
        8765,
        SimpleNamespace(),
        "http://127.0.0.1:8765/#claim=claim-code",
    )
    assert opened_urls == []


def test_serve_prints_no_token_and_opens_claim_after_server_start(tmp_path, monkeypatch, capsys):
    opened_urls = []
    listener = SimpleNamespace(close=lambda: None)
    registered_codes = []
    from brain import local_claim

    monkeypatch.setattr(
        local_claim,
        "register_claim_code",
        lambda code, ttl: registered_codes.append((code, ttl)),
    )
    monkeypatch.setattr(personal_cli, "_bind_listener", lambda *_: listener)

    def token_urlsafe(length):
        return "owner-secret-token" if length == 32 else "one-time-claim-code"

    monkeypatch.setattr(personal_cli.secrets, "token_urlsafe", token_urlsafe)
    monkeypatch.setattr(personal_cli.webbrowser, "open", opened_urls.append)
    passed_urls = []

    def run_server(host, port, server_listener, open_url):
        assert (host, port, server_listener) == ("127.0.0.1", 8765, listener)
        assert opened_urls == []
        passed_urls.append(open_url)
        return True

    monkeypatch.setattr(personal_cli, "_run_uvicorn", run_server)

    data_dir = tmp_path / "personal"
    with patch.dict(os.environ, {}, clear=False):
        assert personal_cli.main(["serve", "--data-dir", str(data_dir), "--port", "8765"]) == 0
    output = capsys.readouterr().out
    token = (data_dir / "owner_token").read_text(encoding="utf-8")

    assert "Open Brain is running at http://127.0.0.1:8765" in output
    assert f"Your data stays in {data_dir}" in output
    assert token not in output
    assert opened_urls == []
    assert passed_urls == ["http://127.0.0.1:8765/#claim=one-time-claim-code"]
    assert token not in passed_urls[0]
    assert registered_codes == [("one-time-claim-code", 120)]


@pytest.mark.skipif(os.name == "nt", reason="SIGTERM handling is unavailable on Windows")
def test_serve_shuts_down_cleanly_after_sigterm(tmp_path):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]

    api_dir = Path(__file__).resolve().parents[1]
    script = Path(sys.executable).with_name("open-brain")
    command = (
        [str(script)]
        if script.is_file() and os.access(script, os.X_OK)
        else [sys.executable, "-m", "brain.cli"]
    )
    command.extend(
        [
            "serve",
            "--no-open",
            "--port",
            str(port),
            "--data-dir",
            str(tmp_path / "brain"),
        ]
    )
    environment = os.environ.copy()
    environment["PYTHONPATH"] = os.pathsep.join(
        value for value in (str(api_dir), environment.get("PYTHONPATH", "")) if value
    )
    log_path = tmp_path / "server.log"

    with log_path.open("w+") as logs:
        process = subprocess.Popen(
            command,
            cwd=tmp_path,
            env=environment,
            stdout=logs,
            stderr=subprocess.STDOUT,
        )
        try:
            deadline = time.monotonic() + 10
            ready = False
            while time.monotonic() < deadline:
                if process.poll() is not None:
                    break
                try:
                    with urllib.request.urlopen(
                        f"http://127.0.0.1:{port}/health/live", timeout=0.5
                    ) as response:
                        ready = response.status == 200
                except (OSError, urllib.error.URLError):
                    pass
                if ready:
                    break
                time.sleep(0.05)
            if not ready:
                logs.flush()
                logs.seek(0)
                pytest.fail(f"Server did not become ready. Output:\n{logs.read()}")

            process.send_signal(signal.SIGTERM)
            try:
                return_code = process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
                logs.flush()
                logs.seek(0)
                pytest.fail(f"Server did not shut down within 10 seconds. Output:\n{logs.read()}")
            assert return_code == 0
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=5)


def test_serve_port_in_use_exits_without_opening_browser_or_creating_data(
    tmp_path, monkeypatch, capsys
):
    data_dir = tmp_path / "brain"
    opened_urls = []
    monkeypatch.setattr(personal_cli.webbrowser, "open", opened_urls.append)
    monkeypatch.setattr(
        personal_cli, "_run_uvicorn", lambda *_: pytest.fail("server should not start")
    )

    with socket.socket() as occupied:
        occupied.bind(("127.0.0.1", 0))
        occupied.listen()
        port = occupied.getsockname()[1]
        result = personal_cli.main(
            [
                "serve",
                "--data-dir",
                str(data_dir),
                "--port",
                str(port),
            ]
        )

    assert result == 2
    assert "port in use" in capsys.readouterr().err
    assert opened_urls == []
    assert not data_dir.exists()


@pytest.mark.skipif(
    os.name != "posix" or sys.platform == "cygwin",
    reason="SO_REUSEADDR setup applies to POSIX sockets outside Cygwin",
)
def test_bind_listener_sets_reuseaddr_before_bind(monkeypatch):
    events = []

    class FakeListener:
        def setsockopt(self, level, option, value):
            events.append(("setsockopt", level, option, value))

        def bind(self, address):
            events.append(("bind", address))

        def listen(self, backlog):
            events.append(("listen", backlog))

        def close(self):
            events.append(("close",))

    listener = FakeListener()
    monkeypatch.setattr(personal_cli.socket, "socket", lambda *_: listener)

    assert personal_cli._bind_listener("127.0.0.1", 8765) is listener
    assert events == [
        ("setsockopt", socket.SOL_SOCKET, socket.SO_REUSEADDR, 1),
        ("bind", ("127.0.0.1", 8765)),
        ("listen", 2048),
    ]


def test_serve_formats_ipv6_loopback_startup_url(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(
        personal_cli, "_bind_listener", lambda *_: SimpleNamespace(close=lambda: None)
    )
    monkeypatch.setattr(personal_cli, "_run_uvicorn", lambda *_: True)
    assert (
        personal_cli.main(
            ["serve", "--host", "::1", "--no-open", "--data-dir", str(tmp_path / "brain")]
        )
        == 0
    )
    assert "Open Brain is running at http://[::1]:8000" in capsys.readouterr().out


def test_mcp_redirects_startup_output_away_from_protocol_stdout(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(
        personal_cli,
        "_initialize_storage",
        lambda: print("startup diagnostic"),
    )
    monkeypatch.setitem(
        sys.modules,
        "brain.mcp_server",
        SimpleNamespace(main=lambda: None),
    )
    args = personal_cli._parser().parse_args(["mcp", "--data-dir", str(tmp_path / "brain")])

    assert personal_cli._run_mcp(args) == 0
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "startup diagnostic" in captured.err


def test_frontend_resolution_prefers_env_then_packaged_then_repo(tmp_path, monkeypatch):
    app_main = importlib.import_module("brain.main")
    fake_file = tmp_path / "repo" / "api" / "brain" / "main.py"
    fake_file.parent.mkdir(parents=True)
    fake_file.touch()
    package_dir = fake_file.parent / "_console"
    repository_dir = fake_file.parents[2] / "web" / "dist"
    env_dir = tmp_path / "external-console"
    for directory in (package_dir, repository_dir, env_dir):
        directory.mkdir(parents=True)
        (directory / "index.html").write_text("<html></html>", encoding="utf-8")

    monkeypatch.setattr(app_main, "__file__", str(fake_file))
    monkeypatch.setenv("BRAIN_FRONTEND_DIR", str(env_dir))
    assert app_main.resolve_frontend_dir() == env_dir.resolve()

    monkeypatch.setenv("BRAIN_FRONTEND_DIR", str(tmp_path / "missing-console"))
    assert app_main.resolve_frontend_dir() == package_dir.resolve()

    (package_dir / "index.html").unlink()
    assert app_main.resolve_frontend_dir() == repository_dir.resolve()

    (repository_dir / "index.html").unlink()
    assert app_main.resolve_frontend_dir() is None
