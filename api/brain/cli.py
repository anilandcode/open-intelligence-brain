import argparse
import asyncio
import errno
import ipaddress
import json
import os
import secrets
import shutil
import signal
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
CLAIM_CODE_TTL_SECONDS = 120


class InvalidDataDirPathError(ValueError):
    pass


class UnsafeDataDirPermissions(PermissionError):
    pass


def _is_windows() -> bool:
    return os.name == "nt"


def default_data_dir() -> Path:
    configured = os.environ.get("OPEN_BRAIN_HOME")
    return Path(configured).expanduser().resolve() if configured else (Path.home() / ".open-brain")


def personal_env(data_dir: Path | str, host: str, port: int, token: str) -> dict[str, str]:
    data_path = _resolve_data_dir(data_dir)
    url_host = f"[{host}]" if ":" in host and not host.startswith("[") else host
    return {
        "BRAIN_DATABASE_URL": "sqlite:///" + str(data_path / "brain.db"),
        "BRAIN_OWNER_TOKEN": token,
        "BRAIN_SEED_DEMO": "false",
        "BRAIN_PUBLIC_BASE_URL": f"http://{url_host}:{port}",
        "BRAIN_ENV": "development",
    }


def _resolve_data_dir(data_dir: Path | str) -> Path:
    path = Path(data_dir).expanduser().resolve()
    if "?" in str(path) or "#" in str(path):
        raise InvalidDataDirPathError(f"Data directory paths cannot contain '?' or '#': {path}")
    return path


def _check_data_dir_permissions(path: Path) -> None:
    if path.exists() and not _is_windows() and stat.S_IMODE(path.stat().st_mode) & 0o077:
        raise UnsafeDataDirPermissions(
            f"Data directory permissions are broader than 0700; fix them with: chmod 700 {path}"
        )


def _prepare_data_dir(data_dir: Path) -> Path:
    path = _resolve_data_dir(data_dir)
    _check_data_dir_permissions(path)
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not path.is_dir():
        raise OSError(f"Data directory is not a directory: {path}")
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


def _bind_listener(host: str, port: int) -> socket.socket:
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    listener = socket.socket(family, socket.SOCK_STREAM)
    try:
        if os.name == "posix" and sys.platform != "cygwin":
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind((host, port))
        listener.listen(2048)
    except Exception:
        listener.close()
        raise
    return listener


