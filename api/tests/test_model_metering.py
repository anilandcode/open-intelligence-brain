from dataclasses import replace
from datetime import UTC, datetime

import pytest
from sqlalchemy import inspect, select

from brain import model_metering, model_router
from brain.config import get_settings
from brain.credentials import create_api_credential
from brain.database import SessionLocal, engine
from brain.migrate import ensure_model_usage_events_table
from brain.model_metering import ModelUsageEvent
from brain.models import Workspace, WorkspaceGrant, new_id
from brain.plugins.models import ModelProvider

URL = "/api/v1/model-providers/usage"
DEFAULT_WORKSPACE = "ws_default"
REQUEST = model_router.ChatRequest("not stored", "not stored")


def _success(endpoint, _key, _request):
    return model_router.Completion(
        "not stored", endpoint.id, endpoint.name, endpoint.model, 100, 50
    )


@pytest.fixture(autouse=True)
def stub_adapters(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "llm_api_key", "")
    monkeypatch.setattr(settings, "supermemory_api_key", "")
    monkeypatch.setattr(model_router, "_resting", {})
    monkeypatch.setitem(model_router.ADAPTERS, "openai_chat", _success)
    monkeypatch.setitem(model_router.ADAPTERS, "codex_cli", _success)


def _provider(name, *, workspace_id=DEFAULT_WORKSPACE, kind="openai_chat", position=0):
    with SessionLocal.begin() as db:
        provider = ModelProvider(
            id=new_id("mp"),
            workspace_id=workspace_id,
            name=name,
            kind=kind,
            model="gpt-4o",
            base_url="http://127.0.0.1/v1",
            position=position,
        )
        db.add(provider)
    return provider


def _complete(workspace_id=DEFAULT_WORKSPACE):
    with SessionLocal() as db:
        chain = model_router.registry_chain(db, workspace_id)
        assert chain
        return model_router.complete(chain, REQUEST)


def _events():
    with SessionLocal() as db:
        return db.scalars(select(ModelUsageEvent).order_by(ModelUsageEvent.created_at)).all()


@pytest.mark.parametrize(("kind", "cost"), [("openai_chat", 0.00075), ("codex_cli", 0.0)])
def test_attempt_stores_provider_model_tokens_and_cost(client, kind, cost):
    provider = _provider("stub", kind=kind)
    assert _complete().text == "not stored"
    (event,) = _events()
    assert (event.workspace_id, event.provider_id) == (DEFAULT_WORKSPACE, provider.id)
    assert (event.provider_name, event.provider_kind, event.model) == ("stub", kind, "gpt-4o")
    assert (event.input_tokens, event.output_tokens) == (100, 50)
    assert event.estimated_cost_usd == pytest.approx(cost)
    assert event.ok and not event.fallback and event.error_code is None


def test_failures_retries_and_provider_fallback(client, monkeypatch):
    first = _provider("first", position=0)
    second = _provider("second", position=1)
    third = _provider("third", position=2)

    def mixed(endpoint, key, request):
        if endpoint.id == first.id:
            if key == "stub-1":
                raise model_router.EndpointError("http_429", 429)
            raise model_router.EndpointError("http_503", 503)
        if endpoint.id == second.id:
            raise RuntimeError("not stored")
        return _success(endpoint, key, request)

    monkeypatch.setitem(model_router.ADAPTERS, "openai_chat", mixed)
    with SessionLocal() as db:
        chain = model_router.registry_chain(db, DEFAULT_WORKSPACE)
        chain[0] = replace(
            chain[0],
            keys=(model_router.ApiKey("key-1", "stub-1"), model_router.ApiKey("key-2", "stub-2")),
        )
        assert model_router.complete(chain, REQUEST).endpoint_id == third.id
    events = _events()
    assert [(row.provider_id, row.ok, row.fallback, row.error_code) for row in events] == [
        (first.id, False, False, "http_429"),
        (first.id, False, False, "http_503"),
        (second.id, False, True, "adapter_error"),
        (third.id, True, True, None),
    ]
    assert all(
        (row.input_tokens, row.output_tokens, row.estimated_cost_usd) == (0, 0, 0.0)
        for row in events[:3]
    )


