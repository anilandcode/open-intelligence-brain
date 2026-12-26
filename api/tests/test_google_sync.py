"""Google plugin: OAuth with PKCE, per-service read-only pullers and the sync runner."""

from __future__ import annotations

import base64
import hashlib
import json
import os
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlparse

import pytest
from sqlalchemy import func, select, text

from brain.access import grant_workspace
from brain.config import get_settings
from brain.database import SessionLocal, engine
from brain.migrate import add_oauth_state_binding_columns, add_sync_job_columns
from brain.models import (
    DEFAULT_WORKSPACE_ID,
    AuditEvent,
    Knowledge,
    Proposal,
    Source,
    SourceVersion,
    Workspace,
)
from brain.plugins import google, oauth, runtime, sync, vault
from brain.plugins.models import OAuthState, PluginConnection, SyncedItem, SyncJob, VaultEntry
from brain.plugins.registry import load_manifests

OWNER = {"X-Brain-Token": "test-token"}
MEMBER = {"X-Brain-Token": "member-token"}
ACCESS = "ya29.google-access-token-value"
REFRESH = "1//google-refresh-token-value"
NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
RUN_AT = NOW
BODY = "The quarterly planning review moves to Thursday at ten with the whole platform team."


@pytest.fixture
def google_ready(client, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "vault_key", base64.urlsafe_b64encode(os.urandom(32)).decode())
    monkeypatch.setattr(
        settings,
        "plugin_oauth_clients",
        json.dumps(
            {"google": {"client_id": "cid.apps.googleusercontent.com", "client_secret": "s"}}
        ),
    )
    monkeypatch.setattr(settings, "public_base_url", "https://brain.example")
    with SessionLocal() as db:
        grant_workspace(db, db.get(Workspace, DEFAULT_WORKSPACE_ID), "member-token", role="member")
        db.commit()


class TokenEndpoint:
    def __init__(self, body=None, status=200):
        self.calls: list[dict] = []
        self.body = (
            body
            if body is not None
            else {
                "access_token": ACCESS,
                "refresh_token": REFRESH,
                "expires_in": 3600,
                "scope": "https://www.googleapis.com/auth/gmail.readonly",
            }
        )
        self.status = status

    def __call__(self, url, data=None, timeout=None):
        self.calls.append({"url": url, **(data or {})})
        endpoint = self

        class Response:
            status_code = endpoint.status

            def json(self):
                return endpoint.body

        return Response()


def _enable(client, services, headers=OWNER):
    response = client.patch(
        "/api/v1/plugins/google", headers=headers, json={"enabled": True, "services": services}
    )
    assert response.status_code == 200, response.text
    return response


def _start(client, headers=OWNER, alias="default"):
    response = client.post(
        "/api/v1/plugins/google/oauth/start", headers=headers, json={"alias": alias}
    )
    assert response.status_code == 200, response.text
    return parse_qs(urlparse(response.json()["authorize_url"]).query)


def _callback(client, state, code="auth-code", **extra):
    return client.get(
        "/api/v1/plugins/google/oauth/callback",
        params={"state": state, "code": code, **extra},
        follow_redirects=False,
    )


def _connect(client, monkeypatch, services=("gmail",), headers=OWNER, body=None):
    _enable(client, list(services), headers=OWNER)
    endpoint = TokenEndpoint(body)
    monkeypatch.setattr(oauth.httpx, "post", endpoint)
    params = _start(client, headers)
    response = _callback(client, params["state"][0])
    assert response.headers["location"].endswith("oauth=connected"), response.headers
    connection = client.get("/api/v1/plugins/google/connections", headers=headers).json()[0]
    return connection, endpoint


class TestManifest:
    def test_google_read_and_write_services_are_separate_switches(self, client):
        manifest = load_manifests()["google"]
        services = {s.id: s.scopes for s in manifest.services}
        read_services = {
            "gmail",
            "drive",
            "calendar",
            "docs",
            "sheets",
            "slides",
            "contacts",
            "tasks",
        }
        assert set(services) == read_services | {
            "gmail-drafts",
            "gmail-send",
            "calendar-events",
            "docs-create",
            "proxy",
        }
        for service in read_services:
            scopes = services[service]
            assert scopes and all(s.endswith(".readonly") for s in scopes)
        assert services["gmail-drafts"] == ("https://www.googleapis.com/auth/gmail.compose",)
        assert services["gmail-send"] == ("https://www.googleapis.com/auth/gmail.send",)
        assert services["calendar-events"] == ("https://www.googleapis.com/auth/calendar.events",)
        assert services["docs-create"] == ("https://www.googleapis.com/auth/drive.file",)
        assert all(
            tool.risk == "read" and tool.handler == "sync.pull"
            for tool in manifest.tools
            if tool.name.endswith("_SYNC")
        )
        http_tools = [tool for tool in manifest.tools if tool.handler == "http.request"]
        assert len(http_tools) == 12
        assert len([tool for tool in http_tools if tool.risk == "read"]) == 8
        assert len([tool for tool in http_tools if tool.risk != "read"]) == 4
        assert {tool.service for tool in manifest.tools} == set(services)
        plugin = next(
            p for p in client.get("/api/v1/plugins", headers=OWNER).json() if p["id"] == "google"
        )
        assert plugin["enabled"] is False and plugin["can_sync"] is True
        assert plugin["oauth_ready"] is False