def _run_uvicorn(
    host: str,
    port: int,
    listener: socket.socket,
    open_url: str | None = None,
) -> bool:
    import uvicorn

    class PersonalServer(uvicorn.Server):
        def handle_exit(self, sig, frame) -> None:
            if self.should_exit and sig == signal.SIGINT:
                self.force_exit = True
            else:
                self.should_exit = True

    server = PersonalServer(
        uvicorn.Config("brain.main:app", host=host, port=port, log_level="info")
    )

    opener_finished = threading.Event()
    if open_url is not None:

        def open_when_started() -> None:
            deadline = time.monotonic() + 30
            while (
                not server.started
                and not server.should_exit
                and not opener_finished.is_set()
                and time.monotonic() < deadline
            ):
                time.sleep(0.05)
            if server.started and not server.should_exit:
                try:
                    webbrowser.open(open_url)
                except Exception:
                    pass

        threading.Thread(target=open_when_started, daemon=True).start()

    try:
        server.run(sockets=[listener])
    finally:
        opener_finished.set()

    return bool(server.started)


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

    profile = commands.add_parser("profile", help="Print the maintained owner profile")
    _add_data_dir(profile)
    profile.add_argument("--limit", type=int, default=25, help="Max entries per section")
    profile.add_argument("--rebuild", action="store_true", help="Rebuild before printing")
    profile.add_argument("--json", action="store_true", help="Print JSON output")

    cleanup = commands.add_parser("cleanup-report", help="Audit approved knowledge without changes")
    _add_data_dir(cleanup)
    cleanup.add_argument("--workspace", help="Workspace slug or ID (default: local workspace)")
    cleanup.add_argument("--limit", type=int, default=100, help="Max candidates to print (1–500)")
    cleanup.add_argument("--unreviewed-only", action="store_true", help="Skip reviewed knowledge")
    cleanup.add_argument("--json", action="store_true", help="Print JSON output")

    vault = commands.add_parser("vault", help="Manage encrypted provider credentials")
    vault_commands = vault.add_subparsers(dest="vault_command", required=True)
    rotate = vault_commands.add_parser("rotate", help="Rewrap vault entries with the active key")
    rotate.add_argument("--dry-run", action="store_true", help="Count entries without rewrapping")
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
        listener = _bind_listener(args.host, args.port)
    except OSError as exc:
        if exc.errno == errno.EADDRINUSE:
            print(f"Error: port in use at {args.host}:{args.port}", file=sys.stderr)
            return 2
        print(f"Error: could not bind {args.host}:{args.port}: {exc}", file=sys.stderr)
        return 1

    try:
        data_dir, token = _personal_data(args.data_dir)
    except (OSError, InvalidDataDirPathError, UnsafeDataDirPermissions) as exc:
        listener.close()
        print(f"Error: {exc}", file=sys.stderr)
        return 2 if isinstance(exc, (InvalidDataDirPathError, UnsafeDataDirPermissions)) else 1

    _configure_personal_env(data_dir, args.host, args.port, token)
    display_host = _format_url_host(args.host)
    if args.host in {"0.0.0.0", "::"}:
        display_host = "127.0.0.1"
    print(f"Open Brain is running at http://{display_host}:{args.port}")
    print(f"Data directory: {data_dir}")
    print(f"Your data stays in {data_dir}. Run `open-brain token` to see your access token.")
    claim_code = None
    open_url = None
    if not args.no_open:
        from .local_claim import clear_claim_code, register_claim_code

        claim_code = secrets.token_urlsafe(24)
        register_claim_code(claim_code, CLAIM_CODE_TTL_SECONDS)
        browser_host = _format_url_host(_browser_host(args.host))
        open_url = f"http://{browser_host}:{args.port}/#claim={quote(claim_code, safe='')}"
    try:
        started = _run_uvicorn(args.host, args.port, listener, open_url)
    finally:
        listener.close()
        if claim_code is not None:
            clear_claim_code(claim_code)
    return 0 if started else 1


def _run_mcp(args: argparse.Namespace) -> int:
    try:
        data_dir, token = _personal_data(args.data_dir)
    except (OSError, InvalidDataDirPathError, UnsafeDataDirPermissions) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2 if isinstance(exc, (InvalidDataDirPathError, UnsafeDataDirPermissions)) else 1
    _configure_personal_env(data_dir, "127.0.0.1", 8000, token)
    with redirect_stdout(sys.stderr):
        _initialize_storage()
        from .mcp_server import main as mcp_main

    mcp_main()
    return 0


def _mcp_config(data_dir: Path | None) -> int:
    try:
        path = _resolve_data_dir(data_dir or default_data_dir())
        _check_data_dir_permissions(path)
    except (InvalidDataDirPathError, UnsafeDataDirPermissions) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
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


def _profile(args: argparse.Namespace) -> int:
    try:
        data_dir, token = _personal_data(args.data_dir)
    except (OSError, InvalidDataDirPathError, UnsafeDataDirPermissions) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2 if isinstance(exc, (InvalidDataDirPathError, UnsafeDataDirPermissions)) else 1
    _configure_personal_env(data_dir, "127.0.0.1", 8000, token)
    with redirect_stdout(sys.stderr):
        _initialize_storage()
    from .access import ReadScope, ensure_default_workspace
    from .database import SessionLocal
    from .profile import get_owner_profile, rebuild_owner_profile

    with SessionLocal() as db:
        workspace_id = ensure_default_workspace(db).id
        if args.rebuild:
            rebuild_owner_profile(db, workspace_id)
        profile = get_owner_profile(db, ReadScope(workspace_id, "owner"), limit=args.limit)

    if args.json:
        print(profile.model_dump_json(indent=2))
        return 0

    print(
        f"Owner Profile (v{profile.version} · {profile.generator} · built {profile.built_at.isoformat()})"
    )
    if not profile.static and not profile.dynamic:
        print("  No approved canonical knowledge yet.")
        return 0
    print(f"\nStatic ({len(profile.static)})")
    for entry in profile.static:
        print(f"  - {entry.text} [{entry.knowledge_id}]")
    if not profile.static:
        print("  (none)")
    print(f"\nDynamic ({len(profile.dynamic)})")
    for entry in profile.dynamic:
        print(f"  - {entry.text} [{entry.knowledge_id}]")
    if not profile.dynamic:
        print("  (none)")
    return 0


