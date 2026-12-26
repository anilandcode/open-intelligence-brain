"""Phase 3 exit gate: a Researcher -> Summarizer -> Verifier job that survives a
worker restart, duplicate delivery and cancellation, inside the caller's scope."""

import dataclasses
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

import pytest
from sqlalchemy import func, select, update
from test_connections import FakeBridge, _enable_posting
from test_jobs import _approved, _create, _mcp_result, _mint, _rpc

from brain import connections_api
from brain.agents_registry import (
    BUILTIN_AGENTS,
    RouteRefused,
    decompose,
    route,
    validate_tool_classes,
)
from brain.connections import StagedAction
from brain.database import SessionLocal
from brain.models import (
    AgentRun,
    JobCheckpoint,
    Knowledge,
    Proposal,
    RunAttempt,
    now_utc,
)
from brain.orchestrator import claim_runs, execute_run, run_pending

RUNS = "/api/v1/agent-runs"
DEPLOY = "The Quartz rollout uses a staged deployment across three regions."
SIGNOFF = "Priya Raman signs off the Quartz rollout before launch."
QUESTION = "How is the Quartz rollout deployed and who signs off the Quartz rollout?"
RUN_SCOPES = ["brain:read", "memory:read", "memory:write", "turns:read", "turns:execute"]


class Crash(BaseException):
    """A worker dying mid-run: nothing in the executor may catch it."""


def _seed(client, headers):
    return [
        _approved(client, headers, "internal", DEPLOY),
        _approved(client, headers, "internal", SIGNOFF),
    ]


def _dispatch(http, headers, job_id, **overrides):
    return http.post(RUNS, headers=headers, json={"job_id": job_id, **overrides})


def _started(http, headers, **overrides):
    job = _create(http, headers)
    response = _dispatch(http, headers, job["id"], question=QUESTION, **overrides)
    assert response.status_code == 201, response.text
    return job, response.json()


def _sweep(worker="worker-a"):
    with SessionLocal() as db:
        return run_pending(db, worker)


