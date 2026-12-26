"""Client capability probe: replay each AI client's connection shape against Open Brain.

Every profile below is taken from that client's own documentation or CLI (see
``docs/agent-integrations.md`` for the sources). The probe drives the same public
endpoints the client would: OAuth discovery, dynamic client registration, the
authorization-code + PKCE exchange, token refresh, and the Streamable HTTP MCP
handshake with a job handoff round trip. It never approves knowledge and writes
only one unreviewed job.

Run it against a server you control::

    python -m brain.client_matrix --base-url http://127.0.0.1:8000 --token "$BRAIN_TOKEN"

A pass proves the server accepts that client's documented shape. It does not prove
the vendor's hosted product was driven end to end.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import secrets
import sys
from dataclasses import asdict, dataclass, field
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx

MCP_PROTOCOL_VERSION = "2025-06-18"
REQUIRED_TOOLS = ("search_brain", "job_create", "job_resume", "job_checkpoint")


@dataclass(frozen=True)
class ClientProfile:
    """How one client reaches Open Brain, as documented by its vendor."""

    key: str
    name: str
    # "bearer" sends a static Authorization header; "oauth" runs DCR + PKCE.
    auth: tuple[str, ...]
    redirect_uri: str
    token_endpoint_auth_method: str = "none"
    # Hosted web products reach the server from the vendor's cloud.
    needs_public_https: bool = False


PROFILES: tuple[ClientProfile, ...] = (
    ClientProfile(
        "claude-code", "Claude Code", ("bearer", "oauth"), "http://localhost:53682/callback"
    ),
    ClientProfile("codex", "Codex", ("bearer", "oauth"), "http://127.0.0.1:53682/callback/probe"),
    ClientProfile(
        "gemini-cli", "Gemini CLI", ("bearer", "oauth"), "http://localhost:7777/oauth/callback"
    ),
    ClientProfile(
        "antigravity",
        "Antigravity",
        ("bearer", "oauth"),
        "https://antigravity.google/oauth-callback",
    ),
    ClientProfile(
        "grok-build", "Grok Build", ("bearer", "oauth"), "http://127.0.0.1:53682/callback"
    ),
    ClientProfile("hermes", "Hermes Agent", ("bearer", "oauth"), "http://127.0.0.1:53682/callback"),
    ClientProfile(
        "chatgpt",
        "ChatGPT",
        ("oauth",),
        "https://chatgpt.com/connector/oauth/probe-callback-id",
        needs_public_https=True,
    ),
    ClientProfile(
        "gemini-app",
        "Google Gemini app",
        ("oauth",),
        "https://oauth-redirect.googleusercontent.com/r/probe-project",
        needs_public_https=True,
    ),
    # xAI does not publish the redirect URI its hosted products register, so these
    # two use a placeholder HTTPS callback: the flow is proven, the exact URI is not.
    ClientProfile(
        "grok-com",
        "grok.com",
        ("oauth",),
        "https://grok.com/oauth/callback",
        needs_public_https=True,
    ),
    ClientProfile(
        "grok-bot",
        "Grok Bot",
        ("bearer", "oauth"),
        "https://grok.com/oauth/callback",
        needs_public_https=True,
    ),
)


@dataclass
class ProbeResult:
    client: str
    auth: str
    ok: bool
    steps: list[str] = field(default_factory=list)
    error: str | None = None
    # False marks a path Open Brain is known not to support; the probe then
    # passes only while that path keeps failing closed.
    expected_ok: bool = True

    @property
    def as_expected(self) -> bool:
        return self.ok == self.expected_ok


class ProbeError(RuntimeError):
    pass


def _expect(condition: bool, message: str) -> None:
    if not condition:
        raise ProbeError(message)


def _rpc(http: httpx.Client, url: str, token: str, method: str, params: dict, rpc_id: int | None):
    """One Streamable HTTP JSON-RPC exchange; accepts a JSON or an SSE reply."""
    body: dict[str, Any] = {"jsonrpc": "2.0", "method": method, "params": params}
    if rpc_id is not None:
        body["id"] = rpc_id
    response = http.post(
        url,
        json=body,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": MCP_PROTOCOL_VERSION,
        },
    )
    if rpc_id is None:
        _expect(response.status_code in (200, 202), f"{method} -> HTTP {response.status_code}")
        return None
    _expect(response.status_code == 200, f"{method} -> HTTP {response.status_code}")
    if response.headers.get("content-type", "").startswith("text/event-stream"):
        data = [line[5:].strip() for line in response.text.splitlines() if line.startswith("data:")]
        _expect(bool(data), f"{method} returned an empty event stream")
        payload = json.loads(data[-1])
    else:
        payload = response.json()
    _expect("error" not in payload, f"{method} -> {payload.get('error')}")
    return payload["result"]


def _tool(http: httpx.Client, url: str, token: str, name: str, arguments: dict, rpc_id: int):
    result = _rpc(http, url, token, "tools/call", {"name": name, "arguments": arguments}, rpc_id)
    _expect(not result.get("isError"), f"{name} failed: {result.get('content')}")
    if result.get("structuredContent") is not None:
        return result["structuredContent"]
    return json.loads(result["content"][0]["text"])


def probe_mcp(http: httpx.Client, base_url: str, token: str, label: str, steps: list[str]) -> None:
    """Handshake, tool discovery and a job handoff round trip over hosted MCP."""
    url = f"{base_url}/mcp"
    init = _rpc(
        http,
        url,
        token,
        "initialize",
        {
            "protocolVersion": MCP_PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": {"name": f"client-matrix/{label}", "version": "1"},
        },
        1,
    )
    steps.append(f"initialize ok (protocol {init['protocolVersion']})")
    _rpc(http, url, token, "notifications/initialized", {}, None)
    tools = {tool["name"] for tool in _rpc(http, url, token, "tools/list", {}, 2)["tools"]}
    missing = [name for name in REQUIRED_TOOLS if name not in tools]
    _expect(not missing, f"tools/list is missing {missing}")
    steps.append(f"tools/list ok ({len(tools)} tools)")
    job = _tool(
        http,
        url,
        token,
        "job_create",
        {
            "title": f"Client matrix probe: {label}",
            "goal": "Prove this client shape can hand work off through Open Brain.",
            "client": label,
        },
        3,
    )
    resumed = _tool(http, url, token, "job_resume", {"job_id": job["id"]}, 4)
    _expect(json.dumps(resumed).find(job["id"]) >= 0, "job_resume did not return the job")
    steps.append("job_create + job_resume ok")


def _pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode()).digest()
    return verifier, base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def oauth_exchange(
    http: httpx.Client, base_url: str, profile: ClientProfile, brain_token: str, steps: list[str]
) -> str:
    """Discovery, DCR, authorize, consent, PKCE token exchange and one refresh."""
    challenge_response = http.post(f"{base_url}/mcp", json={})
    _expect(challenge_response.status_code == 401, "unauthenticated /mcp must answer 401")
    challenge = challenge_response.headers.get("www-authenticate", "")
    _expect("resource_metadata=" in challenge, "401 lacks a resource_metadata challenge")
    resource = http.get(f"{base_url}/.well-known/oauth-protected-resource/mcp").json()
    meta = http.get(f"{base_url}/.well-known/oauth-authorization-server").json()
    _expect("S256" in meta["code_challenge_methods_supported"], "PKCE S256 not advertised")
    _expect(bool(meta.get("registration_endpoint")), "no registration_endpoint (DCR)")
    _expect(
        profile.token_endpoint_auth_method in meta["token_endpoint_auth_methods_supported"],
        f"token auth method {profile.token_endpoint_auth_method} not advertised",
    )
    steps.append("discovery ok (401 challenge, resource + server metadata)")

    registration = http.post(
        meta["registration_endpoint"],
        json={
            "client_name": f"{profile.name} (client matrix probe)",
            "redirect_uris": [profile.redirect_uri],
            "token_endpoint_auth_method": profile.token_endpoint_auth_method,
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
        },
    )
    _expect(registration.status_code in (200, 201), f"DCR -> HTTP {registration.status_code}")
    client = registration.json()
    client_auth = {"client_id": client["client_id"]}
    if profile.token_endpoint_auth_method == "client_secret_post":
        client_auth["client_secret"] = client["client_secret"]
    steps.append(f"dynamic registration ok ({profile.redirect_uri})")

    verifier, challenge_value = _pkce()
    state = secrets.token_urlsafe(12)
    authorize = http.get(
        meta["authorization_endpoint"],
        params={
            "client_id": client["client_id"],
            "response_type": "code",
            "code_challenge": challenge_value,
            "code_challenge_method": "S256",
            "redirect_uri": profile.redirect_uri,
            "state": state,
            "scope": "brain:read",
            "resource": resource["resource"],
        },
        follow_redirects=False,
    )
    _expect(authorize.status_code in (302, 307), f"authorize -> HTTP {authorize.status_code}")
    rid = parse_qs(urlsplit(authorize.headers["location"]).query)["rid"][0]
    consent = http.post(
        f"{base_url}/mcp/consent",
        data={"rid": rid, "token": brain_token},
        follow_redirects=False,
    )
    _expect(consent.status_code in (302, 307), f"consent -> HTTP {consent.status_code}")
    callback = urlsplit(consent.headers["location"])
    query = parse_qs(callback.query)
    _expect(
        consent.headers["location"].startswith(profile.redirect_uri),
        "consent redirected somewhere other than the registered redirect URI",
    )
    _expect(query.get("state") == [state], "state was not echoed")
    steps.append("authorize + consent ok (code returned to the registered redirect URI)")

    token = http.post(
        meta["token_endpoint"],
        data={
            "grant_type": "authorization_code",
            "code": query["code"][0],
            "redirect_uri": profile.redirect_uri,
            "code_verifier": verifier,
            "resource": resource["resource"],
            **client_auth,
        },
    )
    _expect(token.status_code == 200, f"token -> HTTP {token.status_code}: {token.text[:200]}")
    tokens = token.json()
    refreshed = http.post(
        meta["token_endpoint"],
        data={
            "grant_type": "refresh_token",
            "refresh_token": tokens["refresh_token"],
            **client_auth,
        },
    )
    _expect(refreshed.status_code == 200, f"refresh -> HTTP {refreshed.status_code}")
    steps.append("PKCE token exchange + refresh ok")
    return refreshed.json()["access_token"]


def probe_profile(
    http: httpx.Client, base_url: str, profile: ClientProfile, brain_token: str
) -> list[ProbeResult]:
    results = []
    for auth in profile.auth:
        result = ProbeResult(client=profile.name, auth=auth, ok=False)
        try:
            token = brain_token
            if auth == "oauth":
                token = oauth_exchange(http, base_url, profile, brain_token, result.steps)
            probe_mcp(http, base_url, token, profile.key, result.steps)
            result.ok = True
        except (ProbeError, httpx.HTTPError, KeyError, ValueError) as exc:
            result.error = f"{type(exc).__name__}: {exc}"
        results.append(result)
    return results


def probe_rest(http: httpx.Client, base_url: str, brain_token: str) -> ProbeResult:
    """The REST and SDK path: the same job handoff without MCP."""
    result = ProbeResult(client="REST / SDK", auth="X-Brain-Token", ok=False)
    headers = {"X-Brain-Token": brain_token}
    try:
        created = http.post(
            f"{base_url}/api/v1/jobs",
            headers=headers,
            json={"title": "Client matrix probe: rest", "goal": "REST handoff.", "client": "rest"},
        )
        _expect(created.status_code in (200, 201), f"POST /jobs -> HTTP {created.status_code}")
        job_id = created.json()["id"]
        resumed = http.get(f"{base_url}/api/v1/jobs/{job_id}/resume", headers=headers)
        _expect(resumed.status_code == 200, f"GET resume -> HTTP {resumed.status_code}")
        result.steps.append("POST /api/v1/jobs + GET /api/v1/jobs/{id}/resume ok")
        tools = http.get(f"{base_url}/api/v1/mcp/tools", headers=headers)
        _expect(tools.status_code == 200, f"GET /mcp/tools -> HTTP {tools.status_code}")
        result.steps.append("legacy GET /api/v1/mcp/tools ok")
        result.ok = True
    except (ProbeError, httpx.HTTPError, KeyError, ValueError) as exc:
        result.error = f"{type(exc).__name__}: {exc}"
    return result


CONFIDENTIAL_CLIENT = ClientProfile(
    "confidential-dcr",
    "Any client registering with a client secret",
    ("oauth",),
    "https://client.example/oauth/callback",
    token_endpoint_auth_method="client_secret_post",
)


def run(http: httpx.Client, base_url: str, brain_token: str) -> list[ProbeResult]:
    base_url = base_url.rstrip("/")
    results: list[ProbeResult] = []
    for profile in PROFILES:
        results.extend(probe_profile(http, base_url, profile, brain_token))
    # Open Brain keeps only a hash of a registered client secret, so the token
    # endpoint cannot verify one: secret-based dynamic clients fail closed.
    for unsupported in probe_profile(http, base_url, CONFIDENTIAL_CLIENT, brain_token):
        unsupported.expected_ok = False
        results.append(unsupported)
    results.append(probe_rest(http, base_url, brain_token))
    return results


def render(results: list[ProbeResult]) -> str:
    lines = ["| Client shape | Auth | Result | Steps |", "| --- | --- | --- | --- |"]
    for item in results:
        detail = "; ".join(item.steps) if item.ok else f"stopped at: {item.error}"
        if item.expected_ok:
            verdict = "pass" if item.ok else "FAIL"
        else:
            verdict = "UNEXPECTED PASS" if item.ok else "unsupported, fails closed"
        lines.append(f"| {item.client} | {item.auth} | {verdict} | {detail} |")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--token", default=os.environ.get("BRAIN_TOKEN"))
    parser.add_argument("--json", action="store_true", help="print JSON instead of a table")
    args = parser.parse_args(argv)
    if not args.token:
        parser.error("pass --token or set BRAIN_TOKEN")
    with httpx.Client(timeout=30) as http:
        results = run(http, args.base_url, args.token)
    print(json.dumps([asdict(r) for r in results], indent=2) if args.json else render(results))
    return 0 if all(r.as_expected for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