class TestOAuth:
    def test_start_is_refused_until_configured_and_switched_on(self, client, monkeypatch):
        url = "/api/v1/plugins/google/oauth/start"
        assert client.post(url, headers=OWNER, json={}).status_code == 503
        monkeypatch.setattr(
            get_settings(), "plugin_oauth_clients", json.dumps({"google": {"client_id": "c"}})
        )
        assert client.post(url, headers=OWNER, json={}).json()["detail"] == "vault_not_configured"
        monkeypatch.setattr(
            get_settings(), "vault_key", base64.urlsafe_b64encode(os.urandom(32)).decode()
        )
        refused = client.post(url, headers=OWNER, json={})
        assert refused.status_code == 409 and refused.json()["detail"] == "plugin_not_enabled"

    def test_consent_asks_only_for_switched_on_scopes_with_pkce(self, client, google_ready):
        _enable(client, ["gmail", "calendar"])
        params = _start(client)
        assert params["scope"][0].split() == [
            "https://www.googleapis.com/auth/calendar.readonly",
            "https://www.googleapis.com/auth/gmail.readonly",
        ]
        assert params["code_challenge_method"] == ["S256"]
        assert params["redirect_uri"] == [
            "https://brain.example/api/v1/plugins/google/oauth/callback"
        ]
        assert params["access_type"] == ["offline"]
        state = params["state"][0]
        with SessionLocal() as db:
            row = db.scalars(select(OAuthState)).one()
            assert row.state_hash == hashlib.sha256(state.encode()).hexdigest()
            assert state not in (row.state_hash, row.code_verifier)
            challenge = (
                base64.urlsafe_b64encode(hashlib.sha256(row.code_verifier.encode()).digest())
                .decode()
                .rstrip("=")
            )
        assert params["code_challenge"] == [challenge]

    def test_callback_saves_a_vaulted_connection_for_whoever_started(
        self, client, google_ready, monkeypatch
    ):
        connection, endpoint = _connect(client, monkeypatch, headers=MEMBER)
        sent = endpoint.calls[0]
        assert sent["grant_type"] == "authorization_code" and sent["code"] == "auth-code"
        with SessionLocal() as db:
            row = db.get(PluginConnection, connection["id"])
            verifier_ok = len(sent["code_verifier"]) >= 43
            assert verifier_ok and row.alias == "default"
            assert vault.access_token(db, row) == ACCESS
            assert vault.stored_refresh_token(db, row) == REFRESH
            details = " ".join(e.detail for e in db.scalars(select(AuditEvent)))
        assert client.get("/api/v1/plugins/google/connections", headers=OWNER).json() == []
        listed_connections = client.get("/api/v1/plugins/google/connections", headers=MEMBER).json()
        assert listed_connections[0]["health"] == "connected"
        listed = json.dumps(listed_connections)
        for secret in (ACCESS, REFRESH, "auth-code"):
            assert secret not in listed and secret not in details

    def test_state_is_single_use(self, client, google_ready, monkeypatch):
        _enable(client, ["gmail"])
        endpoint = TokenEndpoint()
        monkeypatch.setattr(oauth.httpx, "post", endpoint)
        state = _start(client)["state"][0]
        assert _callback(client, state).headers["location"].endswith("oauth=connected")
        assert _callback(client, state).headers["location"].endswith("oauth=invalid_state")
        assert len(endpoint.calls) == 1

    def test_expired_wrong_plugin_and_denied_states_never_reach_google(
        self, client, google_ready, monkeypatch
    ):
        _enable(client, ["gmail"])
        endpoint = TokenEndpoint()
        monkeypatch.setattr(oauth.httpx, "post", endpoint)
        expired = _start(client)["state"][0]
        with SessionLocal() as db:
            for row in db.scalars(select(OAuthState)):
                row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
            db.commit()
        assert _callback(client, expired).headers["location"].endswith("oauth=state_expired")
        other = _start(client)["state"][0]
        wrong = client.get(
            "/api/v1/plugins/notion/oauth/callback",
            params={"state": other, "code": "c"},
            follow_redirects=False,
        )
        assert wrong.headers["location"].endswith("oauth=invalid_state")
        denied = _callback(client, other, code="", error="access_denied")
        assert denied.headers["location"].endswith("oauth=denied")
        assert _callback(client, other).headers["location"].endswith("oauth=invalid_state")
        assert endpoint.calls == []
        with SessionLocal() as db:
            assert db.scalar(select(func.count()).select_from(PluginConnection)) == 0

    def test_rejected_exchange_saves_nothing(self, client, google_ready, monkeypatch):
        _enable(client, ["gmail"])
        monkeypatch.setattr(oauth.httpx, "post", TokenEndpoint({"error": "bad"}, status=400))
        state = _start(client)["state"][0]
        location = _callback(client, state).headers["location"]
        assert location.endswith("oauth=token_exchange_rejected")
        with SessionLocal() as db:
            assert db.scalar(select(func.count()).select_from(PluginConnection)) == 0

    def test_start_binds_the_flow_to_the_browser_with_an_httponly_cookie(
        self, client, google_ready
    ):
        _enable(client, ["gmail"])
        response = client.post(
            "/api/v1/plugins/google/oauth/start", headers=OWNER, json={"alias": "default"}
        )
        state = parse_qs(urlparse(response.json()["authorize_url"]).query)["state"][0]
        cookie = response.headers["set-cookie"]
        name = oauth.binding_cookie_name(state)
        assert cookie.startswith(f"{name}=")
        for attribute in ("HttpOnly", "SameSite=lax", "Secure", "Max-Age=600"):
            assert attribute in cookie
        assert "Path=/api/v1/plugins/google/oauth/callback" in cookie
        nonce = client.cookies.get(name)
        assert nonce and nonce not in response.text and nonce != state
        with SessionLocal() as db:
            row = db.scalars(select(OAuthState)).one()
            assert row.browser_binding_hash == hashlib.sha256(nonce.encode()).hexdigest()

    def test_consent_link_finished_in_another_browser_creates_no_connection(
        self, client, google_ready, monkeypatch
    ):
        _enable(client, ["gmail"])
        endpoint = TokenEndpoint()
        monkeypatch.setattr(oauth.httpx, "post", endpoint)
        state = _start(client, headers=MEMBER)["state"][0]
        initiator_cookies = dict(client.cookies)
        client.cookies.clear()
        location = _callback(client, state).headers["location"]
        assert location.endswith("oauth=browser_mismatch")
        client.cookies.update(initiator_cookies)
        assert _callback(client, state).headers["location"].endswith("oauth=invalid_state")
        assert endpoint.calls == []
        with SessionLocal() as db:
            assert db.scalar(select(func.count()).select_from(PluginConnection)) == 0
            assert db.scalar(select(func.count()).select_from(OAuthState)) == 0

    def test_nonce_from_another_flow_does_not_complete_this_one(
        self, client, google_ready, monkeypatch
    ):
        _enable(client, ["gmail"])
        endpoint = TokenEndpoint()
        monkeypatch.setattr(oauth.httpx, "post", endpoint)
        victim_state = _start(client, headers=MEMBER)["state"][0]
        own_state = _start(client, headers=OWNER, alias="mine")["state"][0]
        own_nonce = client.cookies.get(oauth.binding_cookie_name(own_state))
        client.cookies.clear()
        client.cookies.set(oauth.binding_cookie_name(victim_state), own_nonce)
        location = _callback(client, victim_state).headers["location"]
        assert location.endswith("oauth=browser_mismatch")
        assert endpoint.calls == []
        with SessionLocal() as db:
            assert db.scalar(select(func.count()).select_from(PluginConnection)) == 0

    def test_callback_clears_the_binding_cookie(self, client, google_ready, monkeypatch):
        _enable(client, ["gmail"])
        monkeypatch.setattr(oauth.httpx, "post", TokenEndpoint())
        state = _start(client)["state"][0]
        response = _callback(client, state)
        assert response.headers["location"].endswith("oauth=connected")
        assert oauth.binding_cookie_name(state) in response.headers["set-cookie"]
        assert client.cookies.get(oauth.binding_cookie_name(state)) is None

    def _cli_start(self, client, headers=OWNER, port=8765):
        response = client.post(
            "/api/v1/plugins/google/oauth/start",
            headers=headers,
            json={"alias": "default", "cli_redirect_port": port},
        )
        assert response.status_code == 200, response.text
        assert "set-cookie" not in response.headers
        return parse_qs(urlparse(response.json()["authorize_url"]).query)["state"][0]

    def _cli_consent(self, client, state, **params):
        client.cookies.clear()
        response = _callback(client, state, **params)
        assert response.status_code == 303
        target = urlparse(response.headers["location"])
        assert (target.scheme, target.netloc, target.path) == (
            "http",
            "127.0.0.1:8765",
            "/oauth/callback",
        )
        return parse_qs(target.query)

    def _confirm(self, client, state, confirmation, headers=OWNER):
        return client.post(
            "/api/v1/plugins/google/oauth/confirm",
            headers=headers,
            json={"state": state, "confirmation": confirmation},
        )

    def test_cli_flow_connects_only_after_the_initiator_confirms(
        self, client, google_ready, monkeypatch
    ):
        _enable(client, ["gmail"])
        endpoint = TokenEndpoint()
        monkeypatch.setattr(oauth.httpx, "post", endpoint)
        state = self._cli_start(client, headers=MEMBER)
        confirmation = self._cli_consent(client, state)["confirmation"][0]
        assert endpoint.calls == []
        with SessionLocal() as db:
            assert db.scalar(select(func.count()).select_from(PluginConnection)) == 0
            row = db.scalars(select(OAuthState)).one()
            assert confirmation not in (row.confirmation_hash, row.authorization_code)
        confirmed = self._confirm(client, state, confirmation, headers=MEMBER)
        assert confirmed.status_code == 200, confirmed.text
        assert confirmed.json()["health"] == "connected"
        assert endpoint.calls[0]["code"] == "auth-code"
        with SessionLocal() as db:
            row = db.get(PluginConnection, confirmed.json()["id"])
            assert vault.access_token(db, row) == ACCESS
        assert client.get("/api/v1/plugins/google/connections", headers=OWNER).json() == []
        mine = client.get("/api/v1/plugins/google/connections", headers=MEMBER).json()
        assert [c["id"] for c in mine] == [confirmed.json()["id"]]
        again = self._confirm(client, state, confirmation, headers=MEMBER)
        assert again.status_code == 409 and again.json()["detail"] == "invalid_state"
        assert len(endpoint.calls) == 1

    def test_cli_confirmation_from_anyone_but_the_initiator_is_refused(
        self, client, google_ready, monkeypatch
    ):
        _enable(client, ["gmail"])
        endpoint = TokenEndpoint()
        monkeypatch.setattr(oauth.httpx, "post", endpoint)
        state = self._cli_start(client, headers=MEMBER)
        confirmation = self._cli_consent(client, state)["confirmation"][0]
        refused = self._confirm(client, state, confirmation, headers=OWNER)
        assert refused.status_code == 403 and refused.json()["detail"] == "not_initiator"
        assert endpoint.calls == []
        with SessionLocal() as db:
            assert db.scalar(select(func.count()).select_from(PluginConnection)) == 0

    def test_cli_wrong_confirmation_burns_the_flow(self, client, google_ready, monkeypatch):
        _enable(client, ["gmail"])
        endpoint = TokenEndpoint()
        monkeypatch.setattr(oauth.httpx, "post", endpoint)
        state = self._cli_start(client)
        early = self._confirm(client, state, "guess")
        assert early.status_code == 409 and early.json()["detail"] == "consent_pending"
        confirmation = self._cli_consent(client, state)["confirmation"][0]
        wrong = self._confirm(client, state, "guess")
        assert wrong.status_code == 409 and wrong.json()["detail"] == "invalid_confirmation"
        late = self._confirm(client, state, confirmation)
        assert late.status_code == 409 and late.json()["detail"] == "invalid_state"
        assert endpoint.calls == []
        with SessionLocal() as db:
            assert db.scalar(select(func.count()).select_from(PluginConnection)) == 0

    def test_cli_callback_is_single_use_and_reports_denial(self, client, google_ready, monkeypatch):
        _enable(client, ["gmail"])
        monkeypatch.setattr(oauth.httpx, "post", TokenEndpoint())
        state = self._cli_start(client)
        assert "confirmation" in self._cli_consent(client, state)
        replayed = self._cli_consent(client, state, code="attacker-code")
        assert replayed == {"error": ["invalid_state"]}
        with SessionLocal() as db:
            assert db.scalar(select(func.count()).select_from(OAuthState)) == 0
        denied_state = self._cli_start(client)
        denied = self._cli_consent(client, denied_state, code="", error="access_denied")
        assert denied == {"error": ["denied"]}
        with SessionLocal() as db:
            assert db.scalar(select(func.count()).select_from(OAuthState)) == 0

    def test_cli_state_never_completes_through_the_browser_path(
        self, client, google_ready, monkeypatch
    ):
        _enable(client, ["gmail"])
        endpoint = TokenEndpoint()
        monkeypatch.setattr(oauth.httpx, "post", endpoint)
        state = self._cli_start(client)
        with SessionLocal() as db, pytest.raises(oauth.OAuthError, match="browser_mismatch"):
            oauth.complete(db, "google", state, "auth-code", "")
        assert endpoint.calls == []

    def test_starting_a_flow_sweeps_expired_held_codes(self, client, google_ready, monkeypatch):
        _enable(client, ["gmail"])
        monkeypatch.setattr(oauth.httpx, "post", TokenEndpoint())
        state = self._cli_start(client)
        assert "confirmation" in self._cli_consent(client, state)
        with SessionLocal() as db:
            row = db.scalars(select(OAuthState)).one()
            row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
            db.commit()
        self._cli_start(client)
        with SessionLocal() as db:
            rows = db.scalars(select(OAuthState)).all()
            assert [r.authorization_code for r in rows] == [""]

    def test_cli_port_must_be_unprivileged(self, client, google_ready):
        _enable(client, ["gmail"])
        for port in (80, 70000):
            response = client.post(
                "/api/v1/plugins/google/oauth/start",
                headers=OWNER,
                json={"alias": "default", "cli_redirect_port": port},
            )
            assert response.status_code == 422

    def test_reconnecting_keeps_the_refresh_token_google_does_not_resend(
        self, client, google_ready, monkeypatch
    ):
        first, _ = _connect(client, monkeypatch)
        again = TokenEndpoint({"access_token": "ya29.second", "expires_in": 3600})
        monkeypatch.setattr(oauth.httpx, "post", again)
        _callback(client, _start(client)["state"][0])
        with SessionLocal() as db:
            rows = db.scalars(select(PluginConnection)).all()
            assert [r.id for r in rows] == [first["id"]]
            assert vault.access_token(db, rows[0]) == "ya29.second"
            assert vault.stored_refresh_token(db, rows[0]) == REFRESH

    def test_reconnect_reactivates_and_replaces_the_same_alias_connection(
        self, client, google_ready, monkeypatch
    ):
        first, _ = _connect(client, monkeypatch)
        with SessionLocal() as db:
            row = db.get(PluginConnection, first["id"])
            row.status = "needs_reconnect"
            db.commit()

        endpoint = TokenEndpoint(
            {"access_token": "ya29.reconnected", "refresh_token": "1//new", "expires_in": 3600}
        )
        monkeypatch.setattr(oauth.httpx, "post", endpoint)
        _callback(client, _start(client)["state"][0])

        connections = client.get("/api/v1/plugins/google/connections", headers=OWNER).json()
        assert len(connections) == 1
        assert connections[0]["id"] == first["id"]
        assert connections[0]["status"] == "active"
        assert connections[0]["health"] == "connected"
        with SessionLocal() as db:
            rows = db.scalars(select(PluginConnection)).all()
            assert len(rows) == 1
            assert vault.access_token(db, rows[0]) == "ya29.reconnected"
            assert vault.stored_refresh_token(db, rows[0]) == "1//new"
            assert db.scalar(select(func.count()).select_from(VaultEntry)) == 1

    @pytest.mark.parametrize(
        ("error", "status"),
        [
            ("invalid_grant", 400),
            ("invalid_client", 401),
            ("unauthorized_client", 400),
        ],
    )
    def test_rejected_refresh_marks_connection_for_reconnect(
        self, client, google_ready, monkeypatch, error, status
    ):
        connection, _ = _connect(client, monkeypatch)
        monkeypatch.setattr(oauth.httpx, "post", TokenEndpoint({"error": error}, status=status))
        with SessionLocal() as db:
            row = db.get(PluginConnection, connection["id"])
            entry = db.get(VaultEntry, row.id)
            entry.expires_at = datetime.now(UTC) - timedelta(seconds=1)
            db.commit()
            refresher = runtime.oauth_refresher(db, row.workspace_id, load_manifests()["google"])
            with pytest.raises(vault.CredentialUnavailable, match="refresh_rejected"):
                vault.access_token(db, row, refresher=refresher)

        listed = client.get("/api/v1/plugins/google/connections", headers=OWNER).json()
        assert listed[0]["status"] == "needs_reconnect"
        assert listed[0]["health"] == "needs_reconnect"

    def test_transient_refresh_failure_keeps_connection_active_then_refreshes(
        self, client, google_ready, monkeypatch
    ):
        connection, _ = _connect(client, monkeypatch)
        responses = [
            TokenEndpoint({"error": "temporarily_unavailable"}, status=503),
            TokenEndpoint({"access_token": "ya29.malformed", "expires_in": []}),
            TokenEndpoint(
                {"access_token": "ya29.recovered", "refresh_token": REFRESH, "expires_in": 3600}
            ),
        ]
        monkeypatch.setattr(
            oauth.httpx,
            "post",
            lambda *args, **kwargs: responses.pop(0)(*args, **kwargs),
        )
        with SessionLocal() as db:
            row = db.get(PluginConnection, connection["id"])
            entry = db.get(VaultEntry, row.id)
            entry.expires_at = datetime.now(UTC) - timedelta(seconds=1)
            db.commit()
            refresher = runtime.oauth_refresher(db, row.workspace_id, load_manifests()["google"])
            with pytest.raises(vault.CredentialUnavailable, match="refresh_failed"):
                vault.access_token(db, row, refresher=refresher)
            assert row.status == "active"
            with pytest.raises(vault.CredentialUnavailable, match="refresh_failed"):
                vault.access_token(db, row, refresher=refresher)
            assert row.status == "active"
            assert vault.access_token(db, row, refresher=refresher) == "ya29.recovered"
            assert row.status == "active"

    def test_rejected_refresh_does_not_overwrite_a_concurrent_successful_refresh(
        self, client, google_ready, monkeypatch
    ):
        connection, _ = _connect(client, monkeypatch)
        with SessionLocal() as db:
            row = db.get(PluginConnection, connection["id"])
            entry = db.get(VaultEntry, row.id)
            entry.expires_at = datetime.now(UTC) - timedelta(seconds=1)
            db.commit()

            def rejected_after_winner(_bundle):
                with SessionLocal() as other:
                    winner = other.get(PluginConnection, connection["id"])
                    vault.store(
                        other,
                        winner,
                        vault.TokenBundle(
                            access_token="ya29.concurrent-winner",
                            refresh_token=REFRESH,
                            expires_at=datetime.now(UTC) + timedelta(hours=1),
                        ),
                    )
                    other.commit()
                raise vault.CredentialUnavailable("refresh_rejected")

            with pytest.raises(vault.CredentialUnavailable, match="refresh_rejected"):
                vault.access_token(db, row, refresher=rejected_after_winner)

        listed = client.get("/api/v1/plugins/google/connections", headers=OWNER).json()
        assert listed[0]["status"] == "active"
        assert listed[0]["health"] == "connected"
        with SessionLocal() as db:
            row = db.get(PluginConnection, connection["id"])
            assert vault.access_token(db, row) == "ya29.concurrent-winner"

    def test_expired_connection_without_refresh_token_reports_expired_health(
        self, client, google_ready, monkeypatch
    ):
        connection, _ = _connect(client, monkeypatch)
        with SessionLocal() as db:
            row = db.get(PluginConnection, connection["id"])
            vault.store(
                db,
                row,
                vault.TokenBundle(
                    access_token="ya29.expired",
                    expires_at=datetime.now(UTC) - timedelta(seconds=1),
                ),
            )
            db.commit()

        listed = client.get("/api/v1/plugins/google/connections", headers=OWNER).json()
        assert listed[0]["health"] == "expired"


