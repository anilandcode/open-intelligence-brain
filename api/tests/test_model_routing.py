import json

import pytest
from sqlalchemy import select

from brain import model_router
from brain.access import grant_workspace
from brain.config import get_settings
from brain.credentials import create_api_credential
from brain.database import SessionLocal
from brain.model_router import ChatRequest, Completion, Endpoint, EndpointError
from brain.model_routing import (
    get_routing_policy,
    get_workspace_mode,
    route_completion,
    route_endpoints,
)
from brain.models import DEFAULT_WORKSPACE_ID, AuditEvent, Workspace
from brain.plugins.models import ModelProvider

URL = "/api/v1/model-routing"
REQUEST = ChatRequest("Respect the requested format.", "Write a summary.", 0.4, True)
PAYLOAD = {"system": REQUEST.system, "user": REQUEST.user}


def endpoint(name, *, free=False):
    return Endpoint(
        id=name,
        name=name,
        base_url="http://127.0.0.1/v1",
        model=f"{name}-model",
        timeout=1,
        kind="codex_cli" if free else "openai_chat",
    )


@pytest.fixture
def stub(monkeypatch):
    calls = []
    failures = {}

    def complete(link, _key, request):
        label = request.system.rsplit("\n\n", 1)[-1]
        role = next(
            (
                role
                for prefix, role in (
                    ("Planning", "plan"),
                    ("Drafting", "work"),
                    ("Review", "review"),
                )
                if label.startswith(f"{prefix} stage:")
            ),
            "direct",
        )
        calls.append((role, link.id, request))
        failure = failures.get((role, link.id))
        if failure is not None:
            raise failure
        return Completion(f"{role} from {link.name}", link.id, link.name, link.model)

    monkeypatch.setattr(model_router, "_resting", {})
    monkeypatch.setattr(model_router, "ADAPTERS", {})
    monkeypatch.setitem(model_router.ADAPTERS, "openai_chat", complete)
    monkeypatch.setitem(model_router.ADAPTERS, "codex_cli", complete)
    monkeypatch.setattr(model_router, "hosted", lambda: False)
    monkeypatch.setattr(get_settings(), "strict_local", False)
    return calls, failures


def trace(calls):
    return [(role, link_id) for role, link_id, _ in calls]


def seed_provider(db, link, *, workspace=DEFAULT_WORKSPACE_ID, position=0, base_url=None):
    db.add(
        ModelProvider(
            id=link.id,
            workspace_id=workspace,
            name=link.name,
            kind=link.kind,
            model=link.model,
            base_url=base_url or link.base_url,
            position=position,
        )
    )


def test_best_available_uses_chain_order(stub):
    calls, _ = stub
    result = route_endpoints([endpoint("first"), endpoint("free", free=True)], REQUEST)
    assert trace(calls) == [("direct", "first")]
    assert calls[0][2] is REQUEST
    assert result.mode == "best_available"
    assert result.completion.endpoint_id == "first"
    assert [(step.role, step.completion) for step in result.steps] == [
        ("direct", result.completion)
    ]


@pytest.mark.parametrize("status", [500, 429, None])
def test_best_available_falls_back_on_endpoint_error(stub, status):
    calls, failures = stub
    failures["direct", "first"] = EndpointError("failed", status)
    result = route_endpoints([endpoint("first"), endpoint("second")], REQUEST)
    assert result.completion.endpoint_id == "second"
    assert trace(calls) == [("direct", "first"), ("direct", "second")]


@pytest.mark.parametrize("mode", ["best_available", "lead_plus_worker"])
def test_empty_or_exhausted_chain_returns_none(stub, mode):
    calls, failures = stub
    assert route_endpoints([], REQUEST, mode=mode) is None
    assert calls == []

    role = "direct" if mode == "best_available" else "plan"
    for name in ("first", "second"):
        failures[role, name] = EndpointError("unavailable", 500)
    assert route_endpoints([endpoint("first"), endpoint("second")], REQUEST, mode=mode) is None
    assert trace(calls) == [(role, "first"), (role, "second")]


def test_invalid_routing_mode_is_rejected_before_calls(stub):
    calls, _ = stub
    with pytest.raises(ValueError, match="^invalid_routing_mode$"):
        route_endpoints([endpoint("one")], REQUEST, mode="unsupported")
    assert calls == []


