import argparse
import asyncio
import ipaddress
import json
import os
import secrets
import shutil
import socket
import stat
import sys
import threading
import time
import webbrowser
from contextlib import redirect_stdout
from pathlib import Path
from urllib.parse import quote

TOKEN_FILENAME = "owner_token"


def _is_windows() -> bool:
    return os.name == "nt"


def default_data_dir() -> Path:
    configured = os.environ.get("OPEN_BRAIN_HOME")
    return Path(configured).expanduser().resolve() if configured else (Path.home() / ".open-brain")


def personal_env(data_dir: Path | str, host: str, port: int, token: str) -> dict[str, str]:
    data_path = Path(data_dir).expanduser().resolve()
    database_path = quote(str(data_path / "brain.db"), safe="/:")
    url_host = f"[{host}]" if ":" in host and not host.startswith("[") else host
    return {
        "BRAIN_DATABASE_URL": f"sqlite:///{database_path}",
        "BRAIN_OWNER_TOKEN": token,
        "BRAIN_SEED_DEMO": "false",
        "BRAIN_PUBLIC_BASE_URL": f"http://{url_host}:{port}",
        "BRAIN_ENV": "development",
    }


def _prepare_data_dir(data_dir: Path) -> Path:
    path = data_dir.expanduser().resolve()
    existed = path.exists()
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not path.is_dir():
        raise OSError(f"Data directory is not a directory: {path}")
    if existed and not _is_windows() and stat.S_IMODE(path.stat().st_mode) & 0o077:
        print(
            f"Warning: data directory permissions are broader than 0700: {path}",
            file=sys.stderr,
        )
    return path


def _load_or_create_token(data_dir: Path) -> str:
    token_path = data_dir / TOKEN_FILENAME
    try:
        fd = os.open(token_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        pass
    else:
        token = secrets.token_urlsafe(32)
        try:
            if not _is_windows():
                os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as token_file:
                token_file.write(token)
        except Exception:
            token_path.unlink(missing_ok=True)
            raise
        return token

    info = token_path.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise OSError(f"Owner token must be a regular file: {token_path}")
    if not _is_windows() and info.st_mode & 0o077:
        raise PermissionError(
            f"Owner token file is accessible to group or world; fix it with: chmod 600 {token_path}"
        )
    token = token_path.read_text(encoding="utf-8").strip()
    if not token:
        raise OSError(f"Owner token file is empty: {token_path}")
    return token


def _personal_data(data_dir: Path | None) -> tuple[Path, str]:
    path = _prepare_data_dir(data_dir or default_data_dir())
    return path, _load_or_create_token(path)


def _configure_personal_env(data_dir: Path, host: str, port: int, token: str) -> None:
    environment = personal_env(data_dir, host, port, token)
    if "BRAIN_ENV" in os.environ:
        environment["BRAIN_ENV"] = os.environ["BRAIN_ENV"]
    os.environ.update(environment)


def _is_loopback_host(host: str) -> bool:
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _format_url_host(host: str) -> str:
    return f"[{host}]" if ":" in host and not host.startswith("[") else host


def _browser_host(host: str) -> str:
    if host == "0.0.0.0":
        return "127.0.0.1"
    if host == "::":
        return "::1"
    return host


def _open_browser_when_ready(host: str, port: int, url: str) -> None:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        try:
            with socket.create_connection((host, port), timeout=0.25):
                break
        except OSError:
            time.sleep(0.1)
    else:
        return
    time.sleep(0.25)
    try:
        webbrowser.open(url)
    except Exception:
        pass


def _schedule_browser_open(host: str, port: int, token: str) -> None:
    browser_host = _format_url_host(_browser_host(host))
    local_url = f"http://{browser_host}:{port}/#token={quote(token, safe='')}"
    thread = threading.Thread(
        target=_open_browser_when_ready,
        args=(_browser_host(host), port, local_url),
        daemon=True,
    )
    thread.start()


def _run_uvicorn(host: str, port: int) -> None:
    import uvicorn

    uvicorn.run("brain.main:app", host=host, port=port, log_level="info")


def _initialize_storage() -> None:
    from .main import app

    async def initialize():
        async with app.router.lifespan_context(app):
            pass

    asyncio.run(initialize())


def _add_data_dir(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--data-dir", type=Path, default=None, help="Brain data directory")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="open-brain")
    commands = parser.add_subparsers(dest="command", required=True)

    serve = commands.add_parser("serve", help="Run your local Brain")
    _add_data_dir(serve)
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)
    serve.add_argument("--no-open", action="store_true", help="Do not open a browser")
    serve.add_argument(
        "--allow-network",
        action="store_true",
        help="Allow plain-HTTP access from other machines",
    )

    token = commands.add_parser("token", help="Print the owner token")
    _add_data_dir(token)

    mcp = commands.add_parser("mcp", help="Run the local stdio MCP server")
    _add_data_dir(mcp)

    mcp_config = commands.add_parser("mcp-config", help="Print MCP client configuration")
    _add_data_dir(mcp_config)
    return parser


def _serve(args: argparse.Namespace) -> int:
    if not _is_loopback_host(args.host) and not args.allow_network:
        print(
            "Refusing to expose the console over plain HTTP: the owner token would cross "
            "the network. Use --allow-network only on a trusted network.",
            file=sys.stderr,
        )
        return 2

    try:
        data_dir, token = _personal_data(args.data_dir)
    except OSError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    _configure_personal_env(data_dir, args.host, args.port, token)
    display_host = _format_url_host(args.host)
    if args.host in {"0.0.0.0", "::"}:
        display_host = "127.0.0.1"
    print(f"Open Brain is running at http://{display_host}:{args.port}")
    print(f"Data directory: {data_dir}")
    print(f"Your data stays in {data_dir}. Run `open-brain token` to see your access token.")
    if not args.no_open:
        _schedule_browser_open(args.host, args.port, token)
    _run_uvicorn(args.host, args.port)
    return 0


def _run_mcp(args: argparse.Namespace) -> int:
    try:
        data_dir, token = _personal_data(args.data_dir)
    except OSError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    _configure_personal_env(data_dir, "127.0.0.1", 8000, token)
    with redirect_stdout(sys.stderr):
        _initialize_storage()
        from .mcp_server import main as mcp_main

    mcp_main()
    return 0


def _mcp_config(data_dir: Path | None) -> int:
    path = (data_dir or default_data_dir()).expanduser().resolve()
    executable = Path(shutil.which("open-brain") or sys.argv[0]).expanduser().resolve()
    print(
        json.dumps(
            {
                "mcpServers": {
                    "open-brain": {
                        "command": str(executable),
                        "args": ["mcp", "--data-dir", str(path)],
                    }
                }
            },
            indent=2,
        )
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.command == "mcp-config":
        return _mcp_config(args.data_dir)
    if args.command == "serve":
        return _serve(args)
    if args.command == "mcp":
        return _run_mcp(args)

    try:
        _, token = _personal_data(args.data_dir)
    except OSError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    print(token)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