def _fake_google(monkeypatch, pages, seen=None):
    """Route google._get by URL prefix to canned JSON or text."""

    def fake(url, token, params=None, *, as_text=False):
        if seen is not None:
            seen.append((url, token, params))
        for prefix, value in pages.items():
            if url.startswith(prefix):
                return value(params) if callable(value) else value
        raise AssertionError(f"unexpected {url}")

    monkeypatch.setattr(google, "_get", fake)


def _calendar_page(summary="Planning review", updated="2026-12-19T10:00:00.000Z", desc=BODY):
    return {
        "https://www.googleapis.com/calendar/v3/calendars/primary/events": {
            "items": [
                {
                    "id": "evt1",
                    "summary": summary,
                    "updated": updated,
                    "description": desc,
                    "start": {"dateTime": "2026-12-24T10:00:00Z"},
                    "attendees": [{"email": "a@example.com"}],
                }
            ]
        }
    }


def _job(client, connection, service="calendar", headers=OWNER):
    return client.post(
        "/api/v1/sync-jobs",
        headers=headers,
        json={"connection_id": connection["id"], "service": service},
    )


def _run(now=RUN_AT):
    with SessionLocal() as db:
        return sync.run_due(db, "worker-test", now)


class TestSyncRunner:
    @pytest.fixture
    def calendar_job(self, client, google_ready, monkeypatch):
        body = {
            "access_token": ACCESS,
            "refresh_token": REFRESH,
            "expires_in": 3600,
            "scope": "https://www.googleapis.com/auth/calendar.readonly",
        }
        connection, _ = _connect(client, monkeypatch, services=("calendar",), body=body)
        created = _job(client, connection)
        assert created.status_code == 201, created.text
        with SessionLocal() as db:
            # Pin the schedule so the runner's clock is independent of wall time.
            db.get(SyncJob, created.json()["id"]).next_run_at = RUN_AT - timedelta(minutes=1)
            db.commit()
        return created.json()

    def test_job_needs_a_switched_on_service_and_a_granted_scope(
        self, client, google_ready, monkeypatch
    ):
        connection, _ = _connect(client, monkeypatch, services=("gmail",))
        assert _job(client, connection, "calendar").json()["detail"] == "plugin_not_enabled"
        _enable(client, ["gmail", "tasks"])
        assert _job(client, connection, "tasks").json()["detail"] == "scope_not_granted"
        assert _job(client, connection, "gmail").status_code == 201
        assert _job(client, connection, "gmail").json()["detail"] == "already_syncing"
        assert _job(client, connection, "gmail", headers=MEMBER).status_code == 404

    def test_new_items_land_as_proposals_and_never_as_knowledge(
        self, client, calendar_job, monkeypatch
    ):
        seen: list = []
        _fake_google(monkeypatch, _calendar_page(), seen)
        assert _run() == 1
        assert seen[0][1] == ACCESS
        with SessionLocal() as db:
            source = db.scalars(select(Source)).one()
            assert source.title == "Planning review" and source.sensitivity == "private"
            assert "Attendees: a@example.com" in source.content
            assert db.scalar(select(func.count()).select_from(Knowledge)) == 0
            assert all(p.status == "proposed" for p in db.scalars(select(Proposal)))
            job = db.get(SyncJob, calendar_job["id"])
            assert job.status == "idle" and job.cursor == "2026-12-19T10:00:00.000Z"
            assert job.next_run_at.replace(tzinfo=UTC) == RUN_AT + timedelta(minutes=60)
            assert job.items_synced == 1
        listed = client.get("/api/v1/sync-jobs", headers=OWNER).json()
        assert "cursor" not in listed[0] and ACCESS not in json.dumps(listed)

    def test_unchanged_items_are_skipped_and_changed_ones_add_a_version(
        self, client, calendar_job, monkeypatch
    ):
        _fake_google(monkeypatch, _calendar_page())
        _run()
        later = RUN_AT + timedelta(hours=2)
        assert _run(later) == 0
        _fake_google(
            monkeypatch,
            _calendar_page(updated="2026-12-20T09:00:00.000Z", desc=BODY + " Bring the roadmap."),
        )
        assert _run(later + timedelta(hours=2)) == 1
        with SessionLocal() as db:
            sources = db.scalars(select(Source)).all()
            assert len(sources) == 1
            versions = db.scalars(
                select(SourceVersion).where(SourceVersion.source_id == sources[0].id)
            ).all()
            assert len(versions) == 2
            assert len({v.content_hash for v in versions}) == 2
            assert db.scalar(select(func.count()).select_from(Knowledge)) == 0

    def test_a_deleted_source_is_not_brought_back(self, client, calendar_job, monkeypatch):
        _fake_google(monkeypatch, _calendar_page())
        _run()
        with SessionLocal() as db:
            source_id = db.scalars(select(Source.id)).one()
        assert client.delete(f"/api/v1/sources/{source_id}", headers=OWNER).status_code == 200
        _fake_google(monkeypatch, _calendar_page(updated="2026-12-20T09:00:00.000Z"))
        assert _run(RUN_AT + timedelta(hours=2)) == 0
        with SessionLocal() as db:
            assert db.scalar(select(func.count()).select_from(Source)) == 0
            assert db.scalar(select(func.count()).select_from(SyncedItem)) == 1

    def test_switching_the_service_off_pauses_without_calling_google(
        self, client, calendar_job, monkeypatch
    ):
        seen: list = []
        _fake_google(monkeypatch, _calendar_page(), seen)
        client.patch("/api/v1/plugins/google", headers=OWNER, json={"services": []})
        assert _run() == 0
        assert seen == []
        with SessionLocal() as db:
            job = db.get(SyncJob, calendar_job["id"])
            assert job.status == "paused" and job.last_error == "plugin_not_enabled"

    def test_revoking_the_connection_pauses_its_jobs(self, client, calendar_job, monkeypatch):
        seen: list = []
        _fake_google(monkeypatch, _calendar_page(), seen)
        connection_id = calendar_job["connection_id"]
        deleted = client.delete(
            f"/api/v1/plugins/google/connections/{connection_id}", headers=OWNER
        )
        assert deleted.status_code == 204
        assert _run() == 0 and seen == []
        job = client.get("/api/v1/sync-jobs", headers=OWNER).json()[0]
        assert job["status"] == "paused" and job["last_error"] == "connection_revoked"

    def test_oauth_reconnect_resumes_only_jobs_paused_for_reconnect(
        self, client, calendar_job, monkeypatch
    ):
        with SessionLocal() as db:
            job = db.get(SyncJob, calendar_job["id"])
            connection = db.get(PluginConnection, job.connection_id)
            connection.status = "needs_reconnect"
            job.status = "running"
            job.claimed_by = "worker-test"
            job.claimed_at = RUN_AT
            stopped = SyncJob(
                id="sync_stopped",
                workspace_id=job.workspace_id,
                user_id=job.user_id,
                connection_id=job.connection_id,
                plugin_id=job.plugin_id,
                service=job.service,
                status="paused",
                last_error="plugin_not_enabled",
            )
            revoked = SyncJob(
                id="sync_revoked",
                workspace_id=job.workspace_id,
                user_id=job.user_id,
                connection_id=job.connection_id,
                plugin_id=job.plugin_id,
                service=job.service,
                status="paused",
                last_error="connection_revoked",
            )
            db.add_all([stopped, revoked])
            db.commit()
            assert sync.run_job(db, job.id, "worker-test", now=RUN_AT) == 0
            assert job.status == "paused"
            assert job.pause_reason == "needs_reconnect"

        monkeypatch.setattr(
            oauth.httpx,
            "post",
            TokenEndpoint(
                {
                    "access_token": "ya29.reconnected",
                    "refresh_token": REFRESH,
                    "expires_in": 3600,
                }
            ),
        )
        state = _start(client, alias="default")["state"][0]
        callback = _callback(client, state)
        assert callback.headers["location"].endswith("oauth=connected")

        with SessionLocal() as db:
            resumed = db.get(SyncJob, calendar_job["id"])
            assert resumed.status == "idle"
            assert resumed.pause_reason == ""
            assert resumed.last_error == ""
            assert resumed.next_run_at.replace(tzinfo=UTC) <= datetime.now(UTC)
            assert db.get(SyncJob, "sync_stopped").status == "paused"
            assert db.get(SyncJob, "sync_stopped").last_error == "plugin_not_enabled"
            assert db.get(SyncJob, "sync_revoked").status == "paused"
            assert db.get(SyncJob, "sync_revoked").last_error == "connection_revoked"

    def test_provider_failure_backs_off_without_leaking_the_token(
        self, client, calendar_job, monkeypatch
    ):
        def fail(url, token, params=None, *, as_text=False):
            raise google.ConnectorError("Provider returned 500")

        monkeypatch.setattr(google, "_get", fail)
        assert _run() == 0
        with SessionLocal() as db:
            job = db.get(SyncJob, calendar_job["id"])
            assert job.status == "error" and ACCESS not in job.last_error
            assert job.next_run_at.replace(tzinfo=UTC) == RUN_AT + sync.ERROR_BACKOFF
        _fake_google(monkeypatch, _calendar_page())
        assert _run(RUN_AT + timedelta(minutes=5)) == 0
        rerun = client.post(f"/api/v1/sync-jobs/{calendar_job['id']}/run", headers=OWNER)
        assert rerun.json()["status"] == "idle"

    def test_two_workers_cannot_claim_the_same_job(self, client, calendar_job):
        with SessionLocal() as one, SessionLocal() as two:
            first = sync.claim_due(one, "worker-a", RUN_AT)
            second = sync.claim_due(two, "worker-b", RUN_AT)
        assert first == [calendar_job["id"]] and second == []
        stale = RUN_AT + sync.LEASE + timedelta(seconds=1)
        with SessionLocal() as db:
            assert sync.claim_due(db, "worker-b", stale) == [calendar_job["id"]]

    def test_deleting_a_job_keeps_its_sources(self, client, calendar_job, monkeypatch):
        _fake_google(monkeypatch, _calendar_page())
        _run()
        assert (
            client.delete(f"/api/v1/sync-jobs/{calendar_job['id']}", headers=OWNER).status_code
            == 204
        )
        with SessionLocal() as db:
            assert db.scalar(select(func.count()).select_from(Source)) == 1
            assert db.scalar(select(func.count()).select_from(SyncJob)) == 0

    def test_sync_job_columns_migration_is_idempotent(self, client):
        with engine.begin() as connection:
            connection.execute(text("ALTER TABLE sync_jobs DROP COLUMN pause_reason"))
        assert add_sync_job_columns() == ["sync_jobs.pause_reason"]
        assert add_sync_job_columns() == []

    def test_oauth_state_binding_migration_is_idempotent(self, client):
        with engine.begin() as connection:
            connection.execute(text("ALTER TABLE oauth_states DROP COLUMN browser_binding_hash"))
        assert add_oauth_state_binding_columns() == ["oauth_states.browser_binding_hash"]
        assert add_oauth_state_binding_columns() == []


