"""Public-deployment guards: no published owner token, no demo data, no open claim."""

import logging

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from brain.access import ensure_default_workspace, grant_workspace
from brain.config import Settings
from brain.database import SessionLocal
from brain.deploy_guard import (
    LoopbackOnlyMiddleware,
    UnsafeDeployment,
    check_owner_token,
    report_or_retire_stale_owner_grants,
    serves_loopback_only,
    should_seed_demo,
    trusted_hosts,
)
from brain.models import WorkspaceGrant

PUBLIC = "https://brain.example.com"
STRONG = "x" * 40


class TestPublicDetection:
    @pytest.mark.parametrize(
        "url,public",
        [
            ("http://127.0.0.1:8000", False),
            ("https://localhost:8443", False),
            ("http://brain.example.com", False),
            (PUBLIC, True),
        ],
    )
    def test_https_on_a_real_host_is_public(self, url, public):
        assert Settings(public_base_url=url).is_public_deployment is public


class TestOwnerToken:
    def test_default_token_refused_on_public(self):
        with pytest.raises(UnsafeDeployment):
            check_owner_token(Settings(public_base_url=PUBLIC, owner_token="local-dev-token"))

    def test_empty_token_refused_on_public(self):
        with pytest.raises(UnsafeDeployment):
            check_owner_token(Settings(public_base_url=PUBLIC, owner_token=""))

    def test_default_token_allowed_locally(self):
        check_owner_token(Settings(owner_token="local-dev-token"))

    @pytest.mark.parametrize("host", ["0.0.0.0", "::", "10.0.1.5", "brain.internal"])
    def test_default_token_refused_on_non_loopback_bind(self, host):
        with pytest.raises(UnsafeDeployment):
            check_owner_token(Settings(bind_host=host, owner_token="local-dev-token"))

    def test_empty_token_refused_on_non_loopback_bind(self):
        with pytest.raises(UnsafeDeployment):
            check_owner_token(Settings(bind_host="0.0.0.0", owner_token=""))

    @pytest.mark.parametrize("host", ["127.0.0.1", "127.0.0.2", "localhost", "::1", "[::1]"])
    def test_default_token_allowed_on_loopback_bind(self, host):
        check_owner_token(Settings(bind_host=host, owner_token="local-dev-token"))

    def test_custom_token_allowed_on_non_loopback_bind(self):
        check_owner_token(Settings(bind_host="0.0.0.0", owner_token=STRONG))

    def test_short_token_warns_but_boots(self, caplog):
        with caplog.at_level(logging.WARNING):
            check_owner_token(
                Settings(public_base_url=PUBLIC, owner_token="custom-but-under-32-chars")
            )
        assert "shorter than" in caplog.text

    @pytest.mark.parametrize("token", ["local-dev-token", "", "short-but-custom"])
    @pytest.mark.parametrize("env", ["production", "staging", "prod"])
    def test_weak_token_refused_outside_development(self, token, env):
        with pytest.raises(UnsafeDeployment):
            check_owner_token(Settings(env=env, owner_token=token))

    @pytest.mark.parametrize("token", ["short-but-custom", "x" * 19])
    def test_short_token_refused_on_non_loopback_bind(self, token):
        with pytest.raises(UnsafeDeployment):
            check_owner_token(Settings(bind_host="0.0.0.0", owner_token=token))

    def test_short_token_refused_on_public(self):
        with pytest.raises(UnsafeDeployment):
            check_owner_token(Settings(public_base_url=PUBLIC, owner_token="short-but-custom"))

    @pytest.mark.parametrize("env", ["development", "test", "Development"])
    def test_weak_token_allowed_in_development_on_loopback(self, env):
        check_owner_token(Settings(env=env, owner_token="local-dev-token"))

    def test_strong_token_allowed_outside_development(self):
        check_owner_token(Settings(env="staging", owner_token=STRONG))


def _ok_app(settings: Settings) -> FastAPI:
    app = FastAPI()

    @app.get("/ping")
    def ping():
        return {"ok": True}

    if serves_loopback_only(settings):
        app.add_middleware(LoopbackOnlyMiddleware)
    return app


