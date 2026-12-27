"""A hosted provider chain using the real laptop protocol and a stub runner."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Event

import pytest
from sqlalchemy import select
from test_workspaces import FIRM_A, FIRM_B, _seed_workspaces

from brain import model_router
from brain.config import get_settings
from brain.credentials import create_api_credential
from brain.database import SessionLocal
from brain.engine import LLMExtractionEngine
from brain.laptop_bridge import ONLINE_TTL_SECONDS, LaptopBridgeJob, LaptopBridgeToken, hash_token
from brain.laptop_bridge_client import BridgeHTTPError, LaptopBridgeClient
from brain.models import DEFAULT_WORKSPACE_ID, Workspace, now_utc
from brain.plugins import egress

BRIDGE = "/api/v1/laptop-bridge"
PROVIDERS = "/api/v1/model-providers"
REQUEST = model_router.ChatRequest("system context", "user prompt", 0.3, True)


@pytest.fixture(autouse=True)
def hosted(client, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "env", "production")
    monkeypatch.setattr(settings, "public_base_url", "https://brain.example.com")
    monkeypatch.setattr(settings, "strict_local", False)
    monkeypatch.setattr(model_router, "_resting", {})


def mint(client, headers):
    response = client.post(f"{BRIDGE}/tokens", headers=headers, json={"name": "My laptop"})
    assert response.status_code == 201, response.text
    assert response.headers["cache-control"] == "no-store"
    return response.json()


def create_provider(client, headers, **overrides):
    return client.post(
        PROVIDERS,
        headers=headers,
        json={
            "name": "Laptop Codex",
            "kind": "laptop_bridge",
            "base_url": "bridge://codex_cli",
            "model": "default",
            "timeout": 4.0,
            **overrides,
        },
    )


def bearer(token):
    return {"Authorization": f"Bearer {token['token']}"}


def laptop(client, token, runner=None, kind="codex_cli"):
    return LaptopBridgeClient(
        str(client.base_url), token["token"], [kind], runner=runner, http_client=client
    )


def chain(workspace_id=DEFAULT_WORKSPACE_ID):
    with SessionLocal() as db:
        result = model_router.registry_chain(db, workspace_id)
    assert result is not None
    return result


def test_hosted_round_trip(client, headers):
    token = mint(client, headers)
    assert token["online"] is False
    with SessionLocal() as db:
        stored = db.get(LaptopBridgeToken, token["id"])
        assert stored.token_hash == hash_token(token["token"])
        assert stored.token_hash != token["token"]

    response = create_provider(client, headers, model="gpt-stub", timeout=None)
    assert response.status_code == 201, response.text
    provider = response.json()
    assert provider["zero_cost"] is True and provider["keys"] == [] and provider["timeout"] == 180.0
    assert create_provider(client, headers, name="Direct", kind="codex_cli").status_code == 409
    calls = []

    def runner(kind, request, *, model):
        calls.append((kind, request, model))
        return '{"stub": true}', 13, 5

    bridge = laptop(client, token, runner)
    links = chain()
    engine = LLMExtractionEngine(base_url=links[0].base_url, chain=tuple(links))
    assert not engine.available().available
    assert bridge.register()["workspace_id"] == DEFAULT_WORKSPACE_ID
    assert bridge.heartbeat()["ok"]
    [listed] = client.get(f"{BRIDGE}/tokens", headers=headers).json()
    assert listed["id"] == token["id"] and listed["online"] and "token" not in listed
    assert engine.available().available
    assert bridge.poll_once() is False

    stop = Event()
    with ThreadPoolExecutor() as pool:
        worker = pool.submit(bridge.run_forever, stop, 0.05)
        try:
            answer = pool.submit(model_router.complete, links, REQUEST).result(timeout=4)
        finally:
            stop.set()
        worker.result(timeout=2)

    assert calls == [("codex_cli", REQUEST, "gpt-stub")]
    assert answer == model_router.Completion(
        '{"stub": true}', provider["id"], provider["name"], "gpt-stub", 13, 5
    )
    with SessionLocal() as db:
        job = db.scalar(select(LaptopBridgeJob))
        assert (job.status, job.system_prompt, job.user_prompt, job.result_text) == (
            "completed",
            "",
            "",
            None,
        )


@pytest.mark.parametrize("presence", ["unregistered", "stale", "incompatible"])
def test_offline_laptop_falls_back(client, headers, monkeypatch, presence):
    monkeypatch.setattr(get_settings(), "vault_key", "A" * 43)
    monkeypatch.setattr(egress, "validate_public_host", lambda host: None)
    fallback = create_provider(
        client,
        headers,
        name="Fallback",
        kind="openai_chat",
        base_url="https://provider.example",
        api_keys=["stub-key"],
    )
    assert fallback.status_code == 201, fallback.text
    assert create_provider(client, headers).status_code == 201
    token = mint(client, headers)
    if presence == "incompatible":
        laptop(client, token, kind="claude_code").register()
    elif presence == "stale":
        laptop(client, token).register()
        with SessionLocal.begin() as db:
            db.get(LaptopBridgeToken, token["id"]).last_seen_at = now_utc() - timedelta(
                seconds=ONLINE_TTL_SECONDS + 1
            )
    links = chain()
    assert [link.kind for link in links] == ["laptop_bridge", "openai_chat"]

    def stub_fallback(endpoint, key, request):
        return model_router.Completion("fallback", endpoint.id, endpoint.name, endpoint.model)

    monkeypatch.setitem(model_router.ADAPTERS, "openai_chat", stub_fallback)
    with pytest.raises(model_router.EndpointError, match="bridge_offline"):
        model_router.ADAPTERS["laptop_bridge"](links[0], "", REQUEST)
    assert model_router.complete(links, REQUEST).text == "fallback"
    with SessionLocal() as db:
        assert db.scalar(select(LaptopBridgeJob)) is None


def test_revoked_token_fails_every_protocol_operation(client, headers):
    token = mint(client, headers)
    laptop(client, token).register()
    assert create_provider(client, headers).status_code == 201
    response = client.post(f"{BRIDGE}/tokens/{token['id']}/revoke", headers=headers)
    assert response.status_code == 200
    assert response.json()["revoked_at"] and response.json()["online"] is False
    for path, body in (
        ("/register", {"agent_kinds": ["codex_cli"], "bridge_id": "reconnect"}),
        ("/heartbeat", {}),
        ("/jobs/claim", {}),
        ("/jobs/unknown/result", {"ok": True, "fence_token": 1, "text": "no"}),
    ):
        response = client.post(BRIDGE + path, headers=bearer(token), json=body)
        assert response.status_code == 401, response.text
    [link] = chain()
    with pytest.raises(model_router.EndpointError, match="bridge_offline"):
        model_router.ADAPTERS[link.kind](link, "", REQUEST)


def test_cross_workspace_and_wrong_fence_cannot_complete_a_lease(client):
    _seed_workspaces()
    token_a, token_b = mint(client, FIRM_A), mint(client, FIRM_B)
    laptop(client, token_a).register()
    laptop(client, token_b).register()
    assert create_provider(client, FIRM_A).status_code == 201
    assert client.post(f"{BRIDGE}/tokens/{token_a['id']}/revoke", headers=FIRM_B).status_code == 404
    assert [row["id"] for row in client.get(f"{BRIDGE}/tokens", headers=FIRM_B).json()] == [
        token_b["id"]
    ]

    links = chain("ws_acme")
    with ThreadPoolExecutor() as pool:
        request = pool.submit(model_router.complete, links, REQUEST)
        [claim, empty] = [
            pool.submit(
                client.post,
                f"{BRIDGE}/jobs/claim",
                headers=bearer(token_a),
                json={"wait_seconds": 2},
            )
            for _ in range(2)
        ]
        assert client.post(f"{BRIDGE}/jobs/claim", headers=bearer(token_b)).json() == {"job": None}
        jobs = [response.result(timeout=3).json()["job"] for response in (claim, empty)]
        assert jobs.count(None) == 1
        job = next(job for job in jobs if job is not None)
        result_url = f"{BRIDGE}/jobs/{job['id']}/result"
        result = {"fence_token": job["fence_token"], "ok": True, "text": "correct"}
        assert client.post(result_url, headers=bearer(token_b), json=result).status_code == 404
        another = mint(client, FIRM_A)
        assert client.post(result_url, headers=bearer(another), json=result).status_code == 409
        assert (
            client.post(
                result_url,
                headers=bearer(token_a),
                json={**result, "fence_token": job["fence_token"] + 1},
            ).status_code
            == 409
        )
        assert client.post(result_url, headers=bearer(token_a), json=result).status_code == 200
        assert client.post(result_url, headers=bearer(token_a), json=result).status_code == 409
        assert request.result(timeout=2).text == "correct"


@pytest.mark.parametrize("failure", ["agent_not_signed_in", "empty", "timeout"])
def test_failing_job_is_not_a_completion(client, headers, failure):
    token = mint(client, headers)
    response = create_provider(client, headers, timeout=0.15 if failure == "timeout" else 3.0)
    assert response.status_code == 201, response.text

    def runner(kind, request, *, model):
        if failure == "empty":
            return " ", None, None
        raise model_router.EndpointError(failure)

    bridge = laptop(client, token, runner)
    bridge.register()
    [link] = chain()
    expected = {"empty": "bridge_agent_failed", "timeout": "bridge_timeout"}.get(failure, failure)
    with ThreadPoolExecutor() as pool:
        request = pool.submit(model_router.ADAPTERS[link.kind], link, "", REQUEST)
        if failure != "timeout":
            assert bridge.poll_once(wait_seconds=2.0)
        with pytest.raises(model_router.EndpointError, match=expected):
            request.result(timeout=4)
    assert bridge.poll_once() is False
    with SessionLocal() as db:
        job = db.scalar(select(LaptopBridgeJob))
        assert job.status == ("expired" if failure == "timeout" else "failed")
        assert (job.system_prompt, job.user_prompt, job.result_text) == ("", "", None)


def test_limited_admin_cannot_delegate_private_prompts(client):
    with SessionLocal.begin() as db:
        token, _ = create_api_credential(
            db,
            db.get(Workspace, DEFAULT_WORKSPACE_ID),
            role="admin",
            scopes=["admin"],
            max_sensitivity="internal",
        )
    response = client.post(
        f"{BRIDGE}/tokens", headers={"X-Brain-Token": token}, json={"name": "Private laptop"}
    )
    assert response.status_code == 403
    assert response.json()["detail"] == "bridge_requires_private_access"


def test_provider_rejects_invalid_bridge_url_and_api_keys(client, headers):
    assert create_provider(client, headers, base_url="https://example.com").status_code == 422
    assert create_provider(client, headers, api_keys=["stub"]).status_code == 422
    provider = create_provider(client, headers).json()
    path = f"{PROVIDERS}/{provider['id']}"
    assert (
        client.patch(
            path, headers=headers, json={"base_url": "bridge://codex_cli/extra"}
        ).status_code
        == 422
    )
    changed = client.patch(path, headers=headers, json={"base_url": "bridge://claude_code"})
    assert changed.status_code == 200
    assert chain()[0].base_url == "bridge://claude_code"


def test_client_stops_if_registration_is_unauthorized(client):
    bridge = LaptopBridgeClient(str(client.base_url), "invalid", ["codex_cli"], http_client=client)
    with pytest.raises(BridgeHTTPError) as refused:
        bridge.run_forever()
    assert refused.value.status_code == 401
