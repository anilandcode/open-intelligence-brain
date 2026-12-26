import json

from openbrain.client import Brain
from test_jobs_cli import _mock_requests, _run_cli

CHILD = {
    "id": "run_2",
    "agent_key": "researcher",
    "status": "completed",
    "stop_reason": "done",
    "steps_used": 2,
    "step_budget": 4,
    "attempt_count": 1,
    "children": [],
}
RUN = {
    "id": "run_1",
    "agent_key": "orchestrator",
    "status": "completed",
    "stop_reason": "done",
    "steps_used": 5,
    "step_budget": 24,
    "attempt_count": 1,
    "routing": {
        "reason": "Open request: full pipeline.",
        "fallbacks": ["verifier disabled; draft is unverified"],
    },
    "output": {"verdict": "pass", "verified_draft": "Staged across three regions."},
    "children": [CHILD],
}
AGENT = {
    "key": "verifier",
    "version": 1,
    "enabled": False,
    "max_sensitivity": "internal",
    "tool_classes": ["knowledge_read"],
}
ACTION = {"id": "act_1", "tool_name": "slack_post_message", "status": "pending"}


def test_python_agent_run_requests_match_rest_contract(monkeypatch):
    calls = _mock_requests(
        monkeypatch,
        [
            (200, [AGENT]),
            (200, AGENT),
            (201, RUN),
            (200, [RUN]),
            (200, RUN),
            (200, RUN),
            (201, ACTION),
        ],
    )
    client = Brain(
        base_url="https://brain.example/", session="session", workspace_id="work"
    )
    assert client.list_agent_definitions() == [AGENT]
    assert client.update_agent_definition("verifier", enabled=False) == AGENT
    assert (
        client.dispatch_agent_run(
            "job_1", agent="auto", idempotency_key="handoff-1", fanout_budget=2
        )
        == RUN
    )
    assert client.list_agent_runs(limit=5, job_id="job_1") == [RUN]
    assert client.inspect_agent_run("run_1?x") == RUN
    assert client.cancel_agent_run("run_1") == RUN
    assert (
        client.stage_agent_run_delivery(
            "run_1", tool_name="slack_post_message", payload={"channel": "C1"}
        )
        == ACTION
    )
    root = "https://brain.example/api/v1"
    assert [(method, url, body) for method, url, body, _ in calls] == [
        ("GET", f"{root}/agents", None),
        ("PATCH", f"{root}/agents/verifier", {"enabled": False}),
        (
            "POST",
            f"{root}/agent-runs",
            {
                "job_id": "job_1",
                "agent": "auto",
                "idempotency_key": "handoff-1",
                "fanout_budget": 2,
            },
        ),
        ("GET", f"{root}/agent-runs?limit=5&job_id=job_1", None),
        ("GET", f"{root}/agent-runs/run_1%3Fx", None),
        ("POST", f"{root}/agent-runs/run_1/cancel", None),
        (
            "POST",
            f"{root}/agent-runs/run_1/deliveries",
            {"tool_name": "slack_post_message", "payload": {"channel": "C1"}},
        ),
    ]


def test_runs_cli_dispatches_and_renders_the_run_tree(monkeypatch, capsys):
    calls = _mock_requests(monkeypatch, [(201, RUN), (200, RUN), (200, [RUN])])
    assert (
        _run_cli(
            "runs", "dispatch", "job_1", "--idempotency-key", "k1", "--step-budget", "9"
        )
        == 0
    )
    assert calls[0][2] == {
        "job_id": "job_1",
        "client": "openbrain-cli",
        "idempotency_key": "k1",
        "step_budget": 9,
    }
    out = capsys.readouterr().out
    assert "orchestrator run_1 completed (done) steps 5/24 attempts 1" in out
    assert "  researcher run_2 completed (done) steps 2/4 attempts 1" in out
    assert "Routing: Open request: full pipeline." in out
    assert "Fallback: verifier disabled; draft is unverified" in out
    assert "Verdict: pass" in out
    assert "Unreviewed draft:\nStaged across three regions." in out
    assert _run_cli("runs", "inspect", "run_1", "--json") == 0
    assert json.loads(capsys.readouterr().out) == RUN
    assert _run_cli("runs", "list", "--job", "job_1", "--limit", "3") == 0
    assert calls[-1][1].endswith("/api/v1/agent-runs?limit=3&job_id=job_1")


