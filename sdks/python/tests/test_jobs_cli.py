import io
import json
import urllib.error
import urllib.request

import pytest
from openbrain import cli
from openbrain.client import Brain, BrainError

JOB = {
    "id": "job_1",
    "title": "Rollout",
    "goal": "Ship the rollout",
    "status": "active",
    "version": 1,
    "last_client": "claude-code",
}
CHECKPOINT = {"version": 2, "client": "codex", "summary": "Reviewed rollout"}
EMPTY = {"job": JOB, "latest_checkpoint": None, "artifacts": []}
DETAIL = {
    **EMPTY,
    "job": {**JOB, "version": 2, "last_client": "codex"},
    "latest_checkpoint": CHECKPOINT,
}
BRIEF = {**DETAIL, "brief": "Goal: Ship the rollout\nWorking state: Reviewed rollout"}
CONFLICT = {
    "detail": {
        "message": "Job version conflict",
        "current_version": 2,
        "latest_checkpoint": CHECKPOINT,
    }
}


def _mock_requests(monkeypatch, responses):
    calls = []
    incoming = iter(responses)

    def urlopen(request, timeout):
        body = json.loads(request.data) if request.data is not None else None
        calls.append((request.get_method(), request.full_url, body, request.headers))
        status, result = next(incoming)
        response = io.BytesIO(b"" if status == 204 else json.dumps(result).encode())
        if status >= 400:
            raise urllib.error.HTTPError(
                request.full_url, status, "API error", {}, response
            )
        return response

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    return calls


def _run_cli(*argv):
    args = cli.build_parser().parse_args(list(argv))
    return args.func(args)


def test_python_jobs_requests_match_rest_contract(monkeypatch):
    calls = _mock_requests(
        monkeypatch, [(200, []), (201, JOB), (200, EMPTY), (200, BRIEF), (200, DETAIL)]
    )
    client = Brain(
        base_url="https://brain.example/", session="session", workspace_id="work"
    )
    assert client.list_jobs(limit=12) == []
    assert client.create_job("Rollout", "Ship the rollout", client="claude-code") == JOB
    assert client.inspect_job("job_1?test") == EMPTY
    assert client.resume_job("job_1", limit=4, max_chars=800) == BRIEF
    artifact = {"kind": "link", "title": "Plan", "uri": "https://example.test"}
    assert (
        client.checkpoint_job(
            "job_1",
            expected_version=1,
            summary="Reviewed rollout",
            client="codex",
            status="paused",
            open_questions=["Who approves?"],
            decisions=[],
            metadata={"review": True},
            artifacts=[artifact],
        )
        == DETAIL
    )
    assert [(method, url, body) for method, url, body, _ in calls] == [
        ("GET", "https://brain.example/api/v1/jobs?limit=12", None),
        (
            "POST",
            "https://brain.example/api/v1/jobs",
            {
                "title": "Rollout",
                "goal": "Ship the rollout",
                "client": "claude-code",
            },
        ),
        ("GET", "https://brain.example/api/v1/jobs/job_1%3Ftest", None),
        (
            "GET",
            "https://brain.example/api/v1/jobs/job_1/resume?limit=4&max_chars=800",
            None,
        ),
        (
            "POST",
            "https://brain.example/api/v1/jobs/job_1/checkpoint",
            {
                "expected_version": 1,
                "summary": "Reviewed rollout",
                "client": "codex",
                "status": "paused",
                "open_questions": ["Who approves?"],
                "decisions": [],
                "metadata": {"review": True},
                "artifacts": [artifact],
            },
        ),
    ]
    for _, _, _, headers in calls:
        assert headers["X-brain-session"] == "session"
        assert headers["X-brain-workspace"] == "work"
        assert "X-brain-token" not in headers


def test_python_checkpoint_preserves_latest_version_on_conflict(monkeypatch):
    _mock_requests(monkeypatch, [(409, CONFLICT)])
    with pytest.raises(BrainError) as caught:
        Brain().checkpoint_job("job_1", expected_version=1, summary="Stale")
    assert caught.value.status_code == 409
    assert caught.value.detail == CONFLICT


def test_jobs_cli_creates_inspects_and_resumes_by_id(monkeypatch, capsys):
    calls = _mock_requests(monkeypatch, [(201, JOB), (200, EMPTY), (200, BRIEF)])
    assert (
        _run_cli(
            "jobs",
            "create",
            "--title",
            "Rollout",
            "--goal",
            "Ship the rollout",
            "--client",
            "claude-code",
            "--sensitivity",
            "public",
            "--json",
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out) == JOB
    assert calls[0][2] == {
        "title": "Rollout",
        "goal": "Ship the rollout",
        "client": "claude-code",
        "sensitivity": "public",
    }
    assert _run_cli("jobs", "inspect", "job_1") == 0
    assert "No checkpoint yet." in capsys.readouterr().out
    assert _run_cli("jobs", "resume", "job_1", "--max-chars", "800") == 0
    assert capsys.readouterr().out.strip() == BRIEF["brief"]
    assert calls[-1][1].endswith("/api/v1/jobs/job_1/resume?max_chars=800")
    assert calls[-1][2] is None


def test_jobs_cli_list_filters_status_and_handles_empty(monkeypatch, capsys):
    paused = {**JOB, "id": "job_2", "status": "paused"}
    calls = _mock_requests(monkeypatch, [(200, [JOB, paused]), (200, [])])
    assert _run_cli("jobs", "list", "--status", "paused", "--limit", "7", "--json") == 0
    assert json.loads(capsys.readouterr().out) == [paused]
    assert calls[0][1].endswith("/api/v1/jobs?limit=7")
    assert _run_cli("jobs", "list") == 0
    assert capsys.readouterr().out.strip() == "No entries."


def test_jobs_cli_checkpoint_passes_state_and_shows_conflict(monkeypatch, capsys):
    calls = _mock_requests(monkeypatch, [(200, DETAIL), (409, CONFLICT)])
    command = (
        "jobs",
        "checkpoint",
        "job_1",
        "--expected-version",
        "1",
        "--summary",
        "Reviewed rollout",
        "--client",
        "codex",
        "--next-step",
        "Run test",
        "--next-step",
        "Confirm result",
        "--decision",
        "Pause",
        "--open-question",
        "Who approves?",
        "--unreviewed-draft",
        "Draft",
        "--metadata",
        '{"remaining": 1}',
        "--artifact",
        '{"kind":"link","title":"Plan"}',
    )
    assert _run_cli(*command, "--json") == 0
    assert json.loads(capsys.readouterr().out) == DETAIL
    assert calls[0][2] == {
        "expected_version": 1,
        "summary": "Reviewed rollout",
        "client": "codex",
        "next_steps": ["Run test", "Confirm result"],
        "decisions": ["Pause"],
        "open_questions": ["Who approves?"],
        "unreviewed_drafts": ["Draft"],
        "metadata": {"remaining": 1},
        "artifacts": [{"kind": "link", "title": "Plan"}],
    }
    assert _run_cli(*command) == 1
    error = capsys.readouterr().err
    assert "HTTP 409" in error
    assert '"current_version": 2' in error
    assert "Reviewed rollout" in error


def test_jobs_cli_rejects_non_object_metadata(capsys):
    with pytest.raises(SystemExit) as caught:
        _run_cli(
            "jobs",
            "checkpoint",
            "job_1",
            "--expected-version",
            "1",
            "--summary",
            "Test",
            "--metadata",
            "[]",
        )
    assert caught.value.code == 2
    assert "expected a JSON object" in capsys.readouterr().err
