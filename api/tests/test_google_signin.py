"""Google sign-in, explicit first-owner bootstrap, and login audit logging."""

import pytest

from brain.config import Settings
from brain.identity import (
    FirebaseIdentityProvider,
    GoogleIdentityProvider,
    IdentityError,
    LocalIdentityProvider,
    get_identity_provider,
)


class TestGoogleProvider:
    def test_factory_returns_google_provider(self):
        provider = get_identity_provider(
            Settings(
                identity_provider="google",
                identity_google_client_id="cid.apps.googleusercontent.com",
            )
        )
        assert isinstance(provider, GoogleIdentityProvider)
        assert provider.name == "google"

    def test_factory_fails_closed_without_client_id(self):
        with pytest.raises(ValueError):
            get_identity_provider(
                Settings(identity_provider="google", identity_google_client_id="")
            )

    def test_rejects_empty_credential(self):
        provider = GoogleIdentityProvider("cid.apps.googleusercontent.com")
        with pytest.raises(IdentityError):
            provider.verify("")

    def test_rejects_unverifiable_token_with_one_message(self):
        provider = GoogleIdentityProvider("cid.apps.googleusercontent.com")
        with pytest.raises(IdentityError, match="Sign-in failed"):
            provider.verify("not-a-real-google-token", nonce="n1")

    def test_maps_real_google_claims(self, monkeypatch):
        # Happy path with Google's real claims shape. Guard against the failure
        # this suite once masked: `google-auth` is an optional extra, and without
        # it the lazy import fails with the SAME message as a bad token, so the
        # rejection tests above passed while every real sign-in 401'd. Importing
        # the real module here turns a missing extra into a loud test failure.
        from google.oauth2 import id_token as google_id_token

        monkeypatch.setattr(
            google_id_token,
            "verify_oauth2_token",
            lambda credential, request, audience: {
                "iss": "https://accounts.google.com",
                "aud": audience,
                "sub": "google-sub-122883344",
                "email": "anil.pervaiz01@gmail.com",
                "email_verified": True,
                "name": "Anil Pervaiz",
                "picture": "https://lh3.googleusercontent.com/a/google-profile",
                "nonce": "n1",
            },
        )
        provider = GoogleIdentityProvider("cid.apps.googleusercontent.com")
        identity = provider.verify("header.payload.signature", nonce="n1")
        assert identity.provider == "google"
        assert identity.subject == "google-sub-122883344"
        assert identity.email == "anil.pervaiz01@gmail.com"
        assert identity.display_name == "Anil Pervaiz"
        assert identity.picture_url == "https://lh3.googleusercontent.com/a/google-profile"

    def test_maps_firebase_picture_claim(self, monkeypatch):
        from google.oauth2 import id_token as google_id_token

        monkeypatch.setattr(
            google_id_token,
            "verify_firebase_token",
            lambda credential, request, audience: {
                "sub": "firebase-sub",
                "email": "person@example.com",
                "name": "Firebase Person",
                "picture": "https://lh3.googleusercontent.com/a/firebase-profile",
            },
        )
        identity = FirebaseIdentityProvider("brain-project").verify("firebase-token")
        assert identity.picture_url == "https://lh3.googleusercontent.com/a/firebase-profile"

    def test_rejects_unverified_email(self, monkeypatch):
        from google.oauth2 import id_token as google_id_token

        monkeypatch.setattr(
            google_id_token,
            "verify_oauth2_token",
            lambda credential, request, audience: {
                "sub": "s1",
                "email_verified": False,
                "nonce": "n1",
            },
        )
        provider = GoogleIdentityProvider("cid.apps.googleusercontent.com")
        with pytest.raises(IdentityError, match="Sign-in failed"):
            provider.verify("header.payload.signature", nonce="n1")

    def test_rejects_claims_without_sub(self, monkeypatch):
        # The Google sub is the identity key; a token without one must never
        # fall back to the email (or anything else) as the key.
        from google.oauth2 import id_token as google_id_token

        monkeypatch.setattr(
            google_id_token,
            "verify_oauth2_token",
            lambda credential, request, audience: {"email": "a@example.com", "nonce": "n1"},
        )
        provider = GoogleIdentityProvider("cid.apps.googleusercontent.com")
        with pytest.raises(IdentityError, match="Sign-in failed"):
            provider.verify("header.payload.signature", nonce="n1")

    @pytest.mark.parametrize(
        ("token_nonce", "presented"),
        [("n1", None), ("n1", ""), ("n1", "n2"), (None, "n1"), (123, "n1")],
    )
    def test_rejects_missing_or_mismatched_nonce(self, monkeypatch, token_nonce, presented):
        # The implicit id_token flow relies on the nonce to bind a token to the
        # sign-in that asked for it; without the check a captured token replays.
        from google.oauth2 import id_token as google_id_token

        claims = {"sub": "s1", "email_verified": True}
        if token_nonce is not None:
            claims["nonce"] = token_nonce
        monkeypatch.setattr(
            google_id_token, "verify_oauth2_token", lambda credential, request, audience: claims
        )
        provider = GoogleIdentityProvider("cid.apps.googleusercontent.com")
        with pytest.raises(IdentityError, match="Sign-in failed"):
            provider.verify("header.payload.signature", nonce=presented)


