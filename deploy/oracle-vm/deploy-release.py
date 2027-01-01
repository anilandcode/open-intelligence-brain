#!/usr/bin/python3 -I
import argparse
import fcntl
import http.client
import json
import os
import pwd
import re
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path

APP = Path("/home/ubuntu/brain")
APP_USER = "ubuntu"
SERVICES = ("brain-api", "brain-worker")
PORT = 8000
PG_PORT = 5433
DB = "brain"
BACKUPS = Path("/home/ubuntu/backups")
STATE = Path("/var/lib/open-brain-deploy")
READINESS_TIMEOUT = 360
MAX_UPLOAD = 200 * 1024 * 1024

RUNUSER = "/usr/sbin/runuser"
SYSTEMCTL = "/usr/bin/systemctl"
GIT = "/usr/bin/git"
CHOWN = "/usr/bin/chown"


def run(*args, capture=False, stdout=None):
    result = subprocess.run(
        args,
        check=True,
        stdout=subprocess.PIPE if capture else stdout,
        stderr=subprocess.PIPE if capture else None,
        text=capture,
    )
    return result.stdout if capture else None


def as_user(user, *args, capture=False, stdout=None):
    return run(RUNUSER, "-u", user, "--", *args, capture=capture, stdout=stdout)


def request_json(connection, path):
    connection.request("GET", path, headers={"Accept": "application/json"})
    response = connection.getresponse()
    if response.status != 200:
        raise ValueError(f"{path}: HTTP {response.status}")
    return json.loads(response.read())


def probe():
    connection = http.client.HTTPConnection("127.0.0.1", PORT, timeout=5)
    try:
        for path, status in (("/health/live", "ok"), ("/health/ready", "ready")):
            if request_json(connection, path)["status"] != status:
                raise ValueError(f"{path}: expected status {status}")
        schema = request_json(connection, "/openapi.json")
        version, paths = schema["info"]["version"], schema["paths"]
        if not isinstance(version, str) or not isinstance(paths, dict) or not paths:
            raise ValueError("Invalid OpenAPI version or paths")
        return version, len(paths)
    finally:
        connection.close()


def wait_for_release(expected):
    deadline = time.monotonic() + READINESS_TIMEOUT
    while True:
        try:
            for service in SERVICES:
                run(SYSTEMCTL, "is-active", "--quiet", service)
            actual = probe()
            if actual == expected:
                return
            raise ValueError(f"expected version/paths {expected}, got {actual}")
        except (
            OSError,
            http.client.HTTPException,
            subprocess.CalledProcessError,
            KeyError,
            TypeError,
            ValueError,
        ) as error:
            if time.monotonic() >= deadline:
                raise RuntimeError(f"Release check failed: {error}") from error
            time.sleep(3)


def read_upload(directory):
    archive_path = directory / "upload.tar"
    total = 0
    with archive_path.open("xb") as archive_file:
        while chunk := sys.stdin.buffer.read(1024 * 1024):
            total += len(chunk)
            if total > MAX_UPLOAD:
                raise ValueError(f"Upload exceeds the {MAX_UPLOAD}-byte limit")
            archive_file.write(chunk)

    payload = directory / "payload"
    payload.mkdir()
    try:
        with tarfile.open(archive_path, mode="r:") as archive:
            members = archive.getmembers()
            seen = set()
            bundle_members = []
            index_members = []
            for member in members:
                name = member.name
                if (
                    not name
                    or name.startswith("/")
                    or "\\" in name
                    or any(
                        part in ("", ".", "..") for part in name.rstrip("/").split("/")
                    )
                ):
                    raise ValueError(f"Invalid archive member: {name!r}")
                if name in seen:
                    raise ValueError(f"Duplicate archive member: {name}")
                seen.add(name)
                if name == "release.bundle":
                    if not member.isfile():
                        raise ValueError("release.bundle must be a regular file")
                    bundle_members.append(member)
                elif name == "dist" and member.isdir():
                    continue
                elif name.startswith("dist/"):
                    if not (member.isfile() or member.isdir()):
                        raise ValueError(f"Unsupported dist member type: {name}")
                    if name == "dist/index.html" and member.isfile():
                        index_members.append(member)
                else:
                    raise ValueError(f"Unexpected archive member: {name}")
            if len(bundle_members) != 1:
                raise ValueError("Upload must contain exactly one release.bundle")
            if len(index_members) != 1:
                raise ValueError("Upload must contain dist/index.html")
            archive.extractall(path=payload, members=members, filter="data")
    except tarfile.TarError as error:
        raise ValueError(f"Invalid upload tar: {error}") from error

    return payload, payload / "release.bundle", payload / "dist"