def _get(client, headers, run_id):
    response = client.get(f"{RUNS}/{run_id}", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def _child(run, key):
    return next(child for child in run["children"] if child["agent_key"] == key)


def _swap(monkeypatch, key, fn):
    original = BUILTIN_AGENTS[key]
    monkeypatch.setitem(BUILTIN_AGENTS, key, dataclasses.replace(original, run=fn))
    return original.run


def _expire_lease(run_id):
    with SessionLocal() as db:
        db.execute(
            update(AgentRun)
            .where(AgentRun.id == run_id)
            .values(lease_expires_at=now_utc() - timedelta(seconds=1))
        )
        db.commit()


def _checkpoints(job_id):
    with SessionLocal() as db:
        return db.scalar(
            select(func.count()).select_from(JobCheckpoint).where(JobCheckpoint.job_id == job_id)
        )


def test_pipeline_produces_a_cited_verified_draft_and_no_knowledge(client, headers):
    knowledge_ids = _seed(client, headers)
    with SessionLocal() as db:
        before = (
            db.scalar(select(func.count()).select_from(Knowledge)),
            db.scalar(select(func.count()).select_from(Proposal)),
        )
    job, run = _started(client, headers, client="claude-code")
    assert run["status"] == "pending"
    assert run["agent_key"] == "orchestrator"
    assert [child["agent_key"] for child in run["children"]] == [
        "researcher",
        "summarizer",
        "verifier",
    ]
    assert run["routing"]["rule"] == "default_pipeline"
    assert run["routing"]["fallbacks"] == []
    assert _sweep() == [(run["id"], "completed")]

    done = _get(client, headers, run["id"])
    assert done["status"] == "completed"
    assert [child["status"] for child in done["children"]] == ["completed"] * 3
    research = _child(done, "researcher")["output"]
    assert [part["abstained"] for part in research["sub_questions"]] == [False, False]
    for row in research["evidence"]:
        assert row["knowledge_id"] in knowledge_ids
        assert row["excerpt"] and row["source_version_id"].startswith("srcv_")
    output = done["output"]
    assert output["verdict"] == "pass"
    assert {i for claim in output["claims"] for i in claim["knowledge_ids"]} == set(knowledge_ids)
    assert all(claim["status"] == "verified" for claim in output["claims"])
    assert DEPLOY in output["verified_draft"] and SIGNOFF in output["verified_draft"]
    # Every agent's steps are on its attempt, and the totals roll up to the root.
    assert all(child["attempts"][0]["steps"] for child in done["children"])
    assert done["steps_used"] == sum(child["steps_used"] for child in done["children"])
    assert 0 < done["spend_used"] <= done["spend_budget"]

    # The result is unreviewed working state on the job, never knowledge.
    detail = client.get(f"/api/v1/jobs/{job['id']}", headers=headers).json()
    assert detail["job"]["version"] == 2
    assert detail["job"]["last_client"] == "orchestrator"
    assert detail["latest_checkpoint"]["metadata"] == {
        "agent_run_id": run["id"],
        "verdict": "pass",
    }
    assert len(detail["latest_checkpoint"]["unreviewed_drafts"]) == 2
    assert detail["artifacts"][0]["kind"] == "agent_draft"
    with SessionLocal() as db:
        after = (
            db.scalar(select(func.count()).select_from(Knowledge)),
            db.scalar(select(func.count()).select_from(Proposal)),
        )
    assert after == before


def test_researcher_abstains_without_evidence(client, headers):
    _approved(client, headers, "internal", "The office coffee machine is cleaned on Fridays.")
    job, run = _started(client, headers)
    _sweep()
    done = _get(client, headers, run["id"])
    assert done["status"] == "completed"
    assert done["output"]["abstained"] is True
    assert done["output"]["verdict"] == "abstained"
    assert done["output"]["claims"] == []
    assert done["output"]["verified_draft"] == ""
    assert len(done["output"]["open_questions"]) == 2
    detail = client.get(f"/api/v1/jobs/{job['id']}", headers=headers).json()
    assert detail["artifacts"] == []
    assert detail["latest_checkpoint"]["unreviewed_drafts"] == []
    assert len(detail["latest_checkpoint"]["open_questions"]) == 2


def test_run_survives_a_worker_restart_without_redoing_finished_agents(
    client, headers, monkeypatch
):
    _seed(client, headers)
    job, run = _started(client, headers)
    research_calls = []
    research = BUILTIN_AGENTS["researcher"].run

    def counted(*args):
        research_calls.append(1)
        return research(*args)

    def crash(*args):
        raise Crash()

    _swap(monkeypatch, "researcher", counted)
    summarize = _swap(monkeypatch, "summarizer", crash)
    with SessionLocal() as db:
        assert claim_runs(db, "worker-a") == [run["id"]]
        with pytest.raises(Crash):
            execute_run(db, run["id"], "worker-a")
        db.rollback()

    # The dead worker still holds the lease, so nobody else may start yet.
    assert _sweep("worker-b") == []
    stuck = _get(client, headers, run["id"])
    assert stuck["status"] == "running"
    assert _child(stuck, "researcher")["status"] == "completed"
    assert _child(stuck, "summarizer")["status"] == "running"

    _swap(monkeypatch, "summarizer", summarize)
    _expire_lease(run["id"])
    assert _sweep("worker-b") == [(run["id"], "completed")]
    done = _get(client, headers, run["id"])
    assert done["status"] == "completed" and done["output"]["verdict"] == "pass"
    # One call per sub-question, made once: the restart redid none of them.
    assert len(research_calls) == 2
    assert len(_child(done, "researcher")["attempts"]) == 1
    attempts = _child(done, "summarizer")["attempts"]
    assert [(a["worker_id"], a["status"]) for a in attempts] == [
        ("worker-a", "abandoned"),
        ("worker-b", "completed"),
    ]
    assert _checkpoints(job["id"]) == 1


def test_duplicate_dispatch_returns_the_same_run(client, headers):
    _seed(client, headers)
    job = _create(client, headers)
    body = {"question": QUESTION, "idempotency_key": "handoff-42"}
    barrier = Barrier(2)

    def send():
        barrier.wait()
        return _dispatch(client, headers, job["id"], **body)

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = (future.result() for future in [pool.submit(send), pool.submit(send)])
    assert first.status_code == second.status_code == 201, (first.text, second.text)
    assert first.json()["id"] == second.json()["id"]
    _sweep()
    again = _dispatch(client, headers, job["id"], **body)
    assert again.json()["id"] == first.json()["id"]
    assert again.json()["status"] == "completed"
    with SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(AgentRun)) == 6
    assert _checkpoints(job["id"]) == 1
    changed = _dispatch(
        client, headers, job["id"], question="Something else?", idempotency_key="handoff-42"
    )
    assert changed.status_code == 409