def _cleanup_report(args: argparse.Namespace) -> int:
    if not 1 <= args.limit <= 500:
        print("Error: --limit must be between 1 and 500", file=sys.stderr)
        return 2
    try:
        data_dir = _resolve_data_dir(args.data_dir or default_data_dir())
        _check_data_dir_permissions(data_dir)
        path = data_dir / "brain.db"
        if not path.is_file():
            raise OSError(f"No existing Brain database at {path}")
    except (OSError, InvalidDataDirPathError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    from sqlalchemy import URL, create_engine, select
    from sqlalchemy.exc import SQLAlchemyError
    from sqlalchemy.orm import Session

    from .access import ReadScope
    from .checkup import build_cleanup_report, cleanup_report_view
    from .models import DEFAULT_WORKSPACE_ID, Workspace

    url = URL.create("sqlite", database=path.as_uri(), query={"mode": "ro", "uri": "true"})
    engine = create_engine(url)
    try:
        with Session(engine) as db:
            workspace = db.get(Workspace, args.workspace or DEFAULT_WORKSPACE_ID)
            if workspace is None and args.workspace:
                workspace = db.scalar(select(Workspace).where(Workspace.slug == args.workspace))
            if workspace is None:
                print("Error: workspace not found", file=sys.stderr)
                return 1
            report = cleanup_report_view(
                build_cleanup_report(
                    db,
                    ReadScope(workspace.id, "owner"),
                    args.limit,
                    include_reviewed=not args.unreviewed_only,
                )
            )
    except SQLAlchemyError as exc:
        print(f"Could not read the Brain database: {exc}", file=sys.stderr)
        return 1
    finally:
        engine.dispose()

    if args.json:
        print(report.model_dump_json(indent=2))
        return 0

    print(f"Legacy cleanup report: {report.flagged} flagged of {report.scanned} scanned")
    if not report.items:
        print("  No cleanup candidates.")
    else:
        print(
            "  Reasons: " + ", ".join(f"{reason} ({n})" for reason, n in report.by_reason.items())
        )
        for item in report.items:
            print(f"  - {item.recommended_action} [{item.knowledge_id}]: {item.statement}")
            print(f"    {', '.join(item.reasons)}")
            if item.suggestion:
                print(f"    Suggested wording: {item.suggestion}")
        if len(report.items) < report.flagged:
            print(f"  Showing {len(report.items)} of {report.flagged} candidates.")
    return 0


def _vault_rotate(dry_run: bool) -> int:
    from .database import SessionLocal
    from .plugins.vault import rewrap_all

    try:
        _initialize_storage()
        with SessionLocal() as db:
            counts = rewrap_all(db, dry_run=dry_run)
    except Exception as exc:
        print(f"Vault rotation failed: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(counts, sort_keys=True))
    return 0


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    old_umask = os.umask(0o077) if not _is_windows() else None
    try:
        if args.command == "mcp-config":
            return _mcp_config(args.data_dir)
        if args.command == "serve":
            return _serve(args)
        if args.command == "mcp":
            return _run_mcp(args)
        if args.command == "profile":
            return _profile(args)
        if args.command == "cleanup-report":
            return _cleanup_report(args)
        if args.command == "vault":
            return _vault_rotate(args.dry_run)

        try:
            _, token = _personal_data(args.data_dir)
        except (OSError, InvalidDataDirPathError, UnsafeDataDirPermissions) as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 2 if isinstance(exc, (InvalidDataDirPathError, UnsafeDataDirPermissions)) else 1
        print(token)
        return 0
    finally:
        if old_umask is not None:
            os.umask(old_umask)


if __name__ == "__main__":
    raise SystemExit(main())