def test_skipped_endpoint_counts_as_fallback_but_was_not_attempted(client):
    first = _provider("unregistered", kind="unsupported", position=0)
    second = _provider("next", position=1)
    assert _complete().endpoint_id == second.id
    (event,) = _events()
    assert event.provider_id != first.id and event.fallback


def test_nonregistry_and_missing_usage(client, monkeypatch):
    direct = model_router.Endpoint(None, "env", "", "gpt-4o", 30)
    assert model_router.complete([direct], REQUEST) is not None
    assert _events() == []

    def no_usage(endpoint, _key, _request):
        return model_router.Completion("not stored", endpoint.id, endpoint.name, endpoint.model)

    monkeypatch.setitem(model_router.ADAPTERS, "openai_chat", no_usage)
    _provider("stub")
    assert _complete() is not None
    (event,) = _events()
    assert (event.input_tokens, event.output_tokens, event.estimated_cost_usd) == (0, 0, 0.0)


def test_rollback_releases_sqlite_writer_and_does_not_lose_model_usage(client):
    provider = _provider("stub")
    with SessionLocal() as db:
        db.add(Workspace(id="rollback", slug="rollback", name="Rollback"))
        db.flush()
        assert (
            model_router.complete(
                model_router.registry_chain(db, DEFAULT_WORKSPACE), REQUEST
            ).endpoint_id
            == provider.id
        )
        db.rollback()
        assert db.get(Workspace, "rollback") is None
    (event,) = _events()
    assert event.provider_id == provider.id


def test_capture_meters_the_completion_inside_its_write_transaction(client, headers):
    provider = _provider("stub")
    response = client.post(
        "/api/v1/sources",
        headers=headers,
        json={"title": "Note", "kind": "note", "content": "This is content for a stub model."},
    )
    assert response.status_code == 201, response.text
    # Capture asks once for proposals (before commit) and again for engine indexing.
    assert [event.provider_id for event in _events()] == [provider.id, provider.id]


def test_laptop_bridge_meters_tokens_at_zero_cost_after_rollback(client, headers, monkeypatch):
    response = client.post(
        "/api/v1/model-providers",
        headers=headers,
        json={
            "name": "Laptop",
            "kind": "laptop_bridge",
            "base_url": "bridge://codex_cli",
            "model": "gpt-4o",
        },
    )
    assert response.status_code == 201, response.text
    provider_id = response.json()["id"]
    monkeypatch.setitem(model_router.ADAPTERS, "laptop_bridge", _success)
    with SessionLocal() as db:
        db.add(Workspace(id="rollback", slug="rollback", name="Rollback"))
        db.flush()
        chain = model_router.registry_chain(db, DEFAULT_WORKSPACE)
        assert model_router.complete(chain, REQUEST).endpoint_id == provider_id
        db.rollback()
        assert db.get(Workspace, "rollback") is None

    response = client.get(URL, headers=headers, params={"provider_id": provider_id})
    assert response.status_code == 200, response.text
    (usage,) = response.json()["providers"]
    assert usage["zero_cost"] is True
    assert usage["estimated_cost_usd"] == 0.0
    assert (usage["input_tokens"], usage["output_tokens"]) == (100, 50)


def test_storage_failure_does_not_affect_completion(client, monkeypatch, caplog):
    _provider("stub")

    def unavailable():
        raise RuntimeError("do not log storage error contents")

    monkeypatch.setattr(model_metering, "SessionLocal", unavailable)
    assert _complete().text == "not stored"
    assert "could not record model usage: RuntimeError" in caplog.text
    assert "do not log storage error contents" not in caplog.text