def test_duplicate_delivery_to_two_workers_lands_one_result(client, headers, monkeypatch):
    _seed(client, headers)
    job, run = _started(client, headers)
    verify = BUILTIN_AGENTS["verifier"].run
    taken_over = []

    def slow_verifier(db, scope, question, payload, ctx):
        # While worker A is still verifying, its lease lapses and B takes the run.
        output = verify(db, scope, question, payload, ctx)
        if not taken_over:
            taken_over.append(1)
            _expire_lease(run["id"])
            assert _sweep("worker-b") == [(run["id"], "completed")]
        return output

    _swap(monkeypatch, "verifier", slow_verifier)
    with SessionLocal() as db:
        assert claim_runs(db, "worker-a") == [run["id"]]
        assert execute_run(db, run["id"], "worker-a") == "lost"
    done = _get(client, headers, run["id"])
    assert done["status"] == "completed"
    assert _checkpoints(job["id"]) == 1
    assert client.get(f"/api/v1/jobs/{job['id']}", headers=headers).json()["job"]["version"] == 2
    verifier = _child(done, "verifier")
    assert verifier["status"] == "completed"
    assert [(a["worker_id"], a["status"]) for a in verifier["attempts"]] == [
        ("worker-a", "abandoned"),
        ("worker-b", "completed"),
    ]
    assert done["steps_used"] == sum(child["steps_used"] for child in done["children"])
    # A finished run is never delivered again.
    assert _sweep("worker-c") == []
    with SessionLocal() as db:
        assert execute_run(db, run["id"], "worker-a") == "lost"


def test_cancel_before_start_and_repeat(client, headers):
    _seed(client, headers)
    job, run = _started(client, headers)
    cancelled = client.post(f"{RUNS}/{run['id']}/cancel", headers=headers)
    assert cancelled.status_code == 200, cancelled.text
    body = cancelled.json()
    assert body["status"] == "cancelled" and body["stop_reason"] == "cancelled_by_user"
    assert [child["status"] for child in body["children"]] == ["cancelled"] * 3
    assert client.post(f"{RUNS}/{run['id']}/cancel", headers=headers).json() == body
    assert _sweep() == []
    assert _checkpoints(job["id"]) == 0


def test_cancel_mid_run_discards_the_in_flight_result(client, headers, monkeypatch):
    _seed(client, headers)
    job, run = _started(client, headers)
    summarize = BUILTIN_AGENTS["summarizer"].run

    def cancelled_while_drafting(*args):
        output = summarize(*args)
        assert client.post(f"{RUNS}/{run['id']}/cancel", headers=headers).status_code == 200
        return output

    _swap(monkeypatch, "summarizer", cancelled_while_drafting)
    assert _sweep() == [(run["id"], "lost")]
    done = _get(client, headers, run["id"])
    assert done["status"] == "cancelled"
    assert [child["status"] for child in done["children"]] == [
        "completed",
        "cancelled",
        "cancelled",
    ]
    assert _child(done, "summarizer")["output"] == {}
    assert _child(done, "summarizer")["attempts"][0]["status"] == "cancelled"
    assert done["output"] == {}
    assert _checkpoints(job["id"]) == 0
    _expire_lease(run["id"])
    assert _sweep("worker-b") == []


def test_cancel_after_completion_changes_nothing(client, headers):
    _seed(client, headers)
    _, run = _started(client, headers)
    _sweep()
    done = _get(client, headers, run["id"])
    assert client.post(f"{RUNS}/{run['id']}/cancel", headers=headers).json() == done


