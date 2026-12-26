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
