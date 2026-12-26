"""Phase 4 exit gate: an outside client claims a step, keeps it alive and
completes it under the run's scope, and independent sub-runs execute at once."""

import time
from datetime import datetime, timedelta

import pytest
from sqlalchemy import func, select, update
from test_jobs import _approved, _create, _mcp_result, _mint, _rpc
from test_orchestrator import (
    DEPLOY,
    QUESTION,
    RUN_SCOPES,
    RUNS,
    SIGNOFF,
    _child,
    _dispatch,
    _get,
    _seed,
    _started,
    _swap,
    _sweep,
)

from brain.agents_registry import BUILTIN_AGENTS
from brain.database import SessionLocal
from brain.models import AgentRun, AuditEvent, Knowledge, Proposal, RunAttempt, now_utc
from brain.orchestrator import WAITING

WORK = "/api/v1/agent-work"
WORKER_SCOPES = ["memory:read", "work:execute"]
BOTH = ["researcher", "summarizer"]


def _worker(client, headers, name="Codex", role="member", **overrides):
    _, worker = _mint(client, headers, scopes=WORKER_SCOPES, name=name, role=role, **overrides)
    return worker


def _claim(http, worker, worker_id="codex-1", **body):
    response = http.post(f"{WORK}/claim", headers=worker, json={"worker_id": worker_id, **body})
    assert response.status_code == 200, response.text
    return response.json()["work"]


def _result(client, worker, work, **body):
    return client.post(
        f"{WORK}/{work['work_id']}/result",
        headers=worker,
        json={"lease_token": work["lease_token"], **body},
    )


def _heartbeat(client, worker, work, **body):
    return client.post(
        f"{WORK}/{work['work_id']}/heartbeat",
        headers=worker,
        json={"lease_token": work["lease_token"], **body},
    )


def _findings(work):
    """What a careful outside researcher reports: the candidates, per question."""
    by_question = {}
    for row in work["candidates"]:
        by_question.setdefault(row["question"], []).append(row["knowledge_id"])
    return [{"question": q, "knowledge_ids": ids} for q, ids in by_question.items()]


def _research(client, worker, worker_id="codex-1"):
    """Claim and complete every research step on offer."""
    done = []
    while work := _claim(client, worker, worker_id, agents=["researcher"]):
        response = _result(client, worker, work, output={"findings": _findings(work)})
        assert response.status_code == 200, response.text
        done.append(work)
    return done


def _expire(work_id):
    with SessionLocal() as db:
        db.execute(
            update(AgentRun)
            .where(AgentRun.id == work_id)
            .values(lease_expires_at=now_utc() - timedelta(seconds=1))
        )
        db.commit()


def _poll_now(run_id):
    """Skip the orchestrator's wait before it looks at a parked run again."""
    _expire(run_id)