def test_run_reads_only_what_caller_job_and_agent_all_allow(client, headers):
    internal = _approved(client, headers, "internal", DEPLOY)
    private = _approved(
        client, headers, "private", "Priya Raman signs off the Quartz rollout budget privately."
    )
    _, limited = _mint(client, headers, scopes=RUN_SCOPES, max_sensitivity="internal")

    def evidence(caller, **job_fields):
        job = _create(client, headers, **job_fields)
        response = _dispatch(client, caller, job["id"], question=QUESTION)
        assert response.status_code == 201, response.text
        _sweep()
        run = _get(client, headers, response.json()["id"])
        ids = {row["knowledge_id"] for row in _child(run, "researcher")["output"]["evidence"]}
        return run, ids

    # An admin on a private job reads both.
    run, ids = evidence(headers, sensitivity="private")
    assert run["max_sensitivity"] == "private" and ids == {internal, private}
    # The job's own sensitivity caps an admin: private evidence must not leak into it.
    run, ids = evidence(headers)
    assert run["max_sensitivity"] == "internal" and ids == {internal}
    assert "privately" not in str(run["output"])
    # A credential capped at internal never reads private, and cannot see private runs.
    run, ids = evidence(limited)
    assert ids == {internal}
    private_job = _create(client, headers, sensitivity="private")
    assert _dispatch(client, limited, private_job["id"]).status_code == 404
    private_run = _dispatch(client, headers, private_job["id"], question=QUESTION).json()
    assert client.get(f"{RUNS}/{private_run['id']}", headers=limited).status_code == 404
    assert client.post(f"{RUNS}/{private_run['id']}/cancel", headers=limited).status_code == 404
    assert private_run["id"] not in {r["id"] for r in client.get(RUNS, headers=limited).json()}
    # Narrowing the agent narrows every later run of it, whoever asks.
    changed = client.patch(
        "/api/v1/agents/researcher", headers=headers, json={"max_sensitivity": "public"}
    )
    assert changed.status_code == 200, changed.text
    run, ids = evidence(headers, sensitivity="private")
    assert ids == set() and run["output"]["abstained"] is True
    assert _child(run, "researcher")["max_sensitivity"] == "public"


def test_agent_ceiling_lowered_after_dispatch_applies_at_execution(client, headers):
    _seed(client, headers)
    _, run = _started(client, headers)
    client.patch("/api/v1/agents/researcher", headers=headers, json={"max_sensitivity": "public"})
    _sweep()
    assert _get(client, headers, run["id"])["output"]["abstained"] is True


def test_revoked_credential_stops_its_queued_run(client, headers):
    _seed(client, headers)
    key, caller = _mint(client, headers, scopes=RUN_SCOPES)
    job = _create(client, headers)
    run = _dispatch(client, caller, job["id"], question=QUESTION).json()
    revoked = client.delete(f"/api/v1/workspaces/default/tokens/{key['id']}", headers=headers)
    assert revoked.status_code in (200, 204), revoked.text
    assert _sweep() == [(run["id"], "failed")]
    done = _get(client, headers, run["id"])
    assert done["stop_reason"] == "access_revoked"
    assert _child(done, "researcher")["output"] == {}
    assert done["output"]["evidence"] == []


def test_other_workspace_cannot_see_or_dispatch(client, headers):
    _seed(client, headers)
    job, run = _started(client, headers)
    created = client.post(
        "/api/v1/workspaces", headers=headers, json={"name": "Other", "slug": "other"}
    )
    assert created.status_code == 201, created.text
    other = {**headers, "X-Brain-Workspace": "other"}
    assert client.get(RUNS, headers=other).json() == []
    assert client.get(f"{RUNS}/{run['id']}", headers=other).status_code == 404
    assert client.post(f"{RUNS}/{run['id']}/cancel", headers=other).status_code == 404
    assert _dispatch(client, other, job["id"]).status_code == 404
    assert client.get(RUNS, headers={"X-Brain-Token": "wrong"}).status_code == 404


def test_scoped_keys_need_execute_to_dispatch_and_read_to_inspect(client, headers):
    _seed(client, headers)
    job, run = _started(client, headers)
    _, reader = _mint(client, headers, scopes=["memory:read", "turns:read"])
    _, writer = _mint(client, headers, scopes=["memory:read", "memory:write"])
    assert _dispatch(client, reader, job["id"]).status_code == 403
    assert client.post(f"{RUNS}/{run['id']}/cancel", headers=reader).status_code == 403
    assert client.get(f"{RUNS}/{run['id']}", headers=reader).status_code == 200
    assert client.get(f"{RUNS}/{run['id']}", headers=writer).status_code == 403
    assert client.get("/api/v1/agents", headers=writer).status_code == 403
    _, member = _mint(client, headers, role="member", scopes=None)
    refused = client.patch("/api/v1/agents/verifier", headers=member, json={"enabled": False})
    assert refused.status_code == 403


