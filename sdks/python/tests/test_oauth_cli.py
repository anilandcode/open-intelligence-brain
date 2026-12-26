from __future__ import annotations

import io
import json
import socket
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection

import pytest
from openbrain import cli
from openbrain.client import Brain

AUTHORIZE_URL = "https://provider.example/authorize?scope=read&state=original%2Bstate"
CONNECTION = {"id": "con_1", "alias": "work"}
CONFIRMATION = "browser+confirmation"


def _browser_callback(port, query):
    browser = HTTPConnection("127.0.0.1", port, timeout=3)
    try:
        browser.request("GET", "/favicon.ico")
        response = browser.getresponse()
        assert response.status == 404
        response.read()
        browser.request("GET", f"/oauth/callback?{query}")
        response = browser.getresponse()
        return response.status, response.read().decode()
    finally:
        browser.close()


def test_oauth_sdk_quotes_plugin_ids_and_sends_loopback_payloads(monkeypatch):
    client = Brain()
    calls = []

    def request(method, path, data):
        calls.append((method, path, data))
        return (
            {"authorize_url": AUTHORIZE_URL} if path.endswith("/start") else CONNECTION
        )

    monkeypatch.setattr(client, "_request", request)
    assert client.start_oauth("mcp/test", "work", 1024) == {
        "authorize_url": AUTHORIZE_URL
    }
    assert client.confirm_oauth("mcp/test", "state", CONFIRMATION) == CONNECTION
    assert calls == [
        (
            "POST",
            "/api/v1/plugins/mcp%2Ftest/oauth/start",
            {"alias": "work", "cli_redirect_port": 1024},
        ),
        (
            "POST",
            "/api/v1/plugins/mcp%2Ftest/oauth/confirm",
            {"state": "state", "confirmation": CONFIRMATION},
        ),
    ]


@pytest.fixture
def run_oauth(monkeypatch, capsys):
    monkeypatch.delenv("BRAIN_SESSION", raising=False)

    def run(
        query=None, *, api_error=None, authorize_url=AUTHORIZE_URL, json_output=False
    ):
        if json_output:
            monkeypatch.setenv("BRAIN_SESSION", "brain-session")
        args = cli.build_parser().parse_args(
            [
                "connect",
                "google",
                "--alias",
                "work",
                "--token",
                "brain-token",
                "--oauth",
            ]
            + (["--json"] if json_output else [])
        )
        calls = []
        ports = []
        browser = None
        with ThreadPoolExecutor(max_workers=1) as pool:

            def urlopen(request, *, timeout):
                nonlocal browser
                body = json.loads(request.data)
                headers = {key.lower(): value for key, value in request.header_items()}
                assert headers.get("x-brain-session") == (
                    "brain-session" if json_output else None
                )
                assert headers.get("x-brain-token") == (
                    None if json_output else "brain-token"
                )
                assert request.method == "POST"
                calls.append(request.selector)
                if request.selector == "/api/v1/plugins/google/oauth/start":
                    port = body["cli_redirect_port"]
                    assert body == {"alias": "work", "cli_redirect_port": port}
                    assert 1024 <= port <= 65535
                    assert AUTHORIZE_URL not in capsys.readouterr().out
                    with socket.create_connection(("127.0.0.1", port), timeout=1):
                        pass
                    ports.append(port)
                    if query is not None:
                        browser = pool.submit(_browser_callback, port, query)
                    return io.BytesIO(
                        json.dumps({"authorize_url": authorize_url}).encode()
                    )
                assert request.selector == "/api/v1/plugins/google/oauth/confirm"
                assert body == {"state": "original+state", "confirmation": CONFIRMATION}
                if api_error:
                    status, detail = api_error
                    raise urllib.error.HTTPError(
                        request.full_url,
                        status,
                        detail,
                        {},
                        io.BytesIO(json.dumps({"detail": detail}).encode()),
                    )
                return io.BytesIO(json.dumps(CONNECTION).encode())

            monkeypatch.setattr(urllib.request, "urlopen", urlopen)
            status = args.func(args)
            browser_result = browser.result() if browser else None
        with pytest.raises(ConnectionRefusedError):
            socket.create_connection(("127.0.0.1", ports[0]), timeout=1)
        output = capsys.readouterr()
        assert CONFIRMATION not in output.out + output.err
        assert "browser%2Bconfirmation" not in output.out + output.err
        if browser_result:
            assert CONFIRMATION not in browser_result[1]
        return status, calls, output, browser_result

    return run


@pytest.mark.parametrize("json_output", [False, True])
def test_oauth_cli_confirms_browser_callback(run_oauth, json_output):
    status, calls, output, browser = run_oauth(
        "confirmation=browser%2Bconfirmation&state=ignored", json_output=json_output
    )
    assert status == 0
    assert calls == [
        "/api/v1/plugins/google/oauth/start",
        "/api/v1/plugins/google/oauth/confirm",
    ]
    assert browser[0] == 200
    assert "Return to the terminal" in browser[1]
    if json_output:
        assert json.loads(output.out) == CONNECTION
        assert AUTHORIZE_URL in output.err
    else:
        assert output.err == ""
        assert output.out.index(AUTHORIZE_URL) < output.out.index(
            "Connected google as work (con_1)"
        )


@pytest.mark.parametrize(
    ("query", "message"),
    [
        ("error=denied", "Provider consent was denied"),
        ("error=missing_code", "did not return an authorization code"),
        ("error=state_expired", "authorization request expired"),
        ("error=invalid_state", "authorization request is no longer valid"),
        ("error=unexpected", "provider returned an OAuth error"),
        ("", "did not include a valid confirmation"),
    ],
)
def test_oauth_cli_callback_errors_never_confirm(run_oauth, query, message):
    status, calls, output, browser = run_oauth(query)
    assert status == 1
    assert calls == ["/api/v1/plugins/google/oauth/start"]
    assert message in output.err
    assert browser[0] == 400
    assert "Return to the terminal" in browser[1]


@pytest.mark.parametrize(
    ("status_code", "detail", "message"),
    [
        (403, "not_initiator", "same Brain credential"),
        (409, "consent_pending", "Provider consent is still pending"),
        (409, "invalid_confirmation", "browser confirmation was rejected"),
    ],
)
def test_oauth_cli_confirm_errors(run_oauth, status_code, detail, message):
    status, calls, output, browser = run_oauth(
        "confirmation=browser%2Bconfirmation", api_error=(status_code, detail)
    )
    assert status == 1
    assert calls[-1] == "/api/v1/plugins/google/oauth/confirm"
    assert browser[0] == 200
    assert f"HTTP {status_code}: {detail}" in output.err
    assert message in output.err
    assert "Connected google" not in output.out


def test_oauth_cli_timeout_without_browser(run_oauth, monkeypatch):
    monkeypatch.setattr(cli, "_OAUTH_CALLBACK_TIMEOUT", 0.02)
    status, calls, output, browser = run_oauth()
    assert status == 1
    assert calls == ["/api/v1/plugins/google/oauth/start"]
    assert AUTHORIZE_URL in output.out
    assert "Timed out waiting for OAuth browser confirmation" in output.err
    assert browser is None


def test_oauth_cli_rejects_authorize_url_without_state(run_oauth):
    url = "https://provider.example/authorize"
    status, calls, output, browser = run_oauth(authorize_url=url)
    assert status == 1
    assert calls == ["/api/v1/plugins/google/oauth/start"]
    assert url not in output.out
    assert "authorization URL has no valid state" in output.err
    assert browser is None
