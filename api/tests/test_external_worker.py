from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from threading import Barrier

import pytest
from sqlalchemy import delete, func, select, text, update
from test_jobs import _create, _mint
from test_orchestrator import RUN_SCOPES, RUNS, _checkpoints, _expire_lease, _get, _started

from brain import migrate
from brain.database import SessionLocal, engine
from brain.external_worker_runner import ExternalWorkerClient, run_once
from brain.models import ApiCredential, ApiCredentialScope, JobArtifact, Knowledge, Proposal
from brain.orchestrator import execute_run, run_pending

WORKER_SCOPES = ["brain:read", "turns:execute", "memory:write"]


def _claim(client, headers, run_id=None, worker_id="worker-a", **overrides):
    return client.post(
        f"{RUNS}/claim",
        headers=headers,
        json={"run_id": run_id, "worker_id": worker_id, **overrides},
    )


def _lease(client, headers, run, **overrides):
    response = _claim(client, headers, run["id"], **overrides)
    assert response.status_code == 200, response.text
    (lease,) = response.json()
    assert lease["run_id"] == run["id"]
    return lease


def _heartbeat(client, headers, lease, **overrides):
    return client.post(
        f"{RUNS}/{lease['run_id']}/heartbeat",
        headers=headers,
        json={"worker_id": "worker-a", "fence_token": lease["fence_token"], **overrides},
    )


def _submit(client, headers, lease, **overrides):
    return client.post(
        f"{RUNS}/{lease['run_id']}/result",
        headers=headers,
        json={
            "worker_id": "worker-a",
            "fence_token": lease["fence_token"],
            "idempotency_key": "result-1",
            "status": "completed",
            "output": {"verdict": "unverified", "draft": "An unreviewed draft."},
            **overrides,
        },
    )


def _revoke(client, headers, key):
    response = client.delete(f"/api/v1/workspaces/default/tokens/{key['id']}", headers=headers)
    assert response.status_code == 204, response.text


def test_external_result_is_unreviewed_and_idempotent(client, headers):
    job, run = _started(client, headers)
    _, worker = _mint(client, headers, scopes=WORKER_SCOPES)
    lease = _lease(client, worker, run, lease_seconds=10)
    assert lease["job_id"] == job["id"]
    assert lease["question"] == run["question"]
    assert lease["agent_key"] == "orchestrator"
    assert lease["fence_token"] == 1
    assert lease["run"]["attempts"][0]["status"] == "running"
    heartbeat = _heartbeat(client, worker, lease, lease_seconds=60)
    assert heartbeat.status_code == 200, heartbeat.text
    assert heartbeat.json()["status"] == "running"
    assert heartbeat.json()["fence_token"] == lease["fence_token"]
    assert datetime.fromisoformat(heartbeat.json()["lease_expires_at"]) > datetime.fromisoformat(
        lease["lease_expires_at"]
    )

    steps = [{"tool_class": "job_draft", "detail": "Drafted"}]
    result = _submit(client, worker, lease, steps=steps, steps_used=1, spend_used=12)
    assert result.status_code == 200, result.text
    done = result.json()
    assert (done["status"], done["stop_reason"]) == ("completed", "done")
    assert [child["status"] for child in done["children"]] == ["skipped"] * 3
    subruns = done["children"][0]["children"]
    assert subruns and all(child["status"] == "skipped" for child in subruns)
    assert (done["steps_used"], done["spend_used"]) == (1, 12)
    (attempt,) = done["attempts"]
    assert attempt["status"] == "completed" and attempt["steps"] == steps
    assert _submit(client, worker, lease, output={"draft": "changed"}).json() == done
    assert _submit(client, worker, lease, idempotency_key="different").status_code == 409
    assert _heartbeat(client, worker, lease).status_code == 409

    job_detail = client.get(f"/api/v1/jobs/{job['id']}", headers=headers).json()
    assert job_detail["job"]["version"] == 2
    assert job_detail["latest_checkpoint"]["unreviewed_drafts"] == ["An unreviewed draft."]
    assert _checkpoints(job["id"]) == 1
    with SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(JobArtifact)) == 1
        assert db.scalar(select(func.count()).select_from(Knowledge)) == 0
        assert db.scalar(select(func.count()).select_from(Proposal)) == 0