def current_commit():
    return as_user(
        APP_USER,
        GIT,
        "-C",
        str(APP),
        "rev-parse",
        "HEAD",
        capture=True,
    ).strip()


def take_backup(version):
    BACKUPS.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    backup_path = BACKUPS / f"brain-pre-{version}-{stamp}.dump"
    owner = pwd.getpwnam(APP_USER)
    descriptor = os.open(backup_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, "wb") as backup_file:
            run(
                RUNUSER,
                "-u",
                "postgres",
                "--",
                "pg_dump",
                "-p",
                str(PG_PORT),
                "-Fc",
                DB,
                stdout=backup_file,
            )
            backup_file.flush()
            os.fsync(backup_file.fileno())
        if backup_path.stat().st_size == 0:
            raise RuntimeError("pg_dump produced an empty backup")
        os.chown(backup_path, owner.pw_uid, owner.pw_gid)
        os.chmod(backup_path, 0o600)
    except Exception:
        backup_path.unlink(missing_ok=True)
        raise
    return backup_path


def copy_bundle_for_app(bundle):
    owner = pwd.getpwnam(APP_USER)
    directory = tempfile.mkdtemp(prefix=".oib-deploy-", dir=APP)
    try:
        directory_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            info = os.fstat(directory_fd)
            if info.st_uid != os.geteuid() or os.listdir(directory_fd):
                raise ValueError(
                    f"Refusing to use tampered bundle directory {directory}"
                )
            bundle_fd = os.open(
                "release.bundle",
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                0o600,
                dir_fd=directory_fd,
            )
            with (
                os.fdopen(bundle_fd, "wb") as destination,
                open(bundle, "rb") as source,
            ):
                shutil.copyfileobj(source, destination)
                os.fchmod(destination.fileno(), 0o600)
                os.fchown(destination.fileno(), owner.pw_uid, owner.pw_gid)
            os.fchmod(directory_fd, 0o700)
            os.fchown(directory_fd, owner.pw_uid, owner.pw_gid)
        finally:
            os.close(directory_fd)
        return directory, Path(directory) / "release.bundle"
    except Exception:
        shutil.rmtree(directory, ignore_errors=True)
        raise


def release_version(commit):
    contents = as_user(
        APP_USER,
        GIT,
        "-C",
        str(APP),
        "show",
        f"{commit}:api/pyproject.toml",
        capture=True,
    )
    match = re.search(r'(?m)^version\s*=\s*"([^"]+)"\s*$', contents)
    return match.group(1) if match else None


def checkout(commit):
    as_user(
        APP_USER,
        GIT,
        "-C",
        str(APP),
        "checkout",
        "--quiet",
        "--detach",
        commit,
    )


def install_api():
    as_user(
        APP_USER,
        str(APP / "api/.venv/bin/python"),
        "-m",
        "pip",
        "install",
        "--quiet",
        "-e",
        str(APP / "api"),
    )


def remove_path(path):
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.exists():
        shutil.rmtree(path)


def own_tree(path):
    run(CHOWN, "-R", f"{APP_USER}:{APP_USER}", str(path))


def stage_frontend(source_dist):
    web = APP / "web"
    if not web.is_dir() or not (web / "dist").is_dir():
        raise RuntimeError("Expected the existing web/dist directory")
    temporary = Path(tempfile.mkdtemp(prefix=".dist-stage-", dir=web))
    staged_dist = temporary / "dist"
    try:
        shutil.copytree(source_dist, staged_dist)
        own_tree(staged_dist)
        return temporary, staged_dist
    except Exception:
        shutil.rmtree(temporary, ignore_errors=True)
        raise