class TestLoopbackOnly:
    def test_weak_token_serves_loopback_only(self):
        assert serves_loopback_only(Settings(owner_token="local-dev-token"))

    def test_strong_token_serves_the_network(self):
        assert not serves_loopback_only(Settings(owner_token=STRONG))

    def test_declared_bind_host_is_trusted(self):
        assert not serves_loopback_only(
            Settings(owner_token="local-dev-token", bind_host="127.0.0.1")
        )

    @pytest.mark.parametrize("base", ["http://127.0.0.1:8000", "http://[::1]:8000"])
    def test_loopback_connection_served(self, base):
        client = TestClient(_ok_app(Settings(owner_token="local-dev-token")), base_url=base)
        assert client.get("/ping").status_code == 200

    @pytest.mark.parametrize("base", ["http://192.168.1.5:8000", "http://10.0.0.2"])
    def test_network_connection_refused(self, base):
        client = TestClient(_ok_app(Settings(owner_token="local-dev-token")), base_url=base)
        response = client.get("/ping")
        assert response.status_code == 403
        assert "loopback" in response.text

    def test_network_connection_served_with_strong_token(self):
        client = TestClient(_ok_app(Settings(owner_token=STRONG)), base_url="http://192.168.1.5")
        assert client.get("/ping").status_code == 200


class TestTrustedHosts:
    def test_defaults_are_loopback(self, monkeypatch):
        monkeypatch.delenv("K_SERVICE", raising=False)
        hosts = trusted_hosts(Settings(allowed_hosts=""))
        assert set(hosts) == {"localhost", "127.0.0.1", "[::1]"}

    def test_public_and_configured_hosts(self, monkeypatch):
        monkeypatch.delenv("K_SERVICE", raising=False)
        hosts = trusted_hosts(
            Settings(
                public_base_url=PUBLIC,
                bind_host="10.0.1.5",
                allowed_hosts="Brain.LAN, *.example.org,fe80::1",
            )
        )
        assert {"brain.example.com", "10.0.1.5", "brain.lan", "*.example.org", "[fe80::1]"} <= set(
            hosts
        )

    def test_wildcard_bind_adds_nothing(self, monkeypatch):
        monkeypatch.delenv("K_SERVICE", raising=False)
        assert "0.0.0.0" not in trusted_hosts(Settings(bind_host="0.0.0.0", allowed_hosts=""))

    def test_cloud_run_urls(self, monkeypatch):
        monkeypatch.setenv("K_SERVICE", "brain")
        assert "*.run.app" in trusted_hosts(Settings(allowed_hosts=""))


class TestHostHeader:
    @pytest.mark.parametrize("host", ["evil.example", "attacker.test:8000", "127.0.0.1.nip.io"])
    def test_foreign_host_rejected(self, client, host):
        response = client.get("/health/live", headers={"Host": host})
        assert response.status_code == 400

    @pytest.mark.parametrize("host", ["localhost:8000", "127.0.0.1:8000", "[::1]:8000"])
    def test_loopback_host_served(self, client, host):
        assert client.get("/health/live", headers={"Host": host}).status_code == 200

    def test_foreign_host_rejected_on_mcp(self, client, headers):
        response = client.post(
            "/mcp",
            headers={**headers, "Host": "evil.example", "Content-Type": "application/json"},
            json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        )
        assert response.status_code == 400


class TestMcpTransportSecurity:
    def test_dns_rebinding_protection_enabled(self, monkeypatch):
        from brain.mcp_hosted import mcp_transport_security

        monkeypatch.delenv("K_SERVICE", raising=False)
        security = mcp_transport_security(Settings(public_base_url=PUBLIC, allowed_hosts=""))
        assert security.enable_dns_rebinding_protection
        assert security.validate_host and security.validate_origin
        assert {"127.0.0.1:*", "brain.example.com"} <= set(security.allowed_hosts)
        assert "https://brain.example.com" in security.allowed_origins
        assert "http://localhost:*" in security.allowed_origins
        assert not any("evil" in origin for origin in security.allowed_origins)

    def test_wildcard_hosts_left_to_app_middleware(self, monkeypatch):
        from brain.mcp_hosted import mcp_transport_security

        monkeypatch.setenv("K_SERVICE", "brain")
        security = mcp_transport_security(Settings(allowed_hosts=""))
        assert security.enable_dns_rebinding_protection
        assert not security.validate_host

    def test_foreign_origin_rejected(self, client, headers):
        response = client.post(
            "/mcp",
            headers={
                "Authorization": f"Bearer {headers['X-Brain-Token']}",
                "Origin": "https://evil.example",
                "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream",
            },
            json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        )
        assert response.status_code == 403
        assert "Origin" in response.text