def test_routing_is_deterministic_and_records_fallbacks():
    enabled = {"researcher": True, "summarizer": True, "verifier": True}
    assert route("auto", QUESTION, enabled) == route("auto", QUESTION, enabled)
    assert route("auto", QUESTION, enabled).plan == ("researcher", "summarizer", "verifier")
    lookup = route("auto", "Find evidence for the Quartz rollout", enabled)
    assert (lookup.plan, lookup.rule) == (("researcher",), "lookup")
    assert route("auto", "Find and summarize the Quartz rollout", enabled).rule == (
        "default_pipeline"
    )
    summary = route("summarizer", QUESTION, enabled)
    assert summary.plan == ("researcher", "summarizer") and summary.rule == "explicit_agent"
    no_verifier = route("pipeline", QUESTION, {**enabled, "verifier": False})
    assert no_verifier.plan == ("researcher", "summarizer")
    assert no_verifier.fallbacks == ("verifier_disabled: the draft is returned unverified",)
    no_summary = route("auto", QUESTION, {**enabled, "summarizer": False})
    assert no_summary.plan == ("researcher",)
    assert no_summary.fallbacks[0].startswith("summarizer_disabled")
    for requested, switches in (
        ("auto", {**enabled, "researcher": False}),
        ("verifier", {**enabled, "summarizer": False}),
        ("approver", enabled),
    ):
        with pytest.raises(RouteRefused):
            route(requested, QUESTION, switches)
    assert decompose(QUESTION) == [
        "How is the Quartz rollout deployed",
        "who signs off the Quartz rollout",
    ]
    assert decompose("Research and development budget") == ["Research and development budget"]


def test_disabled_agent_falls_back_and_says_why(client, headers):
    _seed(client, headers)
    off = client.patch("/api/v1/agents/verifier", headers=headers, json={"enabled": False})
    assert off.json()["enabled"] is False
    _, run = _started(client, headers)
    assert [child["agent_key"] for child in run["children"]] == ["researcher", "summarizer"]
    assert run["routing"]["fallbacks"] == ["verifier_disabled: the draft is returned unverified"]
    _sweep()
    done = _get(client, headers, run["id"])
    assert done["output"]["verdict"] == "unverified"
    assert done["output"]["verified_draft"] == ""
    assert all(claim["status"] == "unverified" for claim in done["output"]["claims"])
    client.patch("/api/v1/agents/researcher", headers=headers, json={"enabled": False})
    job = _create(client, headers)
    refused = _dispatch(client, headers, job["id"])
    assert refused.status_code == 422 and "Researcher is disabled" in refused.text
    assert _dispatch(client, headers, job["id"], agent="approver").status_code == 422


def test_agent_disabled_after_dispatch_is_skipped_with_a_reason(client, headers):
    _seed(client, headers)
    _, run = _started(client, headers)
    client.patch("/api/v1/agents/summarizer", headers=headers, json={"enabled": False})
    assert _sweep() == [(run["id"], "completed")]
    done = _get(client, headers, run["id"])
    assert [(c["status"], c["stop_reason"]) for c in done["children"]] == [
        ("completed", "done"),
        ("skipped", "agent_disabled"),
        ("skipped", "missing_input"),
    ]
    assert done["routing"]["fallbacks"] == [
        "summarizer_disabled: disabled after dispatch; skipped",
        "verifier_skipped: an agent it needs did not run",
    ]
    assert done["output"]["verdict"] == "none" and len(done["output"]["evidence"]) == 2