@pytest.fixture
def google_login(client, monkeypatch):
    """The real Google provider behind the login route, with Google's signature
    check stubbed to return claims carrying whatever nonce the token names."""
    from google.oauth2 import id_token as google_id_token

    def fake_verify(credential, request, audience):
        nonce = credential.removeprefix("token-for:")
        claims = {"sub": "google-sub-1", "email": "ann@example.com", "email_verified": True}
        if nonce != "<none>":
            claims["nonce"] = nonce
        return claims

    monkeypatch.setattr(google_id_token, "verify_oauth2_token", fake_verify)
    monkeypatch.setattr(
        "brain.sessions.get_identity_provider",
        lambda settings=None: GoogleIdentityProvider("cid.apps.googleusercontent.com"),
    )
    monkeypatch.setattr(
        "brain.identity.get_identity_provider",
        lambda settings=None: GoogleIdentityProvider("cid.apps.googleusercontent.com"),
    )

    def issue():
        response = client.post("/api/v1/auth/nonce")
        assert response.status_code == 200, response.text
        return response.json()["nonce"]

    def login(token_nonce, nonce):
        body = {"credential": f"token-for:{token_nonce}"}
        if nonce is not None:
            body["nonce"] = nonce
        return client.post("/api/v1/auth/login", json=body)

    return issue, login


class TestGoogleLoginNonce:
    def test_issued_nonce_signs_in(self, google_login):
        issue, login = google_login
        nonce = issue()
        response = login(nonce, nonce)
        assert response.status_code == 200, response.text
        assert response.json()["session_token"]

    def test_missing_nonce_is_401(self, google_login):
        issue, login = google_login
        nonce = issue()
        assert login(nonce, None).status_code == 401

    def test_token_without_nonce_claim_is_401(self, google_login):
        issue, login = google_login
        nonce = issue()
        assert login("<none>", nonce).status_code == 401

    def test_wrong_nonce_is_401(self, google_login):
        issue, login = google_login
        nonce = issue()
        other = issue()
        assert login(nonce, other).status_code == 401

    def test_nonce_the_server_never_issued_is_401(self, google_login):
        # A token whose claim matches what the caller sends is not enough: the
        # nonce must be one this server minted, or a stolen token could be
        # replayed by reading its own nonce claim.
        _issue, login = google_login
        assert login("attacker-chosen", "attacker-chosen").status_code == 401

    def test_replayed_token_is_401(self, google_login):
        issue, login = google_login
        nonce = issue()
        assert login(nonce, nonce).status_code == 200
        assert login(nonce, nonce).status_code == 401

    def test_expired_nonce_is_401(self, google_login):
        from datetime import UTC, datetime, timedelta

        from sqlalchemy import update

        from brain.database import SessionLocal
        from brain.models import LoginNonce

        issue, login = google_login
        nonce = issue()
        with SessionLocal() as db:
            db.execute(
                update(LoginNonce).values(expires_at=datetime.now(UTC) - timedelta(minutes=1))
            )
            db.commit()
        assert login(nonce, nonce).status_code == 401

    def test_nonce_is_stored_only_as_a_hash(self, google_login):
        from sqlalchemy import select

        from brain.database import SessionLocal
        from brain.models import LoginNonce

        issue, _login = google_login
        nonce = issue()
        with SessionLocal() as db:
            hashes = list(db.scalars(select(LoginNonce.nonce_hash)).all())
        assert nonce not in hashes
        assert len(hashes) >= 1

    def test_nonce_route_is_absent_without_a_nonce_provider(self, client):
        assert client.post("/api/v1/auth/nonce").status_code == 404


