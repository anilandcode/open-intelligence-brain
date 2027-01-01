import importlib.util
import io
import json
import os
import shutil
import subprocess
import tarfile
from pathlib import Path
from types import SimpleNamespace

import pytest

DEPLOY_DIR = Path(__file__).resolve().parents[2] / "deploy" / "oracle-vm"
SPEC = importlib.util.spec_from_file_location("oracle_deploy", DEPLOY_DIR / "deploy-release.py")
DEPLOY = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(DEPLOY)
COMMIT = "c" * 40
PREVIOUS = "a" * 40
VERSION = "v2.4.0"


def make_upload(entries=None):
    entries = entries or [
        ("release.bundle", b"git bundle fixture"),
        ("dist/index.html", b"new frontend"),
    ]
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w") as archive:
        for name, contents in entries:
            member = tarfile.TarInfo(name)
            member.size = len(contents)
            archive.addfile(member, io.BytesIO(contents))
    return output.getvalue()


def set_upload(monkeypatch, entries=None):
    monkeypatch.setattr(
        DEPLOY.sys,
        "stdin",
        io.TextIOWrapper(io.BytesIO(make_upload(entries))),
    )


@pytest.fixture
def target(tmp_path, monkeypatch):
    monkeypatch.setattr(
        DEPLOY.pwd,
        "getpwnam",
        lambda _name: SimpleNamespace(pw_uid=os.getuid(), pw_gid=os.getgid()),
    )
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    backups = tmp_path / "backups"
    app = tmp_path / "brain"
    web = app / "web"
    (web / "dist").mkdir(parents=True)
    (web / "dist" / "index.html").write_text("previous frontend")
    (web / "dist.rollback").mkdir()
    (web / "dist.rollback" / "stale").write_text("older frontend")
    (app / "api").mkdir()

    state = {
        "events": [],
        "commit": PREVIOUS,
        "baseline_probe": ("2.3.0", 98),
        "candidate_probe": ("2.4.0", 100),
        "rollback_probe": None,
        "rolled_back": False,
        "release_version": "2.4.0",
        "candidate_ready": True,
        "backup_fails": False,
    }

    def run(*args, capture=False, stdout=None):
        command = tuple(str(arg) for arg in args)
        if command[0] == DEPLOY.RUNUSER:
            user = command[2]
            inner = command[4:]
            if user == "postgres":
                assert inner == ("pg_dump", "-p", "5433", "-Fc", "brain")
                state["events"].append("backup")
                if state["backup_fails"]:
                    raise subprocess.CalledProcessError(1, command)
                stdout.write(b"custom-format dump")
                return None
            assert user == DEPLOY.APP_USER
            if inner[0] == DEPLOY.GIT:
                action = inner[3]
                if action == "rev-parse":
                    return state["commit"] + "\n"
                if action == "fetch":
                    state["events"].append("fetch")
                    return None
                if action == "cat-file":
                    return None
                if action == "show":
                    return f'version = "{state["release_version"]}"\n'
                if action == "checkout":
                    if inner[-1] == PREVIOUS and state["commit"] == COMMIT:
                        state["rolled_back"] = True
                    state["commit"] = inner[-1]
                    state["events"].append(f"checkout:{state['commit']}")
                    return None
            if inner[1:3] == ("-m", "pip"):
                state["events"].append("pip")
                return None
            raise AssertionError(command)
        if command[0] == DEPLOY.SYSTEMCTL:
            if command[1:3] == ("is-active", "--quiet"):
                assert command[3] in DEPLOY.SERVICES
                return None
            if command[1] == "restart":
                assert command[2:] == DEPLOY.SERVICES
                state["events"].append("restart")
                return None
        if command[0] == DEPLOY.CHOWN:
            return None
        raise AssertionError(command)

    def probe():
        if state["commit"] == COMMIT:
            if not state["candidate_ready"]:
                raise ValueError("/health/ready: not ready")
            return state["candidate_probe"]
        if state["commit"] == PREVIOUS:
            if state["rolled_back"] and state["rollback_probe"]:
                return state["rollback_probe"]
            return state["baseline_probe"]
        raise AssertionError(state["commit"])

    monkeypatch.setattr(DEPLOY, "APP", app)
    monkeypatch.setattr(DEPLOY, "STATE", state_dir)
    monkeypatch.setattr(DEPLOY, "BACKUPS", backups)
    monkeypatch.setattr(DEPLOY, "run", run)
    monkeypatch.setattr(DEPLOY, "probe", probe)
    monkeypatch.setattr(DEPLOY, "READINESS_TIMEOUT", 0)
    return {
        "state": state,
        "app": app,
        "backups": backups,
        "state_dir": state_dir,
        "web": web,
    }