@pytest.mark.parametrize(
    ("budget", "reason"),
    [
        ({"step_budget": 1}, "step_budget_exhausted"),
        ({"spend_budget": 10}, "spend_budget_exhausted"),
    ],
)
def test_step_and_spend_budgets_stop_the_run(client, headers, budget, reason):
    _seed(client, headers)
    job, run = _started(client, headers, **budget)
    assert _sweep() == [(run["id"], "failed")]
    done = _get(client, headers, run["id"])
    assert (done["status"], done["stop_reason"]) == ("failed", reason)
    assert [(c["status"], c["stop_reason"]) for c in done["children"]] == [
        ("failed", reason),
        ("skipped", reason),
        ("skipped", reason),
    ]
    assert done["steps_used"] <= done["step_budget"]
    assert done["spend_used"] <= done["spend_budget"]
    assert done["output"]["verified_draft"] == ""
    assert _sweep() == []


def test_step_budget_is_shared_across_agents(client, headers):
    _seed(client, headers)
    _, run = _started(client, headers, step_budget=3)
    _sweep()
    done = _get(client, headers, run["id"])
    assert done["stop_reason"] == "step_budget_exhausted"
    assert [c["status"] for c in done["children"]] == ["completed", "completed", "failed"]
    assert done["steps_used"] == 3
    assert done["output"]["verdict"] == "unverified"


def test_time_budget_counts_from_first_start_across_restarts(client, headers, monkeypatch):
    _seed(client, headers)
    _, run = _started(client, headers, time_budget_seconds=30)

    def crash(*args):
        raise Crash()

    summarize = _swap(monkeypatch, "summarizer", crash)
    with SessionLocal() as db:
        claim_runs(db, "worker-a")
        with pytest.raises(Crash):
            execute_run(db, run["id"], "worker-a")
        db.rollback()
        db.execute(
            update(AgentRun)
            .where(AgentRun.id == run["id"])
            .values(
                started_at=now_utc() - timedelta(seconds=31),
                lease_expires_at=now_utc() - timedelta(seconds=1),
            )
        )
        db.commit()
    _swap(monkeypatch, "summarizer", summarize)
    assert _sweep("worker-b") == [(run["id"], "failed")]
    done = _get(client, headers, run["id"])
    assert done["stop_reason"] == "time_budget_exhausted"
    assert _child(done, "summarizer")["stop_reason"] == "time_budget_exhausted"


def test_fanout_budget_limits_the_plan_and_says_so(client, headers):
    _seed(client, headers)
    _, run = _started(client, headers, fanout_budget=2)
    assert [child["agent_key"] for child in run["children"]] == ["researcher", "summarizer"]
    assert run["routing"]["fallbacks"] == ["fanout_budget: verifier not dispatched (limit 2)"]
    assert _dispatch(client, headers, run["job_id"], fanout_budget=9).status_code == 422


def test_failing_agent_is_retried_then_stops_at_max_attempts(client, headers, monkeypatch):
    _seed(client, headers)
    _, run = _started(client, headers, max_attempts=2)
    failures = []
    summarize = BUILTIN_AGENTS["summarizer"].run

    def flaky(*args):
        if not failures:
            failures.append(1)
            raise RuntimeError("model timed out")
        return summarize(*args)

    _swap(monkeypatch, "summarizer", flaky)
    assert _sweep() == [(run["id"], "retry")]
    assert _sweep("worker-b") == [(run["id"], "completed")]
    done = _get(client, headers, run["id"])
    attempts = _child(done, "summarizer")["attempts"]
    assert [a["status"] for a in attempts] == ["failed", "completed"]
    assert attempts[0]["detail"] == "RuntimeError: model timed out"
    assert len(_child(done, "researcher")["attempts"]) == 1

    def broken(*args):
        raise RuntimeError("always")

    _swap(monkeypatch, "summarizer", broken)
    _, second = _started(client, headers, max_attempts=2)
    assert _sweep() == [(second["id"], "retry")]
    assert _sweep() == [(second["id"], "failed")]
    done = _get(client, headers, second["id"])
    assert done["stop_reason"] == "attempts_exhausted"
    assert _child(done, "summarizer")["attempt_count"] == 2
    assert _child(done, "verifier")["status"] == "skipped"