def test_runs_cli_manages_agents_cancels_and_stages_delivery(monkeypatch, capsys):
    calls = _mock_requests(
        monkeypatch, [(200, [AGENT]), (200, AGENT), (200, RUN), (201, ACTION)]
    )
    assert _run_cli("runs", "agents") == 0
    assert "verifier" in capsys.readouterr().out
    assert _run_cli("runs", "agent-set", "verifier", "--enabled", "off") == 0
    assert calls[-1][2] == {"enabled": False}
    assert "verifier: disabled, ceiling internal" in capsys.readouterr().out
    assert _run_cli("runs", "cancel", "run_1") == 0
    assert calls[-1][1].endswith("/api/v1/agent-runs/run_1/cancel")
    capsys.readouterr()
    assert (
        _run_cli(
            "runs",
            "deliver",
            "run_1",
            "--tool",
            "slack_post_message",
            "--payload",
            '{"channel": "C1"}',
        )
        == 0
    )
    assert calls[-1][2] == {
        "tool_name": "slack_post_message",
        "payload": {"channel": "C1"},
    }
    assert "runs only after a person approves it" in capsys.readouterr().out


def test_runs_cli_delivers_with_connection_id(monkeypatch):
    calls = _mock_requests(monkeypatch, [(201, ACTION)])
    assert (
        _run_cli(
            "runs",
            "deliver",
            "run_1",
            "--tool",
            "slack_post_message",
            "--connection-id",
            "conn_1",
        )
        == 0
    )
    assert calls[-1][2] == {
        "tool_name": "slack_post_message",
        "connection_id": "conn_1",
    }


WORK = {
    "work_id": "run_9",
    "run_id": "run_1",
    "job_id": "job_1",
    "job_title": "Quartz",
    "agent": "researcher",
    "question": "Who signs off?",
    "attempt": 1,
    "max_attempts": 3,
    "lease_token": "lease-token-0123456789abcdef",
    "lease_expires_at": "2026-01-01T00:02:00Z",
    "heartbeat_seconds": 40,
    "instructions": "Cite only the candidates.",
    "candidates": [{"knowledge_id": "know_1", "statement": "Priya signs off."}],
}
LEASE = {
    "work_id": "run_9",
    "status": "running",
    "lease_expires_at": "2026-01-01T00:04:00Z",
}
LANDED = {
    "work_id": "run_9",
    "run_id": "run_1",
    "status": "completed",
    "reason": "done",
    "duplicate": False,
    "dropped": ["know_made_up"],
}
OFFER = {
    "work_id": "run_9",
    "agent": "researcher",
    "state": "claimed",
    "worker": "ext:codex-1",
    "assigned_client": "codex",
    "attempt_count": 1,
    "max_attempts": 3,
    "progress": "Reading",
    "question": "Who signs off?",
}


def test_python_agent_work_requests_match_rest_contract(monkeypatch):
    calls = _mock_requests(
        monkeypatch,
        [
            (200, [OFFER]),
            (200, {"work": WORK, "offered": 1}),
            (200, LEASE),
            (200, LANDED),
            (200, LANDED),
        ],
    )
    client = Brain(
        base_url="https://brain.example/", session="session", workspace_id="work"
    )
    token = WORK["lease_token"]
    output = {"findings": [{"question": "Who signs off?", "knowledge_ids": ["know_1"]}]}
    assert client.list_agent_work(limit=5) == [OFFER]
    assert (
        client.claim_agent_work("codex-1", client="codex", agents=["researcher"])[
            "work"
        ]
        == WORK
    )
    assert client.heartbeat_agent_work("run_9", token, progress="Reading") == LEASE
    assert client.submit_agent_work_result("run_9?x", token, output=output) == LANDED
    assert client.release_agent_work("run_9", token, reason="Closing") == LANDED
    root = "https://brain.example/api/v1/agent-work"
    assert [(method, url, body) for method, url, body, _ in calls] == [
        ("GET", f"{root}?limit=5", None),
        (
            "POST",
            f"{root}/claim",
            {"worker_id": "codex-1", "client": "codex", "agents": ["researcher"]},
        ),
        (
            "POST",
            f"{root}/run_9/heartbeat",
            {"lease_token": token, "progress": "Reading"},
        ),
        (
            "POST",
            f"{root}/run_9%3Fx/result",
            {"lease_token": token, "status": "completed", "output": output},
        ),
        ("POST", f"{root}/run_9/release", {"lease_token": token, "reason": "Closing"}),
    ]


