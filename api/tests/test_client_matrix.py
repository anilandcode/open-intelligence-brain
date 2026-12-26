"""Each documented client connection shape works against the real ASGI app."""

from __future__ import annotations

import pytest

from brain.client_matrix import (
    CONFIDENTIAL_CLIENT,
    PROFILES,
    main,
    probe_profile,
    probe_rest,
    render,
    run,
)

BASE = "http://testserver"
SHAPES = [(profile, auth) for profile in PROFILES for auth in profile.auth]


def test_matrix_names_every_requested_client():
    assert {profile.name for profile in PROFILES} >= {
        "Antigravity",
        "Google Gemini app",
        "Grok Build",
        "Grok Bot",
        "grok.com",
        "ChatGPT",
        "Codex",
        "Claude Code",
        "Hermes Agent",
    }


@pytest.mark.parametrize(
    ("profile", "auth"), SHAPES, ids=[f"{profile.key}-{auth}" for profile, auth in SHAPES]
)
def test_client_shape_reaches_job_handoff(client, headers, profile, auth):
    results = {r.auth: r for r in probe_profile(client, BASE, profile, headers["X-Brain-Token"])}
    result = results[auth]
    assert result.ok, result.error
    assert result.steps[-1] == "job_create + job_resume ok"
    if auth == "oauth":
        assert any(profile.redirect_uri in step for step in result.steps)


def test_hosted_only_clients_cannot_send_a_static_header():
    hosted = {p.name: p.auth for p in PROFILES if p.needs_public_https}
    assert hosted["ChatGPT"] == ("oauth",)
    assert hosted["Google Gemini app"] == ("oauth",)
    assert hosted["grok.com"] == ("oauth",)


def test_secret_based_dynamic_client_fails_closed(client, headers):
    (result,) = probe_profile(client, BASE, CONFIDENTIAL_CLIENT, headers["X-Brain-Token"])
    assert not result.ok
    assert "token -> HTTP 401" in (result.error or "")
    # Registration and consent succeed; only the unverifiable secret is refused.
    assert any(step.startswith("authorize + consent ok") for step in result.steps)


def test_oauth_probe_rejects_a_wrong_brain_token(client):
    (result,) = probe_profile(client, BASE, PROFILES[-3], "not-a-brain-token")
    assert not result.ok


def test_rest_path_hands_off_a_job(client, headers):
    result = probe_rest(client, BASE, headers["X-Brain-Token"])
    assert result.ok, result.error


def test_run_and_render_report_expected_outcomes(client, headers):
    results = run(client, BASE, headers["X-Brain-Token"])
    assert all(result.as_expected for result in results)
    table = render(results)
    assert "unsupported, fails closed" in table
    assert "FAIL |" not in table
    assert headers["X-Brain-Token"] not in table


def test_cli_requires_a_token(monkeypatch):
    monkeypatch.delenv("BRAIN_TOKEN", raising=False)
    with pytest.raises(SystemExit):
        main(["--base-url", BASE])