def install_frontend(staged_dist, rollback_state):
    web = APP / "web"
    dist = web / "dist"
    rollback = web / "dist.rollback"
    remove_path(rollback)
    os.replace(dist, rollback)
    rollback_state["ready"] = True
    own_tree(rollback)
    os.replace(staged_dist, dist)
    own_tree(dist)


def restore_frontend(rollback_ready):
    web = APP / "web"
    dist = web / "dist"
    rollback = web / "dist.rollback"
    if rollback_ready and (rollback.exists() or rollback.is_symlink()):
        remove_path(dist)
        os.replace(rollback, dist)
        own_tree(dist)


def restart():
    run(SYSTEMCTL, "restart", *SERVICES)


def deploy(version, commit, paths):
    STATE.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (STATE / "deploy.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with tempfile.TemporaryDirectory(dir=STATE) as upload_dir:
            _, bundle, source_dist = read_upload(Path(upload_dir))

            for service in SERVICES:
                run(SYSTEMCTL, "is-active", "--quiet", service)
            previous = current_commit()
            baseline = probe()
            backup_path = take_backup(version)

            temporary = None
            rollback_state = {"ready": False}
            try:
                temporary, staged_dist = stage_frontend(source_dist)
                ref = f"refs/oib-release/{version}"
                bundle_directory, app_bundle = copy_bundle_for_app(bundle)
                try:
                    as_user(
                        APP_USER,
                        GIT,
                        "-C",
                        str(APP),
                        "fetch",
                        "--quiet",
                        str(app_bundle),
                        ref,
                    )
                finally:
                    shutil.rmtree(bundle_directory, ignore_errors=True)

                as_user(
                    APP_USER,
                    GIT,
                    "-C",
                    str(APP),
                    "cat-file",
                    "-e",
                    f"{commit}^{{commit}}",
                )
                if release_version(commit) != version[1:]:
                    raise ValueError(
                        f"Commit {commit} does not declare version {version[1:]}"
                    )

                checkout(commit)
                install_api()
                install_frontend(staged_dist, rollback_state)
                restart()
                wait_for_release((version[1:], paths))
                print(
                    f"Deployed {version} ({paths} OpenAPI paths); previous commit: "
                    f"{previous}; backup: {backup_path}"
                )
            except (Exception, KeyboardInterrupt) as deploy_error:
                try:
                    checkout(previous)
                    install_api()
                    restore_frontend(rollback_state["ready"])
                    restart()
                    wait_for_release(baseline)
                except (Exception, KeyboardInterrupt) as rollback_error:
                    raise RuntimeError(
                        f"Deploy failed: {deploy_error}; ROLLBACK FAILED: "
                        f"{rollback_error}. Database migrations are not undone. "
                        f"Backup: {backup_path}"
                    ) from rollback_error
                raise RuntimeError(
                    f"Deploy failed: {deploy_error}; rolled back to {previous}. "
                    f"Database migrations are not undone. Backup: {backup_path}"
                ) from deploy_error
            finally:
                if temporary is not None:
                    shutil.rmtree(temporary, ignore_errors=True)


def interrupt(signum, _frame):
    raise KeyboardInterrupt(f"Signal {signum}")


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Install a versioned Brain release from stdin"
    )
    parser.add_argument("version")
    parser.add_argument("commit")
    parser.add_argument("paths")
    args = parser.parse_args(argv)
    if (
        not re.fullmatch(r"v\d+\.\d+\.\d+", args.version)
        or not re.fullmatch(r"[0-9a-f]{40}", args.commit)
        or not re.fullmatch(r"\d+", args.paths)
        or int(args.paths) < 1
    ):
        parser.error("invalid release metadata")

    for sig in (signal.SIGHUP, signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, interrupt)
    try:
        deploy(args.version, args.commit, int(args.paths))
    except (
        OSError,
        http.client.HTTPException,
        subprocess.CalledProcessError,
        KeyError,
        TypeError,
        ValueError,
        RuntimeError,
        KeyboardInterrupt,
    ) as error:
        sys.exit(str(error))


if __name__ == "__main__":
    main()