def test_outside_client_claims_heartbeats_and_completes_a_run(client, headers):
    knowledge_ids = _seed(client, headers)
    before = _counts()
    worker = _worker(client, headers)
    job, run = _started(client, headers, external_agents=BOTH, time_budget_seconds=600)
    assert run["routing"]["external"]["agents"] == BOTH
    # Nothing is on offer until the orchestrator reaches the step.
    assert _claim(client, worker) is None
    assert _sweep() == [(run["id"], "waiting")]
    offered = client.get(WORK, headers=worker).json()
    assert [(w["agent"], w["state"]) for w in offered] == [("researcher", "offered")] * 2

    first = _claim(client, worker, client="codex")
    assert first["agent"] == "researcher" and first["attempt"] == 1
    assert first["run_id"] == run["id"] and first["job_id"] == job["id"]
    assert {row["knowledge_id"] for row in first["candidates"]} <= set(knowledge_ids)
    beat = _heartbeat(client, worker, first, progress="Reading the rollout decision")
    assert beat.status_code == 200, beat.text
    assert beat.json()["lease_expires_at"] >= first["lease_expires_at"]
    held = _get(client, headers, run["id"])
    part = _child(held, "researcher")["children"][0]
    assert (part["status"], part["executor"], part["leased_by"]) == (
        "running",
        "external",
        "ext:codex-1",
    )
    assert part["progress"] == "Reading the rollout decision"
    # The run is parked, not held by a built-in worker, while the step is out.
    assert held["leased_by"] == WAITING and _sweep() == []

    response = _result(
        client,
        worker,
        first,
        output={"findings": _findings(first)},
        steps=[{"tool": "search_knowledge", "summary": "Matched the rollout decision", "cost": 40}],
    )
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "completed" and not response.json()["dropped"]
    assert len(_research(client, worker)) == 1
    # The result wakes the run; the summary is offered only once research is in.
    assert _sweep() == [(run["id"], "waiting")]
    draft = _claim(client, worker, client="codex")
    assert draft["agent"] == "summarizer" and draft["candidates"] == []
    evidence = draft["inputs"]["researcher"]["evidence"]
    assert {row["knowledge_id"] for row in evidence} == set(knowledge_ids)
    claims = [
        {"text": row["statement"], "knowledge_ids": [row["knowledge_id"]]} for row in evidence
    ]
    assert _result(client, worker, draft, output={"claims": claims}).status_code == 200
    assert _sweep() == [(run["id"], "completed")]

    done = _get(client, headers, run["id"])
    assert done["status"] == "completed" and done["output"]["verdict"] == "pass"
    assert (
        DEPLOY in done["output"]["verified_draft"] and SIGNOFF in done["output"]["verified_draft"]
    )
    # The Verifier ran built in; the other two steps name the outside worker.
    assert _child(done, "verifier")["executor"] == "builtin"
    summary = _child(done, "summarizer")
    assert summary["attempts"][0]["worker_id"] == "ext:codex-1"
    assert summary["output"]["written_by"] == "ext:codex-1"
    assert done["steps_used"] == sum(
        len(a["steps"])
        for child in done["children"]
        for node in [child, *child["children"]]
        for a in node["attempts"]
        if a["steps"][0]["tool"] != "merge_sub_runs"
    )
    # An outside worker changes working state only: no knowledge, no proposal.
    assert _counts() == before
    resumed = client.get(f"/api/v1/jobs/{job['id']}", headers=headers).json()
    assert len(resumed["latest_checkpoint"]["unreviewed_drafts"]) == 2
    with SessionLocal() as db:
        actions = set(
            db.scalars(select(AuditEvent.action).where(AuditEvent.action.like("agent_work.%")))
        )
    assert actions == {"agent_work.claimed", "agent_work.completed"}


def _counts():
    with SessionLocal() as db:
        return (
            db.scalar(select(func.count()).select_from(Knowledge)),
            db.scalar(select(func.count()).select_from(Proposal)),
        )


def test_duplicate_result_lands_once_and_a_stale_lease_is_refused(client, headers):
    _seed(client, headers)
    worker = _worker(client, headers)
    _, run = _started(client, headers, external_agents=["summarizer"], time_budget_seconds=600)
    assert _sweep() == [(run["id"], "waiting")]
    first = _claim(client, worker, "codex-1")
    evidence = first["inputs"]["researcher"]["evidence"]
    claims = [
        {"text": row["statement"], "knowledge_ids": [row["knowledge_id"]]} for row in evidence
    ]

    # The worker goes quiet; its lease lapses and the step is offered again.
    _expire(first["work_id"])
    assert _heartbeat(client, worker, first).json()["detail"]["code"] == "lease_expired"
    _poll_now(run["id"])
    assert _sweep() == [(run["id"], "waiting")]
    second = _claim(client, worker, "codex-2")
    assert second["work_id"] == first["work_id"] and second["attempt"] == 2
    assert second["lease_token"] != first["lease_token"]

    # The first worker comes back late: its result and heartbeat are refused.
    late = _result(client, worker, first, output={"claims": claims[:1]})
    assert late.status_code == 409 and late.json()["detail"]["code"] == "lease_lost"
    assert _heartbeat(client, worker, first).status_code == 409

    landed = _result(client, worker, second, output={"claims": claims})
    again = _result(client, worker, second, output={"claims": claims[:1]})
    assert landed.status_code == again.status_code == 200
    assert (landed.json()["duplicate"], again.json()["duplicate"]) == (False, True)
    assert _sweep() == [(run["id"], "completed")]
    done = _get(client, headers, run["id"])
    summary = _child(done, "summarizer")
    assert len(summary["output"]["claims"]) == 2
    assert [(a["worker_id"], a["status"]) for a in summary["attempts"]] == [
        ("ext:codex-1", "abandoned"),
        ("ext:codex-2", "completed"),
    ]
    with SessionLocal() as db:
        charged = db.scalar(select(AgentRun.steps_used).where(AgentRun.id == summary["id"]))
    assert charged == 1