class TestDemoSeed:
    def test_never_seeds_on_public(self):
        assert should_seed_demo(Settings(public_base_url=PUBLIC, seed_demo=True)) is False

    def test_seeds_locally_when_asked(self):
        assert should_seed_demo(Settings(seed_demo=True)) is True


class TestStaleOwnerGrants:
    def _grants(self):
        with SessionLocal() as db:
            workspace = ensure_default_workspace(db)
            grant_workspace(db, workspace, "current-owner-token", role="owner")
            grant_workspace(db, workspace, "rotated-old-token", role="owner")
            grant_workspace(db, workspace, "member-token", role="member")
            db.commit()

    def _principals(self):
        with SessionLocal() as db:
            return {row.principal for row in db.scalars(select(WorkspaceGrant)).all()}

    def test_reports_without_deleting_by_default(self, caplog):
        self._grants()
        with SessionLocal() as db, caplog.at_level(logging.WARNING):
            removed = report_or_retire_stale_owner_grants(
                db, Settings(owner_token="current-owner-token")
            )
            db.commit()
        assert removed == 0
        assert "rotated-old-token" in self._principals()
        assert "1 legacy owner grant" in caplog.text
        assert "rotated-old-token" not in caplog.text  # previews only, never the credential

    def test_retires_only_stale_owner_rows_when_enabled(self):
        self._grants()
        with SessionLocal() as db:
            removed = report_or_retire_stale_owner_grants(
                db,
                Settings(owner_token="current-owner-token", retire_legacy_owner_grants=True),
            )
            db.commit()
        assert removed == 1
        assert self._principals() == {"current-owner-token", "member-token"}


def _sign_in(client, monkeypatch, subject, email):
    from brain.identity import LocalIdentityProvider

    monkeypatch.setattr(
        "brain.sessions.get_identity_provider",
        lambda settings=None: LocalIdentityProvider(
            {f"dev-{subject}": {"subject": subject, "email": email, "display_name": subject}}
        ),
    )
    response = client.post("/api/v1/auth/login", json={"credential": f"dev-{subject}"})
    assert response.status_code == 200
    return response.json()["session_token"]


class TestBootstrapAllowlist:
    def _settings(self, monkeypatch, **overrides):
        monkeypatch.setattr("brain.auth_api.get_settings", lambda: Settings(**overrides))

    def test_public_brain_with_no_allowlist_refuses_every_claim(self, client, monkeypatch):
        self._settings(monkeypatch, public_base_url=PUBLIC, owner_token=STRONG)
        session = _sign_in(client, monkeypatch, "eve", "eve@example.com")
        response = client.post("/api/v1/auth/bootstrap", headers={"X-Brain-Session": session})
        assert response.status_code == 403

    def test_stranger_cannot_claim_an_allowlisted_brain(self, client, monkeypatch):
        self._settings(
            monkeypatch, public_base_url=PUBLIC, bootstrap_allowed_emails="owner@example.com"
        )
        session = _sign_in(client, monkeypatch, "eve", "eve@example.com")
        response = client.post("/api/v1/auth/bootstrap", headers={"X-Brain-Session": session})
        assert response.status_code == 403

    def test_allowlisted_owner_claims_case_insensitively(self, client, monkeypatch):
        self._settings(
            monkeypatch, public_base_url=PUBLIC, bootstrap_allowed_emails=" Owner@Example.com "
        )
        session = _sign_in(client, monkeypatch, "anil", "owner@example.com")
        response = client.post("/api/v1/auth/bootstrap", headers={"X-Brain-Session": session})
        assert response.status_code == 200
        assert response.json()["memberships"][0]["role"] == "owner"
