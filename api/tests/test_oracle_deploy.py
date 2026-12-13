import importlib.util
import json
import os
import shutil
import subprocess
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

import pytest

DEPLOY_DIR = Path(__file__).resolve().parents[2] / "deploy" / "oracle-vm"
SPEC = importlib.util.spec_from_file_location("oracle_deploy", DEPLOY_DIR / "deploy-release.py")
DEPLOY = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(DEPLOY)
OLD_IMAGE = "sha256:" + "a" * 64
NEW_IMAGE = "sha256:" + "b" * 64
COMMIT = "c" * 40


@pytest.fixture
def target(tmp_path, monkeypatch):
    release_env = tmp_path / "release.env"
    release_env.write_text(f"BRAIN_RELEASE_IMAGE={OLD_IMAGE}\n")
    state = {
        "image": OLD_IMAGE,
        "restarts": [],
        "tags": [],
        "candidate_version": "2.4.0",
        "candidate_paths": 98,
        "candidate_ready": True,
    }

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            old = state["image"] == OLD_IMAGE
            payload = {
                "/health/live": {"status": "ok"},
                "/health/ready": {
                    "status": "ready" if old or state["candidate_ready"] else "not ready"
                },
                "/openapi.json": {
                    "info": {"version": "1.1.0" if old else state["candidate_version"]},
                    "paths": {
                        f"/path/{i}": {"get": {}, "post": {}}
                        for i in range(66 if old else state["candidate_paths"])
                    },
                },
            }[self.path]
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps(payload).encode())

        def log_message(self, *_args):
            pass

    def run(command, *args, capture=False):
        if command == DEPLOY.DOCKER:
            match args:
                case ("inspect", "--type", "container", "--format", "{{.Image}}", "open-brain"):
                    assert capture
                    return state["image"] + "\n"
                case ("build", "--tag", tag, *_options, "-"):
                    assert tag == f"open-brain:v2.4.0-{COMMIT}"
                    assert state["image"] == OLD_IMAGE
                    return
                case ("image", "inspect", "--format", "{{.Id}}", tag):
                    assert capture and tag == f"open-brain:v2.4.0-{COMMIT}"
                    return NEW_IMAGE + "\n"
                case ("tag", source, name):
                    state["tags"].append((source, name))
                    return
        if command == DEPLOY.SYSTEMCTL:
            if args == ("is-active", "--quiet", "open-brain"):
                return
            if args == ("restart", "open-brain"):
                state["image"] = (
                    release_env.read_text().strip().removeprefix("BRAIN_RELEASE_IMAGE=")
                )
                state["restarts"].append(state["image"])
                return
        raise AssertionError((command, args))

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        monkeypatch.setattr(DEPLOY, "STATE", tmp_path)
        monkeypatch.setattr(DEPLOY, "PORT", server.server_port)
        monkeypatch.setattr(DEPLOY, "READINESS_TIMEOUT", 0)
        monkeypatch.setattr(DEPLOY, "run", run)
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            yield state, release_env
        finally:
            server.shutdown()
            thread.join()


def test_verified_release_keeps_previous_image(target, capsys):
    state, release_env = target
    DEPLOY.deploy("v2.4.0", COMMIT, 98, "")
    assert state["restarts"] == [NEW_IMAGE]
    assert state["tags"] == [(OLD_IMAGE, "open-brain:rollback")]
    assert release_env.read_text() == f"BRAIN_RELEASE_IMAGE={NEW_IMAGE}\n"
    assert "Deployed v2.4.0 (98 OpenAPI paths)" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("failed_check", "actual", "error"),
    [
        ("candidate_version", "2.3.0", "expected version/paths"),
        ("candidate_paths", 97, "expected version/paths"),
        ("candidate_ready", False, "/health/ready"),
    ],
)
def test_failed_release_check_restores_verified_previous_image(target, failed_check, actual, error):
    state, release_env = target
    state[failed_check] = actual
    with pytest.raises(RuntimeError, match=rf"{error}.*rollback verified for .*1\.1\.0.*66"):
        DEPLOY.deploy("v2.4.0", COMMIT, 98, "")
    assert state["restarts"] == [NEW_IMAGE, OLD_IMAGE]
    assert release_env.read_text() == f"BRAIN_RELEASE_IMAGE={OLD_IMAGE}\n"


def test_dry_run_resolves_pinned_archive_without_ssh(tmp_path):
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=tmp_path, text=True).strip()

    git("init", "-q")
    (tmp_path / "api").mkdir()
    (tmp_path / "api" / "pyproject.toml").write_text('[project]\nversion = "2.4.0"\n')
    git("add", "api/pyproject.toml")
    git("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "fixture")
    commit = git("rev-parse", "HEAD")
    deploy_dir = tmp_path / "deploy" / "oracle-vm"
    deploy_dir.mkdir(parents=True)
    shutil.copy(DEPLOY_DIR / "release.sh", deploy_dir)
    (deploy_dir / "releases.tsv").write_text(f"v2.4.0 {commit} 98\n")
    ssh = tmp_path / "ssh"
    ssh.write_text("#!/bin/sh\nexit 23\n")
    ssh.chmod(0o755)

    result = subprocess.run(
        ["bash", str(deploy_dir / "release.sh"), "v2.4.0"],
        check=True,
        capture_output=True,
        text=True,
        env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"},
    )
    assert f"--dry-run: v2.4.0 ({commit}), expecting 98 OpenAPI paths" in result.stdout
    assert "Source archive verified; no SSH, build, or service changes." in result.stdout