def test_bundle_copy_is_private_to_app_user(target, tmp_path):
    bundle = tmp_path / "upload.bundle"
    bundle.write_bytes(b"git bundle fixture")

    directory, app_bundle = DEPLOY.copy_bundle_for_app(bundle)

    assert Path(directory).parent == target["app"]
    assert app_bundle.read_bytes() == b"git bundle fixture"
    assert app_bundle.stat().st_mode & 0o777 == 0o600
    assert Path(directory).stat().st_mode & 0o777 == 0o700


def test_bundle_copy_refuses_preplaced_symlink(target, tmp_path, monkeypatch):
    bundle = tmp_path / "upload.bundle"
    bundle.write_bytes(b"git bundle fixture")
    victim = tmp_path / "victim"
    victim.write_text("do not overwrite")
    planted = target["app"] / ".oib-deploy-planted"

    def planted_mkdtemp(prefix, dir):
        planted.mkdir(mode=0o700)
        (planted / "release.bundle").symlink_to(victim)
        return str(planted)

    monkeypatch.setattr(DEPLOY.tempfile, "mkdtemp", planted_mkdtemp)

    with pytest.raises(ValueError, match="tampered"):
        DEPLOY.copy_bundle_for_app(bundle)

    assert victim.read_text() == "do not overwrite"
    assert not planted.exists()


def test_bundle_copy_does_not_follow_symlink_at_create(target, tmp_path, monkeypatch):
    bundle = tmp_path / "upload.bundle"
    bundle.write_bytes(b"git bundle fixture")
    victim = tmp_path / "victim"
    victim.write_text("do not overwrite")
    real_listdir = DEPLOY.os.listdir

    def racing_listdir(path):
        entries = real_listdir(path)
        os.symlink(victim, "release.bundle", dir_fd=path)
        return entries

    monkeypatch.setattr(DEPLOY.os, "listdir", racing_listdir)

    with pytest.raises(FileExistsError):
        DEPLOY.copy_bundle_for_app(bundle)

    assert victim.read_text() == "do not overwrite"
    assert not list(target["app"].glob(".oib-deploy-*"))


def test_bundle_copy_refuses_symlinked_directory(target, tmp_path, monkeypatch):
    bundle = tmp_path / "upload.bundle"
    bundle.write_bytes(b"git bundle fixture")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    swapped = target["app"] / ".oib-deploy-swapped"
    swapped.symlink_to(elsewhere)
    monkeypatch.setattr(DEPLOY.tempfile, "mkdtemp", lambda prefix, dir: str(swapped))

    with pytest.raises(OSError):
        DEPLOY.copy_bundle_for_app(bundle)

    assert not list(elsewhere.iterdir())


def test_success_backs_up_first_and_keeps_previous_dist(target, monkeypatch, capsys):
    set_upload(monkeypatch)

    DEPLOY.deploy(VERSION, COMMIT, 100)

    events = target["state"]["events"]
    assert events == [
        "backup",
        "fetch",
        f"checkout:{COMMIT}",
        "pip",
        "restart",
    ]
    assert (target["web"] / "dist.rollback" / "index.html").read_text() == ("previous frontend")
    assert not (target["web"] / "dist.rollback" / "stale").exists()
    assert (target["web"] / "dist" / "index.html").read_text() == "new frontend"
    backup = next(target["backups"].glob("brain-pre-v2.4.0-*.dump"))
    assert backup.read_bytes() == b"custom-format dump"
    assert backup.stat().st_mode & 0o777 == 0o600
    assert "Deployed v2.4.0 (100 OpenAPI paths)" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("version", "commit", "paths"),
    [
        ("2.4.0", COMMIT, "100"),
        (VERSION, "not-a-commit", "100"),
        (VERSION, COMMIT, "0"),
    ],
)
def test_bad_arguments_are_rejected_before_commands(target, monkeypatch, version, commit, paths):
    monkeypatch.setattr(DEPLOY.sys, "stdin", io.TextIOWrapper(io.BytesIO(b"")))

    with pytest.raises(SystemExit) as error:
        DEPLOY.main([version, commit, paths])

    assert error.value.code == 2
    assert target["state"]["events"] == []


@pytest.mark.parametrize("unexpected", ["../x", "api/evil.py"])
def test_archive_members_outside_bundle_and_dist_are_rejected(target, monkeypatch, unexpected):
    set_upload(
        monkeypatch,
        [
            ("release.bundle", b"git bundle fixture"),
            ("dist/index.html", b"new frontend"),
            (unexpected, b"not allowed"),
        ],
    )

    with pytest.raises(ValueError, match="Invalid archive member|Unexpected archive"):
        DEPLOY.deploy(VERSION, COMMIT, 100)

    assert target["state"]["events"] == []
    assert (target["web"] / "dist" / "index.html").read_text() == "previous frontend"


