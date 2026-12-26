"""Refuse unsafe defaults on a public deployment.

Every default in `config.py` is chosen so a fresh clone runs with no setup: a
known owner token, seeded demo data, an open first-owner claim. Those are the
right defaults on loopback and the wrong ones on the internet, and nothing used
to notice the difference. A deployment advertising an HTTPS public origin
(`BRAIN_PUBLIC_BASE_URL`) is treated as public, and boot refuses to grant owner
to a token anyone can read in this repository. The same token is also refused
when the API port is bound to a non-loopback address (`BRAIN_BIND_HOST`), since
the network can reach it whatever origin it advertises.

A weak owner token (the published default, or anything short) only boots in
development on loopback. Because `BRAIN_BIND_HOST` is a declaration rather than
the socket uvicorn actually bound, a server running on a weak token also refuses
every connection that did not arrive on a loopback address, unless the runner
declared the bind host itself (Docker, whose port mapping hides the real one).
Every request must carry an expected Host header, so a DNS-rebinding page cannot
reach a loopback server through the owner's browser.
"""

import ipaddress
import logging
import os
from urllib.parse import urlparse

from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.responses import PlainTextResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from .access import token_preview
from .config import Settings
from .models import WorkspaceGrant

logger = logging.getLogger(__name__)

DEFAULT_OWNER_TOKEN = "local-dev-token"
MIN_OWNER_TOKEN_LENGTH = 20
MIN_PUBLIC_TOKEN_LENGTH = 32
LOCAL_ENVS = frozenset({"development", "test"})
LOOPBACK_HOSTS = ("localhost", "127.0.0.1", "[::1]")
WILDCARD_BIND_HOSTS = frozenset({"", "0.0.0.0", "::"})


class UnsafeDeployment(RuntimeError):
    """Boot refused: a public deployment is running on a published default."""


def is_weak_owner_token(token: str) -> bool:
    return not token or token == DEFAULT_OWNER_TOKEN or len(token) < MIN_OWNER_TOKEN_LENGTH


def check_owner_token(settings: Settings) -> None:
    public = settings.is_public_deployment
    exposed = settings.binds_non_loopback
    token = settings.owner_token
    if is_weak_owner_token(token):
        if settings.env.lower() in LOCAL_ENVS and not public and not exposed:
            return
        if public:
            where = settings.public_base_url
        elif exposed:
            where = f"bound to {settings.bind_host}"
        else:
            where = f"BRAIN_ENV={settings.env}"
        raise UnsafeDeployment(
            "BRAIN_OWNER_TOKEN is unset, the published default, or shorter than "
            f"{MIN_OWNER_TOKEN_LENGTH} characters ({where}). Only a development server "
            "bound to loopback may run on it. Set a long random value, e.g. "
            "`python -c 'import secrets; print(secrets.token_urlsafe(32))'`."
        )
    if public and len(token) < MIN_PUBLIC_TOKEN_LENGTH:
        logger.warning(
            "BRAIN_OWNER_TOKEN is shorter than %d characters on a public deployment; "
            "it is a long-lived owner credential and should be long and random.",
            MIN_PUBLIC_TOKEN_LENGTH,
        )


def serves_loopback_only(settings: Settings) -> bool:
    """A weak token keeps the server loopback-only unless the runner declared the bind host."""
    return (
        is_weak_owner_token(settings.owner_token) and "bind_host" not in settings.model_fields_set
    )


def _host_header_form(host: str) -> str:
    host = host.strip().lower()
    if ":" in host and not host.startswith("["):
        return f"[{host}]"
    return host


def trusted_hosts(settings: Settings) -> list[str]:
    """Host header values the API answers to, in Host-header form (IPv6 bracketed)."""
    hosts = list(LOOPBACK_HOSTS)
    public = urlparse(settings.public_base_url).hostname
    if public:
        hosts.append(public)
    bind = settings.bind_host.strip().strip("[]")
    if bind not in WILDCARD_BIND_HOSTS:
        hosts.append(bind)
    hosts.extend(entry for entry in settings.allowed_hosts.split(",") if entry.strip())
    # Cloud Run routes a request to a service by its *.run.app Host, so it
    # never delivers a foreign one; allow its generated URLs there.
    if os.environ.get("K_SERVICE"):
        hosts.append("*.run.app")
    return list(dict.fromkeys(_host_header_form(host) for host in hosts))


def _is_loopback_address(server: tuple | list | None) -> bool:
    if not server:
        return True
    try:
        address = ipaddress.ip_address(str(server[0]).strip("[]"))
    except ValueError:
        # Not a TCP address (a Unix socket path, or an in-process test client).
        return True
    mapped = getattr(address, "ipv4_mapped", None)
    return (mapped or address).is_loopback


class LoopbackOnlyMiddleware:
    """Refuse connections that arrived on a non-loopback local address."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket") or _is_loopback_address(scope.get("server")):
            await self.app(scope, receive, send)
            return
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        response = PlainTextResponse(
            "This server runs on a development owner token and only accepts loopback "
            "connections. Set a long random BRAIN_OWNER_TOKEN to serve the network.",
            status_code=403,
        )
        await response(scope, receive, send)


def should_seed_demo(settings: Settings) -> bool:
    """Demo data never lands in a public Brain, whatever BRAIN_SEED_DEMO says."""
    if settings.seed_demo and settings.is_public_deployment:
        logger.warning("BRAIN_SEED_DEMO ignored: demo data is never seeded on a public deployment")
        return False
    return settings.seed_demo


def stale_owner_grants(db: Session, owner_token: str) -> list[WorkspaceGrant]:
    """Legacy owner grants left behind by an owner-token rotation.

    Machine keys minted through the API live in `api_credentials`; the only
    owner rows `workspace_grants` should hold are for the configured bootstrap
    token. Anything else with the owner role is a previous token.
    """
    rows = db.scalars(
        select(WorkspaceGrant).where(
            WorkspaceGrant.role == "owner", WorkspaceGrant.principal != owner_token
        )
    ).all()
    return [row for row in rows if not row.principal.startswith("brn_")]


def report_or_retire_stale_owner_grants(db: Session, settings: Settings) -> int:
    stale = stale_owner_grants(db, settings.owner_token)
    if not stale:
        return 0
    previews = ", ".join(sorted({token_preview(row.principal) for row in stale}))
    if not settings.retire_legacy_owner_grants:
        logger.warning(
            "%d legacy owner grant(s) belong to a token other than BRAIN_OWNER_TOKEN (%s). "
            "They still have owner access. Set BRAIN_RETIRE_LEGACY_OWNER_GRANTS=true to "
            "remove them at next boot.",
            len(stale),
            previews,
        )
        return 0
    from .mcp_oauth import delete_oauth_rows_for_grant

    for row in stale:
        delete_oauth_rows_for_grant(db, row.id)
        db.delete(row)
    logger.warning("Retired %d legacy owner grant(s): %s", len(stale), previews)
    return len(stale)