def test_takeover_rejects_expired_and_stale_fences(client, headers):
    _, run = _started(client, headers)
    first = _lease(client, headers, run, lease_seconds=10)
    assert _claim(client, headers, worker_id="worker-b").json() == []
    _expire_lease(run["id"])
    assert _heartbeat(client, headers, first).status_code == 409
    assert _submit(client, headers, first).status_code == 409
    second = _lease(client, headers, run, worker_id="worker-b")
    assert (first["fence_token"], second["fence_token"]) == (1, 2)
    assert _heartbeat(client, headers, first, worker_id="worker-b").status_code == 409
    assert _submit(client, headers, first, worker_id="worker-b").status_code == 409
    assert _heartbeat(client, headers, second).status_code == 409
    response = _submit(client, headers, second, worker_id="worker-b")
    assert response.status_code == 200, response.text
    assert [attempt["status"] for attempt in response.json()["attempts"]] == [
        "abandoned",
        "completed",
    ]


def test_whole_run_claim_does_not_take_over_offered_child_work(client, headers):
    _, run = _started(client, headers, external_agents=["researcher"])
    assert _claim(client, headers, run["id"]).json() == []
    assert _claim(client, headers).json() == []
    with SessionLocal() as db:
        assert run_pending(db, "internal") == [(run["id"], "waiting")]
    queue = client.get("/api/v1/agent-work", headers=headers)
    assert queue.status_code == 200, queue.text
    assert queue.json()


def test_expired_external_lease_and_internal_worker_interoperate(client, headers):
    _, run = _started(client, headers)
    lease = _lease(client, headers, run)
    with SessionLocal() as db:
        assert execute_run(db, run["id"], "worker-a", lease["fence_token"]) == "lost"
        assert run_pending(db, "worker-a") == []
    _expire_lease(run["id"])
    with SessionLocal() as db:
        assert run_pending(db, "worker-a") == [(run["id"], "completed")]
    assert _submit(client, headers, lease).status_code == 409
    assert _get(client, headers, run["id"])["attempts"][0]["status"] == "abandoned"


def test_attempt_limit_and_failed_result(client, headers):
    _, run = _started(client, headers, max_attempts=1)
    lease = _lease(client, headers, run)
    _expire_lease(run["id"])
    assert _claim(client, headers, run["id"]).json() == []
    done = _get(client, headers, run["id"])
    assert (done["status"], done["stop_reason"]) == ("failed", "attempts_exhausted")
    assert _submit(client, headers, lease).status_code == 409

    _, run = _started(client, headers)
    lease = _lease(client, headers, run)
    response = _submit(client, headers, lease, status="failed", output={})
    assert response.status_code == 200, response.text
    assert response.json()["stop_reason"] == "worker_failed"
    assert response.json()["attempts"][0]["status"] == "failed"


@pytest.mark.parametrize("when", ["claim", "active_claim", "poll", "heartbeat", "result"])
def test_revoking_dispatcher_stops_run(client, headers, when):
    key, dispatcher = _mint(client, headers, scopes=RUN_SCOPES)
    job, run = _started(client, dispatcher)
    if when in ("active_claim", "heartbeat", "result"):
        lease = _lease(client, headers, run)
    _revoke(client, headers, key)
    if when in ("claim", "active_claim"):
        assert _claim(client, headers, run["id"]).status_code == 403
    elif when == "poll":
        _, next_run = _started(client, headers)
        response = _claim(client, headers)
        assert response.status_code == 200, response.text
        assert [lease["run_id"] for lease in response.json()] == [next_run["id"]]
    elif when == "heartbeat":
        assert _heartbeat(client, headers, lease).status_code == 403
    else:
        assert _submit(client, headers, lease).status_code == 403
    done = _get(client, headers, run["id"])
    assert (done["status"], done["stop_reason"]) == ("failed", "access_revoked")
    assert {child["status"] for child in done["children"]} == {"failed"}
    assert _checkpoints(job["id"]) == 0


