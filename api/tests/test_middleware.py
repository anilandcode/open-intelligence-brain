"""Tests for production middleware: RequestID, SecurityHeaders, and RateLimit."""

from uuid import uuid4

from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from brain.middleware import (
    AccessLogMiddleware,
    RateLimitMiddleware,
    RequestIdMiddleware,
    SecurityHeadersMiddleware,
)


def _hello(request):
    return JSONResponse({"status": "ok"})


def test_request_id_generated_and_echoed():
    app = Starlette(
        routes=[Route("/test", _hello)],
        middleware=[Middleware(RequestIdMiddleware)],
    )
    client = TestClient(app)

    # Generated when missing
    resp = client.get("/test")
    assert resp.status_code == 200
    req_id = resp.headers.get("X-Request-ID")
    assert req_id and req_id.startswith("req_")

    # Echoed when provided
    resp2 = client.get("/test", headers={"X-Request-ID": "custom-trace-123"})
    assert resp2.headers.get("X-Request-ID") == "custom-trace-123"


def test_security_headers_present():
    app = Starlette(
        routes=[Route("/test", _hello)],
        middleware=[Middleware(SecurityHeadersMiddleware, is_production=False)],
    )
    client = TestClient(app)
    resp = client.get("/test")
    assert resp.status_code == 200
    assert resp.headers.get("X-Content-Type-Options") == "nosniff"
    assert resp.headers.get("X-Frame-Options") == "DENY"
    assert resp.headers.get("Referrer-Policy") == "strict-origin-when-cross-origin"
    assert "geolocation=()" in resp.headers.get("Permissions-Policy", "")


def test_hsts_set_in_production():
    app = Starlette(
        routes=[Route("/test", _hello)],
        middleware=[Middleware(SecurityHeadersMiddleware, is_production=True)],
    )
    client = TestClient(app)
    resp = client.get("/test")
    assert "max-age=31536000" in resp.headers.get("Strict-Transport-Security", "")


def test_rate_limit_enforcement():
    app = Starlette(
        routes=[Route("/api/v1/auth/login", _hello, methods=["POST"])],
        middleware=[
            Middleware(
                RateLimitMiddleware,
                auth_limit=3,
                write_limit=10,
                read_limit=10,
                enabled=True,
            )
        ],
    )
    client = TestClient(app)

    # First 3 requests succeed
    for _ in range(3):
        res = client.post("/api/v1/auth/login", headers={"X-Brain-Token": "test-tok-1"})
        assert res.status_code == 200

    # 4th request is rate-limited
    res4 = client.post("/api/v1/auth/login", headers={"X-Brain-Token": "test-tok-1"})
    assert res4.status_code == 429
    assert res4.headers.get("Retry-After") == "60"
    assert "Rate limit exceeded" in res4.json()["detail"]

    # Different principal bucket is NOT affected
    res_other = client.post("/api/v1/auth/login", headers={"X-Brain-Token": "diff-tok-2"})
    assert res_other.status_code == 200


def test_access_log_middleware_passes():
    app = Starlette(
        routes=[Route("/test", _hello)],
        middleware=[Middleware(AccessLogMiddleware)],
    )
    client = TestClient(app)
    resp = client.get("/test")
    assert resp.status_code == 200


def _limited(**limits):
    app = Starlette(
        routes=[Route("/api/v1/sources", _hello, methods=["GET", "POST"])],
        middleware=[Middleware(RateLimitMiddleware, **limits)],
    )
    return TestClient(app)


def test_agents_with_the_same_key_scheme_do_not_share_a_limit():
    """Every API key starts with `brn_live_`; one busy agent must not stop the rest."""
    client = _limited(read_limit=2)
    first = {"X-Brain-Token": "brn_live_aaaa_secret"}
    second = {"X-Brain-Token": "brn_live_bbbb_secret"}
    codes = [client.get("/api/v1/sources", headers=first).status_code for _ in range(3)]
    assert codes == [200, 200, 429]
    assert client.get("/api/v1/sources", headers=second).status_code == 200


def test_bearer_credentials_are_limited_per_caller():
    client = _limited(write_limit=1)
    one = {"Authorization": "Bearer one"}
    assert client.post("/api/v1/sources", headers=one).status_code == 200
    assert client.post("/api/v1/sources", headers=one).status_code == 429
    two = {"Authorization": "Bearer two"}
    assert client.post("/api/v1/sources", headers=two).status_code == 200


def test_inventing_credentials_does_not_escape_the_address_ceiling():
    client = _limited(read_limit=2)
    codes = [
        client.get("/api/v1/sources", headers={"X-Brain-Token": f"guess-{n}"}).status_code
        for n in range(9)
    ]
    assert codes == [200] * 8 + [429]


def test_rate_limit_memory_is_bounded(monkeypatch):
    limiter = RateLimitMiddleware(Starlette(), read_limit=5)
    monkeypatch.setattr(limiter, "MAX_KEYS", 50)
    for n in range(500):
        assert limiter._retry_after({f"caller-{n}": 5}, now=float(n) / 100) is None
    assert len(limiter._callers) <= 50


def test_random_credentials_cannot_evict_the_address_ceiling(monkeypatch):
    """Filling the key table with invented credentials must not reset the address."""
    limiter = RateLimitMiddleware(Starlette(), read_limit=600)
    monkeypatch.setattr(limiter, "MAX_KEYS", 1_000)
    ceiling = 600 * limiter.ADDRESS_FACTOR
    allowed = 0
    for n in range(20_000):
        limits = {"address:203.0.113.7:read": ceiling, f"token:{uuid4().hex[:16]}:read": 600}
        if limiter._retry_after(limits, now=n / 1_000_000) is None:
            allowed += 1
    assert allowed == ceiling
    assert len(limiter._callers) <= 1_000
    assert list(limiter._addresses) == ["address:203.0.113.7:read"]


def test_requests_over_the_address_ceiling_store_no_credential(monkeypatch):
    monkeypatch.setattr(RateLimitMiddleware, "MAX_KEYS", 5)
    client = _limited(read_limit=2)
    codes = [
        client.get("/api/v1/sources", headers={"X-Brain-Token": f"guess-{n}"}).status_code
        for n in range(50)
    ]
    assert codes == [200] * 8 + [429] * 42
    limiter = client.app.middleware_stack.app
    assert isinstance(limiter, RateLimitMiddleware)
    assert len(limiter._callers) <= 5


def test_access_log_names_the_caller_without_its_secret(caplog):
    app = Starlette(routes=[Route("/test", _hello)], middleware=[Middleware(AccessLogMiddleware)])
    secret = "brn_live_abcd_topsecret"
    with caplog.at_level("INFO", logger="brain.access"):
        TestClient(app).get("/test", headers={"X-Brain-Token": secret})
    assert "token:" in caplog.text
    assert secret not in caplog.text and "topsecret" not in caplog.text
