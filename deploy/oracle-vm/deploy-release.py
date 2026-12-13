#!/usr/bin/python3 -I
import argparse
import fcntl
import http.client
import json
import re
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

DOCKER = "/usr/bin/docker"
SYSTEMCTL = "/usr/bin/systemctl"
SERVICE = "open-brain"
STATE = Path("/etc/open-brain")
PORT = 8080
IMAGE_ID = r"sha256:[0-9a-f]{64}"
READINESS_TIMEOUT = 360


def run(*args, capture=False):
    return subprocess.run(args, check=True, text=True, capture_output=capture).stdout


def running_image():
    return run(
        DOCKER,
        "inspect",
        "--type",
        "container",
        "--format",
        "{{.Image}}",
        SERVICE,
        capture=True,
    ).strip()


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


def wait_for_release(image, expected):
    deadline = time.monotonic() + READINESS_TIMEOUT
    while True:
        try:
            if running_image() != image:
                raise ValueError("Container is not using the selected image")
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


def select_image(image):
    with tempfile.NamedTemporaryFile(mode="w", dir=STATE, delete=False) as handle:
        temp = Path(handle.name)
        try:
            handle.write(f"BRAIN_RELEASE_IMAGE={image}\n")
            handle.close()
            temp.replace(STATE / "release.env")
        finally:
            temp.unlink(missing_ok=True)


def restart():
    run(SYSTEMCTL, "restart", SERVICE)


def deploy(version, commit, paths, google_client_id):
    with (STATE / "deploy.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        run(SYSTEMCTL, "is-active", "--quiet", SERVICE)
        previous = running_image()
        if not re.fullmatch(IMAGE_ID, previous):
            raise ValueError("Could not identify the running image")
        if (
            STATE / "release.env"
        ).read_text().strip() != f"BRAIN_RELEASE_IMAGE={previous}":
            raise ValueError(
                "release.env must select the running image ID before deployment"
            )
        baseline = probe()

        tag = f"open-brain:{version}-{commit}"
        run(
            DOCKER,
            "build",
            "--tag",
            tag,
            "--label",
            f"org.opencontainers.image.revision={commit}",
            "--label",
            f"org.opencontainers.image.version={version[1:]}",
            "--build-arg",
            f"VITE_GOOGLE_CLIENT_ID={google_client_id}",
            "-",
        )
        candidate = run(
            DOCKER, "image", "inspect", "--format", "{{.Id}}", tag, capture=True
        ).strip()
        if not re.fullmatch(IMAGE_ID, candidate):
            raise ValueError("Could not identify the built image")
        expected = (version[1:], paths)
        if candidate == previous:
            wait_for_release(candidate, expected)
            print(f"{version} already running and verified ({paths} OpenAPI paths)")
            return

        run(DOCKER, "tag", previous, "open-brain:rollback")
        try:
            select_image(candidate)
            restart()
            wait_for_release(candidate, expected)
        except (Exception, KeyboardInterrupt) as error:
            try:
                select_image(previous)
                restart()
                wait_for_release(previous, baseline)
            except (Exception, KeyboardInterrupt) as rollback_error:
                raise RuntimeError(
                    f"Deploy failed: {error}; ROLLBACK FAILED: {rollback_error}. "
                    f"Recover {previous} and check the service/database."
                ) from rollback_error
            raise RuntimeError(
                f"Deploy failed: {error}; rollback verified for {baseline}"
            ) from error
        print(f"Deployed {version} ({paths} OpenAPI paths); previous image: {previous}")


def interrupt(signum, _frame):
    raise KeyboardInterrupt(f"Signal {signum}")


def main():
    parser = argparse.ArgumentParser(
        description="Install a versioned Brain archive from stdin"
    )
    parser.add_argument("version")
    parser.add_argument("commit")
    parser.add_argument("paths", type=int)
    parser.add_argument("google_client_id")
    args = parser.parse_args()
    if (
        not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", args.version)
        or not re.fullmatch(r"[0-9a-f]{40}", args.commit)
        or args.paths < 1
        or not re.fullmatch(
            r"[A-Za-z0-9-]+\.apps\.googleusercontent\.com|none", args.google_client_id
        )
    ):
        parser.error("invalid release metadata")
    for sig in (signal.SIGHUP, signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, interrupt)
    try:
        deploy(
            args.version,
            args.commit,
            args.paths,
            "" if args.google_client_id == "none" else args.google_client_id,
        )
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