@pytest.mark.parametrize("failure", ["version", "paths", "readiness"])
def test_failed_readiness_rolls_back_in_order(target, monkeypatch, failure):
    set_upload(monkeypatch)
    if failure == "version":
        target["state"]["candidate_probe"] = ("2.3.0", 100)
    elif failure == "paths":
        target["state"]["candidate_probe"] = ("2.4.0", 99)
    else:
        target["state"]["candidate_ready"] = False

    with pytest.raises(RuntimeError, match="rolled back to") as error:
        DEPLOY.deploy(VERSION, COMMIT, 100)

    assert target["state"]["events"] == [
        "backup",
        "fetch",
        f"checkout:{COMMIT}",
        "pip",
        "restart",
        f"checkout:{PREVIOUS}",
        "pip",
        "restart",
    ]
    assert (target["web"] / "dist" / "index.html").read_text() == ("previous frontend")
    assert not (target["web"] / "dist.rollback").exists()
    assert "Database migrations are not undone" in str(error.value)


def test_unverified_rollback_reports_failure(target, monkeypatch):
    set_upload(monkeypatch)
    target["state"]["candidate_probe"] = ("2.3.0", 99)
    target["state"]["rollback_probe"] = ("2.0.0", 8)

    with pytest.raises(RuntimeError, match="ROLLBACK FAILED") as error:
        DEPLOY.deploy(VERSION, COMMIT, 100)

    assert "brain-pre-v2.4.0-" in str(error.value)
    assert target["state"]["events"][-3:] == [
        f"checkout:{PREVIOUS}",
        "pip",
        "restart",
    ]


def test_failure_before_frontend_swap_keeps_current_dist(target, monkeypatch):
    set_upload(monkeypatch)
    target["state"]["release_version"] = "2.3.0"

    with pytest.raises(RuntimeError, match="rolled back to"):
        DEPLOY.deploy(VERSION, COMMIT, 100)

    assert (target["web"] / "dist" / "index.html").read_text() == ("previous frontend")
    assert (target["web"] / "dist.rollback" / "stale").read_text() == ("older frontend")


def test_backup_failure_aborts_before_checkout(target, monkeypatch):
    set_upload(monkeypatch)
    target["state"]["backup_fails"] = True

    with pytest.raises(subprocess.CalledProcessError):
        DEPLOY.deploy(VERSION, COMMIT, 100)

    assert target["state"]["events"] == ["backup"]
    assert (target["web"] / "dist" / "index.html").read_text() == "previous frontend"
    assert list(target["backups"].iterdir()) == []


def test_dry_run_resolves_pinned_archive_without_ssh(tmp_path):
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=tmp_path, text=True).strip()

    git("init", "-q")
    (tmp_path / "api").mkdir()
    (tmp_path / "api" / "pyproject.toml").write_text('[project]\nversion = "2.4.0"\n')
    git("add", "api/pyproject.toml")
    git(
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.invalid",
        "commit",
        "-qm",
        "fixture",
    )
    commit = git("rev-parse", "HEAD")
    deploy_dir = tmp_path / "deploy" / "oracle-vm"
    deploy_dir.mkdir(parents=True)
    shutil.copy(DEPLOY_DIR / "release.sh", deploy_dir)
    (deploy_dir / "releases.tsv").write_text(f"v2.4.0 {commit} 100\n")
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
    assert f"--dry-run: v2.4.0 ({commit}), expecting 100 OpenAPI paths" in result.stdout
    assert "Source archive verified; no SSH, build, or service changes." in result.stdout