def test_revoked_worker_and_other_principal_cannot_use_lease(client, headers):
    _, run = _started(client, headers)
    key, worker = _mint(client, headers, scopes=WORKER_SCOPES)
    lease = _lease(client, worker, run)
    assert _heartbeat(client, headers, lease).status_code == 409
    assert _submit(client, headers, lease).status_code == 409
    _revoke(client, headers, key)
    assert _claim(client, worker).status_code == 404
    assert _heartbeat(client, worker, lease).status_code == 404
    assert _submit(client, worker, lease).status_code == 404
    _expire_lease(run["id"])
    replacement = _lease(client, headers, run)
    assert replacement["fence_token"] > lease["fence_token"]


def test_delegated_ceiling_is_recomputed_on_claim_and_result(client, headers):
    key, dispatcher = _mint(client, headers, scopes=RUN_SCOPES)
    job = _create(client, headers, sensitivity="private")
    response = client.post(RUNS, headers=dispatcher, json={"job_id": job["id"]})
    assert response.status_code == 201, response.text
    run = response.json()

    def narrow_to(value):
        with SessionLocal() as db:
            db.execute(
                update(ApiCredential)
                .where(ApiCredential.id == key["id"])
                .values(max_sensitivity=value)
            )
            db.commit()

    narrow_to("internal")
    lease = _lease(client, headers, run)
    assert lease["effective_max_sensitivity"] == "internal"
    assert set(lease["allowed_tool_classes"]) == {
        "knowledge_read",
        "job_draft",
        "staged_external_write",
    }
    assert set(lease["forbidden_tool_classes"]) == {"approval", "canonical_write", "external_write"}
    response = _submit(client, headers, lease)
    assert response.status_code == 403 and response.json()["detail"] == (
        "Delegated scope cannot publish to this job"
    )
    assert _get(client, headers, run["id"])["status"] == "running"
    narrow_to("public")
    assert _submit(client, headers, lease).status_code == 403
    assert _get(client, headers, run["id"])["stop_reason"] == "access_revoked"
    assert _checkpoints(job["id"]) == 0


@pytest.mark.parametrize("tool_class", ["approval", "canonical_write", "external_write"])
def test_forbidden_classes_are_rejected_without_changing_lease(client, headers, tool_class):
    _, run = _started(client, headers)
    assert _claim(client, headers, run["id"], tool_classes=[tool_class]).status_code == 422
    lease = _lease(client, headers, run)
    assert _submit(client, headers, lease, steps=[{"tool_class": tool_class}]).status_code == 422
    assert _heartbeat(client, headers, lease).status_code == 200


def test_external_output_cannot_self_verify_for_delivery(client, headers):
    job, run = _started(client, headers)
    lease = _lease(client, headers, run)
    invalid = _submit(client, headers, lease, output={"verified_draft": []})
    assert invalid.status_code == 422, invalid.text
    result = _submit(client, headers, lease, output={"verdict": "pass", "verified_draft": "Draft."})
    assert result.status_code == 200, result.text
    checkpoint = client.get(f"/api/v1/jobs/{job['id']}", headers=headers).json()[
        "latest_checkpoint"
    ]
    assert checkpoint["metadata"]["verdict"] == "unverified"
    delivery = client.post(
        f"{RUNS}/{run['id']}/deliveries", headers=headers, json={"tool_name": "a-tool"}
    )
    assert delivery.status_code == 409, delivery.text


def test_external_routes_hide_inaccessible_runs_and_require_execute_scope(client, headers):
    _, run = _started(client, headers)
    lease = _lease(client, headers, run)
    response = client.post(
        "/api/v1/workspaces", headers=headers, json={"name": "Other", "slug": "other"}
    )
    assert response.status_code == 201, response.text
    other = {**headers, "X-Brain-Workspace": "other"}
    home = {**headers, "X-Brain-Workspace": "default"}
    _, limited = _mint(client, home, scopes=WORKER_SCOPES, max_sensitivity="public")
    _, read_only = _mint(client, home, scopes=["turns:read"])
    for actor, status in ((other, 404), (limited, 404), (read_only, 403)):
        assert _claim(client, actor, run["id"]).status_code == status
        assert _heartbeat(client, actor, lease).status_code == status
        assert _submit(client, actor, lease).status_code == status
    assert _claim(client, other).json() == []