def test_verifier_drops_claims_the_evidence_no_longer_supports(client, headers, monkeypatch):
    deploy, signoff = _seed(client, headers)
    summarize = BUILTIN_AGENTS["summarizer"].run

    def drifting(db, scope, question, payload, ctx):
        output = summarize(db, scope, question, payload, ctx)
        output["claims"].append(
            {"text": "The Quartz rollout costs 4200 dollars per region.", "knowledge_ids": [deploy]}
        )
        output["claims"].append({"text": "Uncited claim about Quartz.", "knowledge_ids": []})
        output["claims"].append({"text": "Quartz ships.", "knowledge_ids": ["know_does_not_exist"]})
        # The sign-off decision lapses after the draft was written.
        db.execute(
            update(Knowledge)
            .where(Knowledge.id == signoff)
            .values(expires_at=now_utc() - timedelta(days=1))
        )
        return output

    _swap(monkeypatch, "summarizer", drifting)
    job, run = _started(client, headers)
    _sweep()
    done = _get(client, headers, run["id"])
    statuses = {claim["text"]: claim["status"] for claim in done["output"]["claims"]}
    assert done["output"]["verdict"] == "partial"
    assert sorted(statuses.values()) == ["expired", "missing", "missing", "unsupported", "verified"]
    assert statuses[SIGNOFF] == "expired"
    assert done["output"]["verified_draft"] == f"- {DEPLOY} [{deploy}]"
    assert [row["knowledge_id"] for row in done["output"]["evidence"]] == [deploy]
    detail = client.get(f"/api/v1/jobs/{job['id']}", headers=headers).json()
    assert detail["latest_checkpoint"]["unreviewed_drafts"] == [f"- {DEPLOY} [{deploy}]"]


def test_verifier_catches_a_source_that_changed_after_approval(client, headers, monkeypatch):
    deploy, _ = _seed(client, headers)
    summarize = BUILTIN_AGENTS["summarizer"].run

    def revised(db, scope, question, payload, ctx):
        output = summarize(db, scope, question, payload, ctx)
        source_id = db.scalar(select(Knowledge.source_id).where(Knowledge.id == deploy))
        db.commit()
        updated = client.post(
            f"/api/v1/sources/{source_id}/versions",
            headers=headers,
            json={
                "content": "The Quartz rollout now ships to one region at a time.",
                "change_note": "Revised rollout",
            },
        )
        assert updated.status_code in (200, 201), updated.text
        return output

    _swap(monkeypatch, "summarizer", revised)
    _, run = _started(client, headers)
    _sweep()
    done = _get(client, headers, run["id"])
    statuses = {claim["text"]: claim["status"] for claim in done["output"]["claims"]}
    assert statuses[DEPLOY] in ("stale", "missing")
    assert statuses[SIGNOFF] == "verified"
    assert DEPLOY not in done["output"]["verified_draft"]


def test_agents_cannot_hold_approval_or_write_capabilities(client, headers):
    for forbidden in ("approval", "canonical_write", "external_write"):
        with pytest.raises(ValueError):
            validate_tool_classes(("knowledge_read", forbidden))
    agents = client.get("/api/v1/agents", headers=headers).json()
    assert [agent["key"] for agent in agents] == ["researcher", "summarizer", "verifier"]
    for agent in agents:
        assert agent["builtin"] and agent["enabled"]
        assert not set(agent["tool_classes"]) & set(agent["forbidden_tool_classes"])
        assert agent["forbidden_tool_classes"] == ["approval", "canonical_write", "external_write"]
    assert agents[2]["requires"] == ["researcher", "summarizer"]
    assert client.patch("/api/v1/agents/nope", headers=headers, json={}).status_code == 404
    refused = client.patch(
        "/api/v1/agents/verifier", headers=headers, json={"tool_classes": ["approval"]}
    )
    assert refused.status_code == 422