def _b64(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")


class TestPullers:
    def test_gmail_reads_plain_text_oldest_first_and_moves_the_cursor(self, monkeypatch):
        seen: list = []
        message = {
            "internalDate": "1797770000000",
            "payload": {
                "mimeType": "multipart/alternative",
                "headers": [
                    {"name": "Subject", "value": "Launch plan"},
                    {"name": "From", "value": "lead@example.com"},
                ],
                "parts": [
                    {"mimeType": "text/html", "body": {"data": _b64("<p>html</p>")}},
                    {"mimeType": "text/plain", "body": {"data": _b64(BODY)}},
                ],
            },
        }
        _fake_google(
            monkeypatch,
            {
                f"{google.GMAIL}/": message,
                google.GMAIL: {"messages": [{"id": "m2"}, {"id": "m1"}]},
            },
            seen,
        )
        result = google.pull("gmail", ACCESS, "", NOW)
        assert [d.external_id for d in result.docs] == ["gmail:m1", "gmail:m2"]
        assert result.docs[0].title == "Launch plan"
        assert "From: lead@example.com" in result.docs[0].content
        assert BODY in result.docs[0].content and "html" not in result.docs[0].content
        assert result.cursor == "1797770000"
        assert seen[0][2]["q"] == "newer_than:30d"
        google.pull("gmail", ACCESS, result.cursor, NOW)
        assert seen[3][2]["q"] == "after:1797770000"

    def test_drive_reads_text_files_and_leaves_native_files_to_their_switches(self, monkeypatch):
        seen: list = []
        files = {
            "files": [
                {
                    "id": "f1",
                    "name": "notes.md",
                    "mimeType": "text/markdown",
                    "modifiedTime": "2026-12-19T08:00:00.000Z",
                },
                {
                    "id": "f2",
                    "name": "scan.pdf",
                    "mimeType": "application/pdf",
                    "modifiedTime": "2026-12-19T09:00:00.000Z",
                },
            ]
        }
        _fake_google(monkeypatch, {f"{google.DRIVE}/f1": BODY, google.DRIVE: files}, seen)
        result = google.pull("drive", ACCESS, "", NOW)
        assert [(d.external_id, d.content) for d in result.docs] == [("drive:f1", BODY)]
        assert result.cursor == "2026-12-19T09:00:00.000Z"
        query = seen[0][2]["q"]
        assert "modifiedTime >= '2026-11-20T12:00:00Z'" in query
        assert all(f"mimeType != '{m}'" in query for m in google.NATIVE)

    def test_docs_sheets_and_slides_read_through_their_own_apis(self, monkeypatch):
        listing = {"files": [{"id": "x1", "name": "Plan", "modifiedTime": "2026-12-19T08:00:00Z"}]}
        _fake_google(
            monkeypatch,
            {
                "https://docs.googleapis.com/v1/documents/x1": {
                    "title": "Plan doc",
                    "body": {
                        "content": [
                            {"paragraph": {"elements": [{"textRun": {"content": "Intro line\n"}}]}},
                            {
                                "table": {
                                    "tableRows": [
                                        {
                                            "tableCells": [
                                                {
                                                    "content": [
                                                        {
                                                            "paragraph": {
                                                                "elements": [
                                                                    {
                                                                        "textRun": {
                                                                            "content": "Cell A\n"
                                                                        }
                                                                    }
                                                                ]
                                                            }
                                                        }
                                                    ]
                                                }
                                            ]
                                        }
                                    ]
                                }
                            },
                        ]
                    },
                },
                "https://sheets.googleapis.com/v4/spreadsheets/x1/values/": {
                    "values": [["Owner", "Due"], ["Ana", "Friday"]]
                },
                "https://sheets.googleapis.com/v4/spreadsheets/x1": {
                    "sheets": [{"properties": {"title": "Q1 'plan'"}}]
                },
                "https://slides.googleapis.com/v1/presentations/x1": {
                    "title": "Deck",
                    "slides": [
                        {
                            "pageElements": [
                                {
                                    "shape": {
                                        "text": {
                                            "textElements": [{"textRun": {"content": "Roadmap"}}]
                                        }
                                    }
                                }
                            ]
                        }
                    ],
                },
                google.DRIVE: listing,
            },
        )
        doc = google.pull("docs", ACCESS, "", NOW).docs[0]
        assert doc.title == "Plan doc" and doc.content == "Intro line\nCell A\n"
        sheet = google.pull("sheets", ACCESS, "", NOW).docs[0]
        assert sheet.content == "## Q1 'plan'\nOwner\tDue\nAna\tFriday"
        assert google.repr_range("Q1 'plan'") == "'Q1 ''plan'''"
        deck = google.pull("slides", ACCESS, "", NOW)
        assert deck.docs[0].content == "Slide 1\nRoadmap"
        assert deck.cursor == "2026-12-19T08:00:00Z"

    def test_calendar_first_sync_looks_back_two_weeks(self, monkeypatch):
        seen: list = []
        _fake_google(monkeypatch, _calendar_page(), seen)
        result = google.pull("calendar", ACCESS, "", NOW)
        assert seen[0][2]["updatedMin"] == "2026-12-06T12:00:00Z"
        assert result.docs[0].content.startswith("Event: Planning review")

    def test_contacts_and_tasks(self, monkeypatch):
        _fake_google(
            monkeypatch,
            {
                "https://people.googleapis.com/v1/people/me/connections": {
                    "connections": [
                        {
                            "resourceName": "people/c1",
                            "names": [{"displayName": "Ana Lima"}],
                            "emailAddresses": [{"value": "ana@example.com"}],
                            "organizations": [{"name": "Acme", "title": "CTO"}],
                            "metadata": {"sources": [{"updateTime": "2026-12-18T00:00:00Z"}]},
                        }
                    ]
                },
                "https://tasks.googleapis.com/tasks/v1/users/@me/lists": {
                    "items": [{"id": "L1", "title": "Work"}]
                },
                "https://tasks.googleapis.com/tasks/v1/lists/L1/tasks": {
                    "items": [
                        {"id": "t2", "title": "Ship", "updated": "2026-12-19T00:00:00Z"},
                        {
                            "id": "t1",
                            "title": "Draft",
                            "updated": "2026-12-18T00:00:00Z",
                            "status": "needsAction",
                            "notes": "First draft of the memo.",
                        },
                    ]
                },
            },
        )
        person = google.pull("contacts", ACCESS, "", NOW).docs[0]
        assert person.external_id == "contacts:people/c1"
        assert "Organization: Acme" in person.content and person.modified.startswith("2026-12-18")
        tasks = google.pull("tasks", ACCESS, "", NOW)
        assert [d.external_id for d in tasks.docs] == ["tasks:t1", "tasks:t2"]
        assert "List: Work" in tasks.docs[0].content and tasks.cursor == "2026-12-19T00:00:00Z"

    def test_unknown_service_is_refused(self):
        with pytest.raises(google.ConnectorError):
            google.pull("photos", ACCESS, "", NOW)
