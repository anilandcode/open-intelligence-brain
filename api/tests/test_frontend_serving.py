"""The console's files, and the paths that must never be answered with its HTML."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from brain.main import mount_frontend


@pytest.fixture
def site(tmp_path):
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<html>console</html>", encoding="utf-8")
    (dist / "assets" / "index-abc123.js").write_text("export {}", encoding="utf-8")
    (dist / "favicon.svg").write_text("<svg/>", encoding="utf-8")
    (tmp_path / ".env").write_text("SECRET=1", encoding="utf-8")
    app = FastAPI()
    mount_frontend(app, dist)
    return TestClient(app)


@pytest.mark.parametrize("path", ["/", "/index.html", "/some/client/route"])
def test_console_page_is_always_revalidated_and_has_a_policy(site, path):
    response = site.get(path)
    assert response.status_code == 200
    assert "console" in response.text
    assert response.headers["cache-control"] == "no-cache"
    policy = response.headers["content-security-policy"]
    assert "script-src 'self'" in policy
    assert "frame-ancestors 'none'" in policy


def test_hashed_assets_are_cached_for_good_and_plain_files_are_not(site):
    assert "immutable" in site.get("/assets/index-abc123.js").headers["cache-control"]
    assert "immutable" not in site.get("/favicon.svg").headers["cache-control"]


@pytest.mark.parametrize(
    "path",
    [
        "/api/v1/nope",
        "/v1/nope",
        "/health/nope",
        "/mcp/nope",
        "/assets/index-from-last-release.js",
        "/%2e%2e%2f.env",
    ],
)
def test_missing_things_are_missing(site, path):
    response = site.get(path)
    assert response.status_code == 404
    assert "SECRET" not in response.text
    assert "console" not in response.text