def test_lead_plans_and_reviews_while_zero_cost_worker_drafts(stub):
    calls, _ = stub
    result = route_endpoints(
        [endpoint("free", free=True), endpoint("lead"), endpoint("other")],
        REQUEST,
        mode="lead_plus_worker",
    )
    assert result.mode == "lead_plus_worker"
    expected = [("plan", "lead"), ("work", "free"), ("review", "lead")]
    assert trace(calls) == expected
    assert [(step.role, step.completion.endpoint_id) for step in result.steps] == expected
    assert result.reviewed and result.completion == result.steps[-1].completion
    plan_request, work_request, review_request = [req for _, _, req in calls]
    assert plan_request.user == REQUEST.user and not plan_request.json_mode
    assert json.loads(work_request.user) == {
        "original_request": REQUEST.user,
        "plan": "plan from lead",
    }
    assert json.loads(review_request.user) == {
        "original_request": REQUEST.user,
        "draft": "work from free",
    }
    assert all(req.system.startswith(REQUEST.system) for _, _, req in calls)
    assert all(
        req.json_mode and req.temperature == REQUEST.temperature
        for req in (work_request, review_request)
    )


def test_lead_and_worker_fall_back_in_their_respective_orders(stub):
    calls, failures = stub
    failures["plan", "strongest"] = EndpointError("timeout")
    failures["work", "free"] = EndpointError("too_many_requests", 429)
    failures["review", "backup"] = EndpointError("timeout")
    result = route_endpoints(
        [
            endpoint("strongest"),
            endpoint("free", free=True),
            endpoint("backup"),
            endpoint("cheapest"),
        ],
        REQUEST,
        mode="lead_plus_worker",
    )
    assert trace(calls) == [
        ("plan", "strongest"),
        ("plan", "backup"),
        ("work", "free"),
        ("work", "cheapest"),
        ("review", "backup"),
        ("review", "cheapest"),
    ]
    assert result.reviewed and result.completion.endpoint_id == "cheapest"


@pytest.mark.parametrize("failing_role", [None, "work", "review"])
def test_lead_plus_worker_handles_one_usable_provider(stub, failing_role):
    calls, failures = stub
    if failing_role is not None:
        failures[failing_role, "only"] = EndpointError("failed", 500)
    result = route_endpoints([endpoint("only", free=True)], REQUEST, mode="lead_plus_worker")
    if failing_role == "work":
        assert result is None
        assert trace(calls) == [("plan", "only"), ("work", "only")]
    else:
        assert trace(calls) == [("plan", "only"), ("work", "only"), ("review", "only")]
        assert result.reviewed is (failing_role is None)
        assert result.completion.text == (
            "review from only" if result.reviewed else "work from only"
        )
        assert [step.role for step in result.steps] == (
            ["plan", "work", "review"] if result.reviewed else ["plan", "work"]
        )


def test_policy_defaults_persists_and_audits(client, headers, stub):
    with SessionLocal() as db:
        seed_provider(db, endpoint("lead"))
        db.commit()
        assert get_workspace_mode(db, DEFAULT_WORKSPACE_ID) == "best_available"
    response = client.get(URL, headers=headers)
    assert response.status_code == 200
    assert response.json() == {
        "mode": "best_available",
        "lead_provider_id": None,
        "worker_provider_id": None,
        "updated_at": None,
    }
    response = client.put(
        URL, headers=headers, json={"mode": "lead_plus_worker", "lead_provider_id": "lead"}
    )
    assert response.status_code == 200
    assert response.json()["updated_at"] is not None
    assert client.get(URL, headers=headers).json() == response.json()
    with SessionLocal() as db:
        assert get_workspace_mode(db, DEFAULT_WORKSPACE_ID) == "lead_plus_worker"
        assert get_routing_policy(db, DEFAULT_WORKSPACE_ID).lead_provider_id == "lead"
        event = db.scalar(select(AuditEvent).where(AuditEvent.action == "model_routing.updated"))
        assert event.workspace_id == DEFAULT_WORKSPACE_ID and event.detail == "lead_plus_worker"