def _sign_in(client, monkeypatch, credential, subject, name):
    monkeypatch.setattr(
        "brain.sessions.get_identity_provider",
        lambda settings=None, _c=credential, _s=subject, _n=name: LocalIdentityProvider(
            {_c: {"subject": _s, "email": f"{_s}@example.com", "display_name": _n}}
        ),
    )
    response = client.post("/api/v1/auth/login", json={"credential": credential})
    assert response.status_code == 200
    return response.json()["session_token"]


class TestBootstrapAndLogging:
    def test_login_grants_identity_and_is_logged_but_no_reach(self, client, monkeypatch):
        session = _sign_in(client, monkeypatch, "dev-ann", "ann-1", "Ann")
        assert session, "a session must be issued"

        from sqlalchemy import select

        from brain.database import SessionLocal
        from brain.models import AuditEvent, User, UserSession, WorkspaceMember

        with SessionLocal() as db:
            user = db.scalar(select(User).where(User.provider_subject == "ann-1"))
            assert user is not None
            # login is logged: the session row (who / when / client) …
            assert db.scalar(select(UserSession).where(UserSession.user_id == user.id)) is not None
            # … and an entry in the audit trail alongside every operation
            assert (
                db.scalar(select(AuditEvent).where(AuditEvent.action == "auth.login")) is not None
            )
            # … but NO reach: a login alone grants no membership (the invariant)
            assert (
                db.scalar(select(WorkspaceMember).where(WorkspaceMember.user_id == user.id)) is None
            )

    def test_bootstrap_claims_first_owner(self, client, monkeypatch):
        session = _sign_in(client, monkeypatch, "dev-ann", "ann-1", "Ann")
        response = client.post("/api/v1/auth/bootstrap", headers={"X-Brain-Session": session})
        assert response.status_code == 200
        assert response.json()["memberships"][0]["role"] == "owner"

        from sqlalchemy import select

        from brain.database import SessionLocal
        from brain.models import AuditEvent, User, WorkspaceMember

        with SessionLocal() as db:
            user = db.scalar(select(User).where(User.provider_subject == "ann-1"))
            member = db.scalar(select(WorkspaceMember).where(WorkspaceMember.user_id == user.id))
            assert member is not None and member.role == "owner"
            assert (
                db.scalar(select(AuditEvent).where(AuditEvent.action == "auth.bootstrap"))
                is not None
            )

    def test_bootstrap_fails_once_a_member_exists(self, client, monkeypatch):
        first = _sign_in(client, monkeypatch, "dev-ann", "ann-1", "Ann")
        assert (
            client.post("/api/v1/auth/bootstrap", headers={"X-Brain-Session": first}).status_code
            == 200
        )

        second = _sign_in(client, monkeypatch, "dev-bob", "bob-2", "Bob")
        # Bob cannot seize a Brain that already has a home — bootstrap fails closed
        assert (
            client.post("/api/v1/auth/bootstrap", headers={"X-Brain-Session": second}).status_code
            == 409
        )


class TestSessionReachesEveryRouter:
    """A human session must be accepted by every router's access dependency.

    `studio_api` and `mcp_http` once kept token-only copies of the resolver and
    401'd valid sessions. The console loads its whole workspace in one batch, so
    a single such 401 wiped the session and bounced a signed-in owner back to
    the sign-in gate with "That credential was refused".
    """

    ROUTES = (
        "/api/v1/overview",
        "/api/v1/studio/interviews",
        "/api/v1/studio/drafts",
        "/api/v1/mcp/tools",
        "/api/v1/mcp/connections",
    )

    def test_session_reaches_every_router_after_claim(self, client, monkeypatch):
        session = _sign_in(client, monkeypatch, "dev-ann", "ann-1", "Ann")
        claim = client.post("/api/v1/auth/bootstrap", headers={"X-Brain-Session": session})
        assert claim.status_code == 200, claim.text
        for path in self.ROUTES:
            response = client.get(path, headers={"X-Brain-Session": session})
            assert response.status_code == 200, f"{path}: {response.status_code} {response.text}"

    def test_both_credential_classes_are_refused_together(self, client, monkeypatch, headers):
        # "Send exactly one credential" on EVERY router: a token-only router
        # would happily have taken the machine token and ignored the session,
        # silently attributing a human's request to the token.
        session = _sign_in(client, monkeypatch, "dev-ann", "ann-1", "Ann")
        client.post("/api/v1/auth/bootstrap", headers={"X-Brain-Session": session})
        for path in self.ROUTES:
            response = client.get(path, headers={**headers, "X-Brain-Session": session})
            assert response.status_code == 401, f"{path} accepted two credential classes"
