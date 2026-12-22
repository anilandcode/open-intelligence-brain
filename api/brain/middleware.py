"""Production middleware for Open Intelligence Brain.

Includes:
1. RequestIdMiddleware: Propagates or generates X-Request-ID for distributed tracing.
2. SecurityHeadersMiddleware: Sets HSTS, nosniff, frame denial, and referrer policies.
3. RateLimitMiddleware: Per-caller and per-address rate limiting to prevent abuse.
4. AccessLogMiddleware: Safe structured access logging without leaking raw secrets.
"""

from __future__ import annotations

import logging
import math
import time
from collections import deque
from collections.abc import Callable
from hashlib import sha256
from uuid import uuid4

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

log = logging.getLogger("brain.access")


class RequestIdMiddleware(BaseHTTPMiddleware):
    """Binds an X-Request-ID to each incoming request and response."""

    async def dispatch(self, request: Request, call_next: Callable) -> Response:
        request_id = request.headers.get("x-request-id")
        if not request_id or len(request_id) > 128:
            request_id = f"req_{uuid4().hex[:16]}"
        request.state.request_id = request_id

        response = await call_next(request)
        response.headers["X-Request-ID"] = request_id
        return response


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """Enforces standard defensive HTTP headers."""

    def __init__(self, app, is_production: bool = False):
        super().__init__(app)
        self.is_production = is_production

    async def dispatch(self, request: Request, call_next: Callable) -> Response:
        response = await call_next(request)
        headers = response.headers
        headers["X-Content-Type-Options"] = "nosniff"
        headers["X-Frame-Options"] = "DENY"
        headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        headers["Permissions-Policy"] = "accelerometer=(), camera=(), geolocation=(), microphone=()"

        if self.is_production or request.url.scheme == "https":
            headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"

        return response


def _credential(request: Request) -> tuple[str, str] | None:
    """The caller's credential class and secret, whichever header carries it."""
    if token := request.headers.get("x-brain-token"):
        return "token", token
    if session := request.headers.get("x-brain-session"):
        return "session", session
    scheme, _, bearer = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() == "bearer" and bearer.strip():
        return "bearer", bearer.strip()
    return None


def caller_label(request: Request) -> str:
    """A stable name for one caller that cannot be turned back into its secret.

    It hashes the whole secret. A prefix is not enough: every API key starts
    with `brn_live_`, so a short prefix names all agents as the same caller.
    """
    credential = _credential(request)
    if credential is None:
        return f"ip:{request.client.host}" if request.client else "ip:unknown"
    kind, secret = credential
    return f"{kind}:{sha256(secret.encode()).hexdigest()[:16]}"


class RateLimitMiddleware(BaseHTTPMiddleware):
    """In-memory sliding window rate limiter, per caller and per address.

    Credentials are not verified yet at this point, so a client that invents a
    new one for each request would never reach a per-caller limit. The address
    ceiling (`ADDRESS_FACTOR` times the caller limit) catches that, and still
    leaves room for several people or agents behind one address.

    State lives in this process: run one API process, or put a shared limiter
    in front. Never logs or stores raw credentials.
    """

    WINDOW = 60.0
    ADDRESS_FACTOR = 4
    MAX_KEYS = 10_000

    def __init__(
        self,
        app,
        auth_limit: int = 30,  # req/minute on /api/v1/auth/*
        write_limit: int = 150,  # req/minute on POST/PUT/PATCH/DELETE
        read_limit: int = 600,  # req/minute on GET/HEAD
        enabled: bool = True,
    ):
        super().__init__(app)
        self.auth_limit = auth_limit
        self.write_limit = write_limit
        self.read_limit = read_limit
        self.enabled = enabled
        self._windows: dict[str, deque[float]] = {}

    def _window(self, key: str, now: float) -> deque[float]:
        window = self._windows.get(key)
        if window is None:
            if len(self._windows) >= self.MAX_KEYS:
                self._forget_idle(now)
            window = self._windows[key] = deque()
        while window and window[0] <= now - self.WINDOW:
            window.popleft()
        return window

    def _forget_idle(self, now: float) -> None:
        """Drop callers with nothing in the window, then the oldest if still full."""
        cutoff = now - self.WINDOW
        self._windows = {k: w for k, w in self._windows.items() if w and w[-1] > cutoff}
        while len(self._windows) >= self.MAX_KEYS:
            del self._windows[next(iter(self._windows))]

    def _retry_after(self, limits: dict[str, int], now: float) -> int | None:
        """None when allowed (and counted); otherwise whole seconds to wait."""
        windows = {key: self._window(key, now) for key in limits}
        for key, limit in limits.items():
            if len(windows[key]) >= limit:
                return max(1, math.ceil(windows[key][0] + self.WINDOW - now))
        for window in windows.values():
            window.append(now)
        return None

    async def dispatch(self, request: Request, call_next: Callable) -> Response:
        if not self.enabled or request.method == "OPTIONS":
            return await call_next(request)

        # Healthchecks and static assets bypass rate limit
        path = request.url.path
        if path.startswith(("/health", "/favicon", "/assets")):
            return await call_next(request)

        if path.startswith("/api/v1/auth"):
            bucket, limit = "auth", self.auth_limit
        elif request.method in ("POST", "PATCH", "DELETE", "PUT"):
            bucket, limit = "write", self.write_limit
        else:
            bucket, limit = "read", self.read_limit

        limits = {f"{caller_label(request)}:{bucket}": limit}
        if _credential(request) is not None and request.client:
            limits[f"address:{request.client.host}:{bucket}"] = limit * self.ADDRESS_FACTOR

        retry_after = self._retry_after(limits, time.monotonic())
        if retry_after is not None:
            return JSONResponse(
                status_code=429,
                content={"detail": "Rate limit exceeded. Please retry in a moment."},
                headers={"Retry-After": str(retry_after)},
            )

        return await call_next(request)


class AccessLogMiddleware(BaseHTTPMiddleware):
    """Logs non-sensitive request metrics with request-id and actor preview."""

    async def dispatch(self, request: Request, call_next: Callable) -> Response:
        start_time = time.perf_counter()
        response = await call_next(request)
        duration_ms = (time.perf_counter() - start_time) * 1000.0

        request_id = getattr(request.state, "request_id", "-")
        log.info(
            "%s %s -> %d (%.1fms) [%s] [%s]",
            request.method,
            request.url.path,
            response.status_code,
            duration_ms,
            request_id,
            caller_label(request),
        )
        return response