def test_workspace_policy_and_provider_ids_are_isolated(client, headers, stub):
    calls, _ = stub
    with SessionLocal() as db:
        other = Workspace(id="ws_other", slug="other", name="Other")
        db.add(other)
        db.flush()
        grant_workspace(db, other, "other-test-token", role="owner")
        seed_provider(db, endpoint("other-lead"), workspace=other.id)
        db.commit()
    other_headers = {"X-Brain-Token": "other-test-token", "X-Brain-Workspace": "other"}
    policy = {"mode": "lead_plus_worker", "lead_provider_id": "other-lead"}
    assert client.put(URL, headers=other_headers, json=policy).status_code == 200
    assert client.get(URL, headers=headers).json()["mode"] == "best_available"
    denied = client.put(URL, headers=headers, json=policy)
    assert denied.status_code == 404 and denied.json()["detail"] == "model_provider_not_found"
    denied = client.post(
        f"{URL}/complete", headers=headers, json={**PAYLOAD, "worker_provider_id": "other-lead"}
    )
    assert denied.status_code == 404 and denied.json()["detail"] == "model_provider_not_found"
    assert client.post(f"{URL}/complete", headers=headers, json=PAYLOAD).status_code == 503
    assert calls == []


def test_saved_and_per_request_mode_and_provider_overrides(client, headers, stub):
    calls, _ = stub
    with SessionLocal() as db:
        seed_provider(db, endpoint("paid"))
        seed_provider(db, endpoint("free", free=True), position=1)
        db.commit()
    policy = {"mode": "lead_plus_worker", "lead_provider_id": "free", "worker_provider_id": "paid"}
    saved = client.put(URL, headers=headers, json=policy)
    assert saved.status_code == 200
    with SessionLocal() as db:
        routed = route_completion(db, DEFAULT_WORKSPACE_ID, REQUEST, mode="best_available")
    assert routed.mode == "best_available" and trace(calls) == [("direct", "paid")]

    implicit = client.post(f"{URL}/complete", headers=headers, json=PAYLOAD)
    assert implicit.status_code == 200
    assert implicit.json() == {
        "mode": "lead_plus_worker",
        "endpoint_id": "free",
        "endpoint_name": "free",
        "model": "free-model",
        "text": "review from free",
        "reviewed": True,
        "steps": [
            {"role": role, "endpoint_id": name, "endpoint_name": name, "model": f"{name}-model"}
            for role, name in [("plan", "free"), ("work", "paid"), ("review", "free")]
        ],
    }

    explicit = client.post(
        f"{URL}/complete", headers=headers, json={**PAYLOAD, "mode": "best_available"}
    )
    assert explicit.status_code == 200 and explicit.json()["mode"] == "best_available"
    assert explicit.json()["endpoint_id"] == "paid"
    swapped = client.post(
        f"{URL}/complete",
        headers=headers,
        json={**PAYLOAD, "lead_provider_id": "paid", "worker_provider_id": "free"},
    )
    assert swapped.status_code == 200
    assert [step["endpoint_id"] for step in swapped.json()["steps"]] == ["paid", "free", "paid"]
    assert client.get(URL, headers=headers).json() == saved.json()


def test_completion_refuses_unusable_registry_and_strict_local(client, headers, stub, monkeypatch):
    calls, _ = stub
    with SessionLocal() as db:
        seed_provider(db, endpoint("no-keys"), base_url="https://example.invalid/v1")
        db.commit()
    response = client.post(f"{URL}/complete", headers=headers, json=PAYLOAD)
    assert response.status_code == 503 and response.json()["detail"] == "no_usable_model_provider"
    monkeypatch.setattr(get_settings(), "strict_local", True)
    response = client.post(f"{URL}/complete", headers=headers, json=PAYLOAD)
    assert response.status_code == 409 and response.json()["detail"] == "strict_local"
    assert calls == []


def test_routes_require_admin_role_and_scope(client, stub):
    calls, _ = stub
    with SessionLocal() as db:
        workspace = db.get(Workspace, DEFAULT_WORKSPACE_ID)
        member, _ = create_api_credential(db, workspace, role="member")
        scoped_admin, _ = create_api_credential(db, workspace, role="admin", scopes=["brain:read"])
        db.commit()
    for token in (member, scoped_admin):
        headers = {"X-Brain-Token": token}
        assert client.get(URL, headers=headers).status_code == 403
        assert client.put(URL, headers=headers, json={"mode": "best_available"}).status_code == 403
        assert client.post(f"{URL}/complete", headers=headers, json=PAYLOAD).status_code == 403
    assert calls == []