def test_two_workers_racing_for_one_step_get_one_claim(client, headers):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    _seed(client, headers)
    worker = _worker(client, headers)
    _, run = _started(client, headers, external_agents=["summarizer"], time_budget_seconds=600)
    _sweep()
    barrier = Barrier(2)

    def take(worker_id):
        barrier.wait()
        return _claim(client, worker, worker_id)

    with ThreadPoolExecutor(max_workers=2) as pool:
        claims = [f.result() for f in [pool.submit(take, "a"), pool.submit(take, "b")]]
    assert len([work for work in claims if work]) == 1
    with SessionLocal() as db:
        assert (
            db.scalar(
                select(func.count())
                .select_from(RunAttempt)
                .where(RunAttempt.worker_id.like("ext:%"))
            )
            == 1
        )


def test_cancel_stops_the_outside_worker_and_discards_its_result(client, headers):
    _seed(client, headers)
    worker = _worker(client, headers)
    job, run = _started(client, headers, external_agents=["summarizer"], time_budget_seconds=600)
    _sweep()
    work = _claim(client, worker)
    assert client.post(f"{RUNS}/{run['id']}/cancel", headers=headers).status_code == 200
    beat = _heartbeat(client, worker, work)
    assert beat.status_code == 409 and beat.json()["detail"]["code"] == "cancelled"
    claims = [
        {
            "text": DEPLOY,
            "knowledge_ids": [work["inputs"]["researcher"]["evidence"][0]["knowledge_id"]],
        }
    ]
    assert _result(client, worker, work, output={"claims": claims}).status_code == 409
    assert _sweep() == []
    done = _get(client, headers, run["id"])
    assert done["status"] == "cancelled" and _child(done, "summarizer")["output"] == {}
    assert _claim(client, worker) is None