def test_apply_builds_and_streams_without_network_or_ssh(tmp_path):
    repo = tmp_path / "repo"
    (repo / "api").mkdir(parents=True)
    (repo / "web").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / "api" / "pyproject.toml").write_text('[project]\nversion = "2.4.0"\n')
    (repo / "web" / "package.json").write_text('{"name":"release-fixture"}\n')
    (repo / "web" / "package-lock.json").write_text(
        '{"name":"release-fixture","lockfileVersion":3,"packages":{}}\n'
    )
    (repo / "web" / "index.html").write_text("<main>fixture</main>")
    subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "add",
            "api",
            "web",
        ],
        check=True,
    )
    subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.invalid",
            "commit",
            "-qm",
            "release fixture",
        ],
        check=True,
    )
    commit = subprocess.check_output(
        ["git", "-C", str(repo), "rev-parse", "HEAD"], text=True
    ).strip()
    deploy_dir = repo / "deploy" / "oracle-vm"
    deploy_dir.mkdir(parents=True)
    shutil.copy(DEPLOY_DIR / "release.sh", deploy_dir)
    (deploy_dir / "releases.tsv").write_text(f"v2.4.0 {commit} 100\n")

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    npm_log = tmp_path / "npm.jsonl"
    npm = bin_dir / "npm"
    npm.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, pathlib, sys\n"
        "with open(os.environ['NPM_LOG'], 'a') as log:\n"
        "    log.write(json.dumps({'args': sys.argv[1:], "
        "'client': os.getenv('VITE_GOOGLE_CLIENT_ID'), "
        "'api': os.getenv('VITE_API_URL'), "
        "'console': os.getenv('VITE_CONSOLE_URL'), "
        "'site': os.getenv('VITE_SITE_URL'), "
        "'landing': os.getenv('VITE_SHOW_LANDING'), "
        "'api_token': 'VITE_API_TOKEN' in os.environ}) + '\\n')\n"
        "if sys.argv[1:] == ['run', 'build']:\n"
        "    pathlib.Path('dist').mkdir()\n"
        "    pathlib.Path('dist/index.html').write_text('built console')\n"
    )
    npm.chmod(0o755)
    capture_payload = tmp_path / "payload.tar"
    capture_args = tmp_path / "ssh-args.json"
    ssh = bin_dir / "ssh"
    ssh.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, pathlib, sys\n"
        "pathlib.Path(os.environ['CAPTURE_PAYLOAD']).write_bytes(sys.stdin.buffer.read())\n"
        "pathlib.Path(os.environ['CAPTURE_ARGS']).write_text(json.dumps(sys.argv[1:]))\n"
    )
    ssh.chmod(0o755)
    key_file = tmp_path / "key"
    known_hosts = tmp_path / "known_hosts"
    key_file.write_text("test-only")
    known_hosts.write_text("host-key-fixture")
    env = os.environ.copy()
    env.update(
        {
            "PATH": f"{bin_dir}:{env['PATH']}",
            "ORACLE_SSH_TARGET": "deploy@example.invalid",
            "ORACLE_SSH_KEY_FILE": str(key_file),
            "ORACLE_SSH_KNOWN_HOSTS_FILE": str(known_hosts),
            "VITE_GOOGLE_CLIENT_ID": "test.apps.googleusercontent.com",
            "VITE_API_URL": "https://wrong-api.invalid",
            "VITE_CONSOLE_URL": "https://wrong-console.invalid",
            "VITE_SITE_URL": "https://wrong-site.invalid",
            "VITE_SHOW_LANDING": "true",
            "VITE_API_TOKEN": "must-not-leak",
            "ORACLE_SITE_URL": "https://open-brain-bice.vercel.app",
            "NPM_LOG": str(npm_log),
            "CAPTURE_PAYLOAD": str(capture_payload),
            "CAPTURE_ARGS": str(capture_args),
        }
    )

    subprocess.run(
        ["bash", str(deploy_dir / "release.sh"), "v2.4.0", "--apply"],
        cwd=repo,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )

    npm_runs = [json.loads(line) for line in npm_log.read_text().splitlines()]
    assert [run["args"] for run in npm_runs] == [["ci"], ["run", "build"]]
    assert npm_runs[1] == {
        "args": ["run", "build"],
        "client": "test.apps.googleusercontent.com",
        "api": None,
        "console": None,
        "site": "https://open-brain-bice.vercel.app",
        "landing": None,
        "api_token": False,
    }
    args = json.loads(capture_args.read_text())
    assert args[-7:] == [
        "deploy@example.invalid",
        "sudo",
        "-n",
        "/usr/local/sbin/open-brain-deploy",
        "v2.4.0",
        commit,
        "100",
    ]
    with tarfile.open(capture_payload, mode="r:") as archive:
        assert set(archive.getnames()) == {
            "release.bundle",
            "dist",
            "dist/index.html",
        }
        assert archive.getmember("release.bundle").size > 0
    release_refs = subprocess.check_output(
        [
            "git",
            "-C",
            str(repo),
            "for-each-ref",
            "--format=%(refname)",
            "refs/oib-release/",
        ],
        text=True,
    )
    assert not release_refs.strip()

    env["ORACLE_SITE_URL"] = "https://open-brain-bice.vercel.app/path"
    invalid_site_result = subprocess.run(
        ["bash", str(deploy_dir / "release.sh"), "v2.4.0", "--apply"],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
    )
    assert invalid_site_result.returncode == 2
    assert "Invalid ORACLE_SITE_URL" in invalid_site_result.stderr
    assert len(npm_log.read_text().splitlines()) == 2