@pytest.mark.parametrize("removed", ["brain:read", "turns:execute", "memory:write"])
def test_worker_operations_are_rechecked_without_widening(client, headers, removed):
    job, run = _started(client, headers)
    key, worker = _mint(client, headers, scopes=WORKER_SCOPES)
    lease = _lease(client, worker, run)
    with SessionLocal() as db:
        db.execute(
            delete(ApiCredentialScope).where(
                ApiCredentialScope.credential_id == key["id"],
                ApiCredentialScope.scope == removed,
            )
        )
        db.commit()

    heartbeat = _heartbeat(client, worker, lease)
    if removed == "memory:write":
        assert heartbeat.status_code == 200, heartbeat.text
    else:
        assert heartbeat.status_code == 403 and removed in heartbeat.json()["detail"]
    result = _submit(client, worker, lease)
    assert result.status_code == 403 and removed in result.json()["detail"]
    _expire_lease(run["id"])
    claim = _claim(client, worker, run["id"])
    assert claim.status_code == (200 if removed == "memory:write" else 403), claim.text
    assert _checkpoints(job["id"]) == 0


@pytest.mark.parametrize("missing", ["brain:read", "memory:write"])
def test_delegated_operations_are_not_widened_by_workers(client, headers, missing):
    _, dispatcher = _mint(client, headers, scopes=[name for name in RUN_SCOPES if name != missing])
    job = _create(client, headers)
    dispatched = client.post(RUNS, headers=dispatcher, json={"job_id": job["id"]})
    assert dispatched.status_code == 201, dispatched.text
    run = dispatched.json()
    if missing == "brain:read":
        assert _claim(client, headers, run["id"]).status_code == 403
        assert _get(client, headers, run["id"])["stop_reason"] == "access_revoked"
    else:
        lease = _lease(client, headers, run)
        response = _submit(client, headers, lease)
        assert response.status_code == 403 and missing in response.json()["detail"]
        _expire_lease(run["id"])
        with SessionLocal() as db:
            assert run_pending(db, "internal") == [(run["id"], "completed")]
    assert _checkpoints(job["id"]) == 0


def test_reference_worker_runs_once_and_handles_empty_queue(client, headers):
    _, run = _started(client, headers)
    _, worker_headers = _mint(client, headers, scopes=WORKER_SCOPES)
    client.headers.update(worker_headers)
    worker = ExternalWorkerClient(client, "reference")
    result = run_once(worker, run["id"])
    assert result["id"] == run["id"] and result["status"] == "completed"
    assert run_once(worker) is None


def test_concurrent_claim_and_duplicate_result_are_atomic(client, headers):
    job, run = _started(client, headers)
    barrier = Barrier(2)

    def competing_claim(_):
        barrier.wait(timeout=10)
        response = _claim(client, headers, run["id"])
        assert response.status_code == 200, response.text
        return response.json()

    with ThreadPoolExecutor(max_workers=2) as pool:
        (lease,) = [lease for batch in pool.map(competing_claim, range(2)) for lease in batch]

    def competing_result(_):
        barrier.wait(timeout=10)
        return _submit(client, headers, lease)

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.map(competing_result, range(2))
    assert first.status_code == second.status_code == 200, (first.text, second.text)
    assert first.json() == second.json()
    assert _checkpoints(job["id"]) == 1


def test_agent_run_migration_is_additive_and_idempotent(client, headers):
    _, run = _started(client, headers)
    with engine.begin() as connection:
        for column in (
            "lease_fence_token",
            "lease_principal",
            "lease_max_sensitivity",
            "result_idempotency_key",
            "dispatch_grant_id",
        ):
            connection.execute(text(f"ALTER TABLE agent_runs DROP COLUMN {column}"))

    assert sorted(migrate.add_agent_run_fence_columns()) == [
        "agent_runs.dispatch_grant_id",
        "agent_runs.lease_fence_token",
        "agent_runs.lease_max_sensitivity",
        "agent_runs.lease_principal",
        "agent_runs.result_idempotency_key",
    ]
    assert migrate.add_agent_run_fence_columns() == []
    with engine.connect() as connection:
        assert connection.execute(
            text(
                "SELECT question, lease_fence_token, result_idempotency_key"
                " FROM agent_runs WHERE id = :id"
            ),
            {"id": run["id"]},
        ).one() == (run["question"], 0, None)
    assert _lease(client, headers, run)["fence_token"] == 1