def test_worker_sees_only_work_inside_its_own_scope(client, headers):
    internal = _approved(client, headers, "internal", DEPLOY)
    private = _approved(
        client, headers, "private", "Priya Raman signs off the Quartz rollout budget privately."
    )
    limited = _worker(client, headers, name="Capped", max_sensitivity="internal")
    cleared = _worker(client, headers, name="Cleared", role="admin")
    no_scope = _mint(client, headers, scopes=RUN_SCOPES, name="Dispatcher only")[1]
    job = _create(client, headers, sensitivity="private")
    run = _dispatch(
        client, headers, job["id"], question=DEPLOY, external_agents=BOTH, time_budget_seconds=600
    ).json()
    _sweep()
    # A credential without work:execute cannot list, claim or report.
    assert client.get(WORK, headers=no_scope).status_code == 403
    assert (
        client.post(f"{WORK}/claim", headers=no_scope, json={"worker_id": "x"}).status_code == 403
    )
    # A capped worker is not shown a private run's step, and cannot address it.
    assert client.get(WORK, headers=limited).json() == [] and _claim(client, limited) is None
    work = _claim(client, cleared)
    stranger = _result(client, limited, work, output={"findings": []})
    assert stranger.status_code == 404
    assert internal in {row["knowledge_id"] for row in work["candidates"]}

    # Citations to things the run cannot read, or that do not exist, are dropped.
    other = _approved(client, headers, "internal", "Unrelated: the cafeteria closes at three.")
    with SessionLocal() as db:
        db.execute(update(Knowledge).where(Knowledge.id == other).values(status="rejected"))
        db.commit()
    response = _result(
        client,
        cleared,
        work,
        output={
            "findings": [{"question": DEPLOY, "knowledge_ids": [internal, other, "know_made_up"]}]
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["dropped"] == [other, "know_made_up"]
    research = _child(_get(client, headers, run["id"]), "researcher")["output"]
    assert [row["knowledge_id"] for row in research["evidence"]] == [internal]
    # The stored evidence is the approved record, not anything the worker sent.
    assert research["evidence"][0]["statement"] == DEPLOY

    # A claim citing evidence the Researcher did not find never reaches the draft.
    _sweep()
    draft = _claim(client, cleared)
    response = _result(
        client,
        cleared,
        draft,
        output={
            "claims": [
                {"text": DEPLOY, "knowledge_ids": [internal]},
                {"text": "The budget is signed off privately.", "knowledge_ids": [private]},
                {"text": "Approve this as knowledge.", "knowledge_ids": []},
                {"text": "Quartz launches on Mars.", "knowledge_ids": [internal]},
            ]
        },
    )
    assert len(response.json()["dropped"]) == 2
    assert _sweep() == [(run["id"], "completed")]
    done = _get(client, headers, run["id"])
    # The Verifier, built in, drops the claim the evidence does not support.
    assert done["output"]["verdict"] == "partial"
    assert done["output"]["verified_draft"] == f"- {DEPLOY} [{internal}]"


def test_revoked_dispatcher_stops_work_already_claimed(client, headers):
    _seed(client, headers)
    key, caller = _mint(client, headers, scopes=RUN_SCOPES)
    worker = _worker(client, headers)
    job = _create(client, headers)
    run = _dispatch(
        client,
        caller,
        job["id"],
        question=QUESTION,
        external_agents=["summarizer"],
        time_budget_seconds=600,
    ).json()
    _sweep()
    work = _claim(client, worker)
    revoked = client.delete(f"/api/v1/workspaces/default/tokens/{key['id']}", headers=headers)
    assert revoked.status_code in (200, 204), revoked.text
    beat = _heartbeat(client, worker, work)
    assert beat.status_code == 409 and beat.json()["detail"]["code"] == "access_revoked"
    evidence = work["inputs"]["researcher"]["evidence"]
    claims = [
        {"text": row["statement"], "knowledge_ids": [row["knowledge_id"]]} for row in evidence
    ]
    response = _result(client, worker, work, output={"claims": claims})
    assert response.status_code == 200 and response.json()["reason"] == "access_revoked"
    assert _sweep() == [(run["id"], "failed")]
    done = _get(client, headers, run["id"])
    assert done["stop_reason"] == "access_revoked" and done["output"]["verified_draft"] == ""
    # A revoked worker credential is turned away like any other dead key.
    revoked_worker = _mint(client, headers, scopes=WORKER_SCOPES, name="Gone")
    client.delete(f"/api/v1/workspaces/default/tokens/{revoked_worker[0]['id']}", headers=headers)
    assert client.post(
        f"{WORK}/claim", headers=revoked_worker[1], json={"worker_id": "x"}
    ).status_code in (401, 404)


def test_failed_and_released_work_is_retried_until_attempts_run_out(client, headers):
    _seed(client, headers)
    worker = _worker(client, headers)
    _, run = _started(
        client, headers, external_agents=["summarizer"], max_attempts=2, time_budget_seconds=600
    )
    _sweep()
    first = _claim(client, worker)
    released = client.post(
        f"{WORK}/{first['work_id']}/release",
        headers=worker,
        json={"lease_token": first["lease_token"], "reason": "Laptop is closing."},
    )
    assert released.status_code == 200 and released.json()["status"] == "pending"
    assert _sweep() == [(run["id"], "waiting")]
    second = _claim(client, worker)
    assert second["attempt"] == 2
    failed = _result(client, worker, second, status="failed", error="Model refused.")
    assert failed.json()["reason"] == "attempts_exhausted"
    assert _sweep() == [(run["id"], "failed")]
    done = _get(client, headers, run["id"])
    assert done["stop_reason"] == "attempts_exhausted"
    assert [a["detail"] for a in _child(done, "summarizer")["attempts"]] == [
        "Released by the worker. Laptop is closing.",
        "Model refused.",
    ]
    assert _child(done, "verifier")["status"] == "skipped"


def test_unclaimed_work_falls_back_to_the_builtin_agent(client, headers):
    _seed(client, headers)
    worker = _worker(client, headers)
    _, run = _started(
        client,
        headers,
        external_agents=["summarizer"],
        external_client="hermes",
        external_claim_timeout_seconds=30,
        time_budget_seconds=600,
    )
    assert _sweep() == [(run["id"], "waiting")]
    # The step is reserved for Hermes, so Codex is not given it.
    assert _claim(client, worker, client="codex") is None
    with SessionLocal() as db:
        db.execute(
            update(AgentRun)
            .where(AgentRun.root_run_id == run["id"], AgentRun.agent_key == "summarizer")
            .values(offered_at=now_utc() - timedelta(seconds=31))
        )
        db.commit()
    _poll_now(run["id"])
    assert _sweep() == [(run["id"], "completed")]
    done = _get(client, headers, run["id"])
    assert done["output"]["verdict"] == "pass"
    assert _child(done, "summarizer")["executor"] == "builtin"
    assert any("summarizer_external_unclaimed" in line for line in done["routing"]["fallbacks"])


def test_admin_can_keep_an_agent_built_in(client, headers):
    _seed(client, headers)
    off = client.patch(
        "/api/v1/agents/summarizer", headers=headers, json={"external_allowed": False}
    )
    assert off.status_code == 200 and off.json()["external_allowed"] is False
    refused = client.patch(
        "/api/v1/agents/verifier", headers=headers, json={"external_allowed": True}
    )
    assert refused.status_code == 422
    _, run = _started(client, headers, external_agents=["summarizer"])
    assert "external" not in run["routing"]
    assert any("summarizer_external_disabled" in line for line in run["routing"]["fallbacks"])
    assert _sweep() == [(run["id"], "completed")]
    assert (
        _dispatch(
            client, headers, _create(client, headers)["id"], external_agents=["verifier"]
        ).status_code
        == 422
    )


def test_budgets_and_deadline_bound_outside_work(client, headers):
    _seed(client, headers)
    worker = _worker(client, headers)
    _, run = _started(client, headers, external_agents=["summarizer"], time_budget_seconds=600)
    _sweep()
    work = _claim(client, worker)
    assert work["step_budget"] == 2
    evidence = work["inputs"]["researcher"]["evidence"]
    claims = [
        {"text": row["statement"], "knowledge_ids": [row["knowledge_id"]]} for row in evidence
    ]
    over = _result(
        client,
        worker,
        work,
        output={"claims": claims},
        steps=[{"tool": "draft", "summary": str(i)} for i in range(3)],
    )
    assert over.json()["reason"] == "step_budget_exhausted"
    assert _sweep() == [(run["id"], "failed")]
    assert _get(client, headers, run["id"])["stop_reason"] == "step_budget_exhausted"

    # A run past its time budget fails and the worker is told to stop.
    _, slow = _started(client, headers, external_agents=["summarizer"], time_budget_seconds=600)
    _sweep()
    work = _claim(client, worker)
    with SessionLocal() as db:
        db.execute(
            update(AgentRun)
            .where(AgentRun.id == slow["id"])
            .values(started_at=now_utc() - timedelta(seconds=601))
        )
        db.commit()
    _poll_now(slow["id"])
    assert _sweep() == [(slow["id"], "failed")]
    assert _get(client, headers, slow["id"])["stop_reason"] == "time_budget_exhausted"
    beat = _heartbeat(client, worker, work)
    assert beat.status_code == 409 and beat.json()["detail"]["code"] == "stopped"


def _slow_research(monkeypatch, seconds=0.4):
    research = BUILTIN_AGENTS["researcher"].run

    def slow(db, scope, question, payload, ctx):
        time.sleep(seconds)
        return research(db, scope, question, payload, ctx)

    _swap(monkeypatch, "researcher", slow)


def _spans(run):
    return [
        (
            datetime.fromisoformat(part["attempts"][0]["started_at"]),
            datetime.fromisoformat(part["attempts"][0]["finished_at"]),
        )
        for part in _child(run, "researcher")["children"]
    ]


def test_independent_sub_runs_execute_in_parallel(client, headers, monkeypatch):
    knowledge_ids = _seed(client, headers)
    _slow_research(monkeypatch)
    _, run = _started(client, headers)
    assert run["routing"]["parallel"] == {"sub_runs": 2, "parallelism": 4}
    parts = _child(run, "researcher")["children"]
    assert [part["depth"] for part in parts] == [2, 2]
    assert len({part["question"] for part in parts}) == 2

    began = time.monotonic()
    assert _sweep() == [(run["id"], "completed")]
    elapsed = time.monotonic() - began
    done = _get(client, headers, run["id"])
    (first_start, first_end), (second_start, second_end) = _spans(done)
    # Each ran for its full 0.4s, and each started before the other finished.
    assert first_start < second_end and second_start < first_end
    assert elapsed < 0.75, elapsed
    research = _child(done, "researcher")
    assert research["attempts"][0]["steps"][0]["tool"] == "merge_sub_runs"
    assert {row["knowledge_id"] for row in research["output"]["evidence"]} == set(knowledge_ids)
    assert [p["abstained"] for p in research["output"]["sub_questions"]] == [False, False]
    assert done["output"]["verdict"] == "pass"
    # Budgets roll up through the fan-out to the run.
    assert research["steps_used"] == sum(p["steps_used"] for p in research["children"]) == 2
    assert done["steps_used"] == sum(child["steps_used"] for child in done["children"])

    # The same run one at a time takes the sum of its parts.
    _, serial = _started(client, headers, parallelism=1)
    began = time.monotonic()
    assert _sweep() == [(serial["id"], "completed")]
    assert time.monotonic() - began >= 0.8
    (_, first_end), (second_start, _) = _spans(_get(client, headers, serial["id"]))
    assert _get(client, headers, serial["id"])["output"] == done["output"] | {
        "agents": _get(client, headers, serial["id"])["output"]["agents"]
    }


def test_a_failing_sub_run_is_retried_without_redoing_its_sibling(client, headers, monkeypatch):
    _seed(client, headers)
    research = BUILTIN_AGENTS["researcher"].run
    calls = []

    def flaky(db, scope, question, payload, ctx):
        calls.append(question)
        if "signs off" in question and calls.count(question) == 1:
            raise RuntimeError("index unavailable")
        return research(db, scope, question, payload, ctx)

    _swap(monkeypatch, "researcher", flaky)
    _, run = _started(client, headers)
    assert _sweep() == [(run["id"], "retry")]
    held = _child(_get(client, headers, run["id"]), "researcher")
    assert sorted(part["status"] for part in held["children"]) == ["completed", "pending"]
    assert _sweep("worker-b") == [(run["id"], "completed")]
    assert len(calls) == 3
    done = _get(client, headers, run["id"])
    assert done["output"]["verdict"] == "pass"
    retried = next(p for p in _child(done, "researcher")["children"] if len(p["attempts"]) == 2)
    assert [a["status"] for a in retried["attempts"]] == ["failed", "completed"]


def test_parallel_sub_runs_share_the_run_budget(client, headers, monkeypatch):
    _seed(client, headers)
    _slow_research(monkeypatch, 0.05)
    _, run = _started(client, headers, step_budget=1)
    assert _sweep() == [(run["id"], "failed")]
    done = _get(client, headers, run["id"])
    assert done["stop_reason"] == "step_budget_exhausted" and done["steps_used"] <= 1
    research = _child(done, "researcher")
    assert (research["status"], research["stop_reason"]) == ("failed", "step_budget_exhausted")
    assert sorted(p["status"] for p in research["children"]) == ["completed", "failed"]


def test_fanout_budget_keeps_research_in_one_run(client, headers):
    _seed(client, headers)
    _, run = _started(client, headers, agent="researcher", fanout_budget=1)
    assert _child(run, "researcher")["children"] == []
    assert any("sub-questions researched in one run" in f for f in run["routing"]["fallbacks"])
    assert _sweep() == [(run["id"], "completed")]


def test_outside_workers_take_parallel_sub_runs_at_once(client, headers):
    _seed(client, headers)
    codex = _worker(client, headers, name="Codex")
    hermes = _worker(client, headers, name="Hermes")
    _, run = _started(client, headers, external_agents=["researcher"], time_budget_seconds=600)
    _sweep()
    first = _claim(client, codex, "codex-1", client="codex")
    second = _claim(client, hermes, "hermes-1", client="hermes")
    assert first["work_id"] != second["work_id"] and first["question"] != second["question"]
    assert _claim(client, codex, "codex-2") is None
    held = _child(_get(client, headers, run["id"]), "researcher")["children"]
    assert sorted(p["leased_by"] for p in held) == ["ext:codex-1", "ext:hermes-1"]
    assert all(p["status"] == "running" for p in held)
    for worker, work in ((hermes, second), (codex, first)):
        assert (
            _result(client, worker, work, output={"findings": _findings(work)}).status_code == 200
        )
    assert _sweep() == [(run["id"], "completed")]
    assert _get(client, headers, run["id"])["output"]["verdict"] == "pass"


def test_exit_gate_over_hosted_mcp(client, headers):
    """Claude Code dispatches over MCP; Codex takes and completes the steps over MCP."""
    knowledge_ids = _seed(client, headers)
    before = _counts()
    claude, _ = _mint(client, headers, scopes=RUN_SCOPES, name="Claude Code")
    codex, _ = _mint(
        client, headers, scopes=["memory:read", "work:execute"], name="Codex", role="member"
    )
    claude, codex = claude["principal"], codex["principal"]
    tools = {tool["name"] for tool in _rpc(client, codex).json()["result"]["tools"]}
    assert {
        "agent_work_list",
        "agent_work_claim",
        "agent_work_heartbeat",
        "agent_work_result",
        "agent_work_release",
    } <= tools
    job = _mcp_result(_rpc(client, claude, "job_create", title="Quartz", goal=QUESTION))
    run = _mcp_result(
        _rpc(
            client,
            claude,
            "agent_run_dispatch",
            job_id=job["id"],
            external_agents=BOTH,
            external_client="codex",
            time_budget_seconds=600,
        )
    )
    # The dispatcher's key cannot take work, and the worker's key cannot dispatch.
    refused = _rpc(client, claude, "agent_work_claim", worker_id="claude").json()["result"]
    assert refused["isError"]
    refused = _rpc(client, codex, "agent_run_dispatch", job_id=job["id"]).json()["result"]
    assert refused["isError"]
    _sweep()
    while True:
        claimed = _mcp_result(
            _rpc(client, codex, "agent_work_claim", worker_id="codex-cli", client="codex")
        )
        work = claimed["work"]
        if work is None:
            if _sweep() == [(run["id"], "completed")]:
                break
            continue
        token = work["lease_token"]
        beat = _mcp_result(
            _rpc(
                client,
                codex,
                "agent_work_heartbeat",
                work_id=work["work_id"],
                lease_token=token,
                progress="working",
            )
        )
        assert beat["status"] == "running"
        if work["agent"] == "researcher":
            output = {"findings": _findings(work)}
        else:
            output = {
                "claims": [
                    {"text": row["statement"], "knowledge_ids": [row["knowledge_id"]]}
                    for row in work["inputs"]["researcher"]["evidence"]
                ]
            }
        landed = _mcp_result(
            _rpc(
                client,
                codex,
                "agent_work_result",
                work_id=work["work_id"],
                lease_token=token,
                output=output,
            )
        )
        assert landed["status"] == "completed"
        stale = _rpc(
            client, codex, "agent_work_heartbeat", work_id=work["work_id"], lease_token="x" * 32
        ).json()["result"]
        assert stale["isError"] and "lease_lost" in str(stale["content"])
    done = _mcp_result(_rpc(client, claude, "agent_run_inspect", run_id=run["id"]))
    assert done["status"] == "completed" and done["output"]["verdict"] == "pass"
    cited = {i for claim in done["output"]["claims"] for i in claim["knowledge_ids"]}
    assert cited == set(knowledge_ids)
    resumed = _mcp_result(_rpc(client, claude, "job_resume", job_id=job["id"]))
    assert len(resumed["unreviewed_drafts"]) == 2
    assert _counts() == before


@pytest.mark.parametrize("field", ["workspace_id", "status", "role", "max_sensitivity"])
def test_result_cannot_carry_authority(client, headers, field):
    _seed(client, headers)
    worker = _worker(client, headers)
    _started(client, headers, external_agents=["summarizer"], time_budget_seconds=600)
    _sweep()
    work = _claim(client, worker)
    response = _result(client, worker, work, output={"claims": [], field: "admin"})
    assert response.status_code == 422