def test_runs_cli_offers_steps_and_works_them_as_an_outside_worker(monkeypatch, capsys):
    offered = {
        **RUN,
        "status": "running",
        "routing": {"parallel": {"sub_runs": 2, "parallelism": 4}},
        "children": [
            {
                **CHILD,
                "status": "running",
                "stop_reason": "",
                "executor": "external",
                "leased_by": "ext:codex-1",
                "progress": "Reading",
            }
        ],
    }
    calls = _mock_requests(
        monkeypatch,
        [
            (201, offered),
            (200, AGENT),
            (200, [OFFER]),
            (200, {"work": WORK, "offered": 1}),
            (200, {"work": None, "offered": 0}),
            (200, LEASE),
            (200, LANDED),
            (200, {**LANDED, "status": "pending", "reason": "", "dropped": []}),
        ],
    )
    assert (
        _run_cli(
            "runs",
            "dispatch",
            "job_1",
            "--external",
            "researcher",
            "--external-client",
            "codex",
            "--external-claim-timeout",
            "60",
            "--parallelism",
            "2",
        )
        == 0
    )
    assert calls[-1][2] == {
        "job_id": "job_1",
        "client": "openbrain-cli",
        "external_agents": ["researcher"],
        "external_client": "codex",
        "external_claim_timeout_seconds": 60,
        "parallelism": 2,
    }
    out = capsys.readouterr().out
    assert "[outside worker ext:codex-1: Reading]" in out
    assert "Parallel: 2 sub-runs, up to 4 at once" in out
    assert _run_cli("runs", "agent-set", "verifier", "--external", "off") == 0
    assert calls[-1][2] == {"external_allowed": False}
    capsys.readouterr()
    assert _run_cli("runs", "work", "list") == 0
    out = capsys.readouterr().out
    assert (
        "run_9 researcher claimed by ext:codex-1 for codex attempt 1/3: Reading" in out
    )
    assert _run_cli("runs", "work", "claim", "codex-1", "--agent", "researcher") == 0
    assert calls[-1][2] == {
        "worker_id": "codex-1",
        "client": "openbrain-cli",
        "agents": ["researcher"],
    }
    out = capsys.readouterr().out
    assert "Claimed run_9 (researcher, attempt 1/3) on run run_1" in out
    assert f"Lease token (shown once): {WORK['lease_token']}" in out
    assert "candidate know_1: Priya signs off." in out
    assert _run_cli("runs", "work", "claim", "codex-1") == 0
    assert "Nothing to claim (0 offered)." in capsys.readouterr().out
    token = WORK["lease_token"]
    assert (
        _run_cli("runs", "work", "heartbeat", "run_9", token, "--progress", "Reading")
        == 0
    )
    assert "run_9 running; lease expires" in capsys.readouterr().out
    output = (
        '{"findings": [{"question": "Who signs off?", "knowledge_ids": ["know_1"]}]}'
    )
    assert _run_cli("runs", "work", "result", "run_9", token, "--output", output) == 0
    assert calls[-1][2] == {
        "lease_token": token,
        "status": "completed",
        "output": json.loads(output),
    }
    out = capsys.readouterr().out
    assert "run_9 completed (done)" in out and "Dropped: know_made_up" in out
    assert _run_cli("runs", "work", "release", "run_9", token, "--reason", "Bye") == 0
    assert calls[-1][1].endswith("/api/v1/agent-work/run_9/release")
    assert "run_9 pending" in capsys.readouterr().out