def test_usage_range_aggregation_and_workspace_isolation(client, headers, monkeypatch):
    with SessionLocal.begin() as db:
        db.add(Workspace(id="ws_other", slug="other", name="Other"))
        db.flush()
        db.add(
            WorkspaceGrant(
                id=new_id("wg"), workspace_id="ws_other", principal="other-token", role="owner"
            )
        )
    own = _provider("original")
    other = _provider("other", workspace_id="ws_other")
    failed = _provider("failed")
    current = datetime(2026, 1, 3, 12, 0, 0, tzinfo=UTC)
    monkeypatch.setattr(model_metering, "now_utc", lambda: current)
    with SessionLocal.begin() as db:
        db.get(ModelProvider, failed.id).enabled = False
    assert _complete().endpoint_id == own.id
    assert _complete("ws_other").endpoint_id == other.id

    current = current.replace(day=4)
    with SessionLocal.begin() as db:
        db.get(ModelProvider, own.id).name = "renamed"
        db.get(ModelProvider, failed.id).enabled = True
        db.get(ModelProvider, failed.id).position = -1

    def fail_first(endpoint, key, request):
        if endpoint.id == failed.id:
            raise model_router.EndpointError("http_503", 503)
        return _success(endpoint, key, request)

    monkeypatch.setitem(model_router.ADAPTERS, "openai_chat", fail_first)
    assert _complete().endpoint_id == own.id
    current = current.replace(day=5)
    assert _complete().endpoint_id == own.id

    params = {"since": "2026-01-03T13:00:00+01:00", "until": "2026-01-04T12:00:00Z"}
    response = client.get(URL, headers=headers, params=params)
    assert response.status_code == 200, response.text
    report = response.json()
    assert report["since"] == "2026-01-03T12:00:00Z"
    assert report["until"] == "2026-01-04T12:00:00Z"
    assert report["totals"] == {
        "requests": 3,
        "successes": 2,
        "failures": 1,
        "fallbacks": 1,
        "input_tokens": 200,
        "output_tokens": 100,
        "estimated_cost_usd": pytest.approx(0.0015),
    }
    providers = {provider["provider_id"]: provider for provider in report["providers"]}
    assert set(providers) == {own.id, failed.id}
    assert providers[own.id] == {
        "provider_id": own.id,
        "provider_name": "renamed",
        "provider_kind": "openai_chat",
        "zero_cost": False,
        "requests": 2,
        "successes": 2,
        "failures": 0,
        "fallbacks": 1,
        "input_tokens": 200,
        "output_tokens": 100,
        "estimated_cost_usd": pytest.approx(0.0015),
    }
    assert providers[failed.id]["failures"] == 1
    filtered = client.get(URL, headers=headers, params={**params, "provider_id": own.id})
    assert filtered.status_code == 200
    assert filtered.json()["providers"] == [providers[own.id]]
    foreign = client.get(URL, headers=headers, params={**params, "provider_id": other.id})
    unknown = client.get(URL, headers=headers, params={**params, "provider_id": "unknown"})
    assert foreign.status_code == unknown.status_code == 404
    assert foreign.json() == unknown.json()
    other_report = client.get(URL, headers={"X-Brain-Token": "other-token"}, params=params)
    assert other_report.status_code == 200
    assert [row["provider_id"] for row in other_report.json()["providers"]] == [other.id]


def test_usage_empty_validation_and_permissions(client, headers):
    assert client.get(URL).status_code == 401
    with SessionLocal.begin() as db:
        workspace = db.get(Workspace, DEFAULT_WORKSPACE)
        restricted, _ = create_api_credential(
            db, workspace, role="admin", scopes=["admin"], max_sensitivity="internal"
        )
    assert client.get(URL, headers={"X-Brain-Token": restricted}).status_code == 403
    assert client.get(URL, headers=headers, params={"since": "invalid"}).status_code == 422
    assert (
        client.get(
            URL, headers=headers, params={"since": "2026-01-02", "until": "2026-01-01"}
        ).status_code
        == 422
    )
    response = client.get(URL, headers=headers)
    assert response.status_code == 200
    assert response.json()["providers"] == []
    assert response.json()["totals"] == {
        "requests": 0,
        "successes": 0,
        "failures": 0,
        "fallbacks": 0,
        "input_tokens": 0,
        "output_tokens": 0,
        "estimated_cost_usd": 0.0,
    }


def test_metering_migration_creates_table_and_indexes_idempotently():
    ModelUsageEvent.__table__.drop(engine)
    assert not inspect(engine).has_table("model_usage_events")
    ensure_model_usage_events_table()
    ensure_model_usage_events_table()
    indexes = {
        tuple(index["column_names"]) for index in inspect(engine).get_indexes("model_usage_events")
    }
    assert {("workspace_id", "created_at"), ("created_at",), ("provider_id",)} <= indexes