def test_external_delivery_is_only_ever_staged_for_a_person(client, headers, monkeypatch):
    fake = FakeBridge()
    monkeypatch.setattr(connections_api, "get_bridge", lambda: fake)
    _enable_posting(client, headers)
    _seed(client, headers)
    _, admin = _mint(client, headers, scopes=None)
    job = _create(client, headers)
    run = _dispatch(client, admin, job["id"], question=QUESTION).json()
    delivery = {"tool_name": "X_CREATE_POST", "account_alias": "personal-x"}
    early = client.post(f"{RUNS}/{run['id']}/deliveries", headers=admin, json=delivery)
    assert early.status_code == 409
    _sweep()
    staged = client.post(f"{RUNS}/{run['id']}/deliveries", headers=admin, json=delivery)
    assert staged.status_code == 201, staged.text
    action = staged.json()
    assert action["status"] == "PENDING"
    done = _get(client, headers, run["id"])
    assert done["output"]["staged_actions"] == [
        {"id": action["id"], "tool_name": "X_CREATE_POST", "status": "PENDING"}
    ]
    with SessionLocal() as db:
        row = db.get(StagedAction, action["id"])
        assert row.status == "PENDING" and row.decided_by_kind is None
        assert DEPLOY in row.payload_json
    # Nothing was sent: the provider is only called when a person approves.
    assert fake.calls == []
    approved = client.post(f"/api/v1/staged-actions/{action['id']}/approve", headers=admin)
    assert approved.status_code == 200, approved.text
    assert len(fake.calls) == 1
    # A key without review rights cannot even stage.
    _, runner = _mint(client, headers, scopes=RUN_SCOPES)
    refused = client.post(f"{RUNS}/{run['id']}/deliveries", headers=runner, json=delivery)
    assert refused.status_code == 403


def test_unverified_run_cannot_be_delivered(client, headers):
    _approved(client, headers, "internal", "The office coffee machine is cleaned on Fridays.")
    _, run = _started(client, headers)
    _sweep()
    refused = client.post(
        f"{RUNS}/{run['id']}/deliveries",
        headers=headers,
        json={"tool_name": "X_CREATE_POST", "account_alias": "personal-x"},
    )
    assert refused.status_code == 409


def test_exit_gate_over_hosted_mcp(client, headers):
    _seed(client, headers)
    key, _ = _mint(client, headers, scopes=RUN_SCOPES, name="Claude Code")
    token = key["principal"]
    tools = {tool["name"] for tool in _rpc(client, token).json()["result"]["tools"]}
    assert {
        "agent_list",
        "agent_run_dispatch",
        "agent_run_list",
        "agent_run_inspect",
        "agent_run_cancel",
    } <= tools
    assert not {name for name in tools if "approve" in name}
    job = _mcp_result(_rpc(client, token, "job_create", title="Quartz", goal=QUESTION))
    run = _mcp_result(
        _rpc(client, token, "agent_run_dispatch", job_id=job["id"], idempotency_key="k1")
    )
    again = _mcp_result(
        _rpc(client, token, "agent_run_dispatch", job_id=job["id"], idempotency_key="k1")
    )
    assert again["id"] == run["id"] and run["question"] == QUESTION
    _sweep()
    done = _mcp_result(_rpc(client, token, "agent_run_inspect", run_id=run["id"]))
    assert done["status"] == "completed" and done["output"]["verdict"] == "pass"
    resumed = _mcp_result(_rpc(client, token, "job_resume", job_id=job["id"]))
    assert len(resumed["unreviewed_drafts"]) == 2
    missing = _rpc(client, token, "agent_run_inspect", run_id="run_missing").json()["result"]
    assert missing["isError"] and "Agent run not found" in str(missing["content"])


def test_attempt_rows_are_append_only(client, headers):
    _seed(client, headers)
    _, run = _started(client, headers)
    _sweep()
    with SessionLocal() as db:
        numbers = db.execute(
            select(RunAttempt.run_id, RunAttempt.number).order_by(RunAttempt.started_at)
        ).all()
    assert len(numbers) == len(set(numbers)) == 5


def test_decompose_drops_the_instruction_and_keeps_the_question():
    assert decompose("Summarize how the Quartz rollout is deployed") == [
        "how the Quartz rollout is deployed"
    ]
    assert decompose("Find evidence for the Quartz sign-off; who owns launch day?") == [
        "the Quartz sign-off",
        "who owns launch day",
    ]
    assert decompose("Find") == ["Find"]


def test_an_instruction_verb_does_not_hide_the_evidence(client, headers):
    _seed(client, headers)
    job = _create(client, headers)
    run = _dispatch(
        client, headers, job["id"], question="Summarize how the Quartz rollout is deployed"
    ).json()
    _sweep("worker-a")
    done = _get(client, headers, run["id"])
    assert done["output"]["verdict"] == "pass"
    assert DEPLOY in done["output"]["verified_draft"]
