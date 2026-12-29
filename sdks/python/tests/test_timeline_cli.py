import json
from datetime import datetime
from urllib.parse import parse_qs, urlsplit

import pytest
from openbrain.client import Brain, BrainError
from test_jobs_cli import _mock_requests, _run_cli

ROOT = "https://brain.example"
SINCE = "2026-01-01T00:00:00+00:00"
UNTIL = "2026-02-01T00:00:00+00:00"
EVENT = {
    "id": "ep_1",
    "job_id": "job_1",
    "event_type": "source",
    "recorded_at": UNTIL,
    "occurred_at": SINCE,
    "summary": "Rollout notes",
}
SOURCE = {"title": "Rollout notes", "content": "Notes from the rollout meeting"}
CAPTURED = {"source_id": "src_1"}


def _query(call):
    url = urlsplit(call[1])
    return url.path, parse_qs(url.query)


def test_overview_client(monkeypatch):
    overview = {
        "sources": 1,
        "proposals": 2,
        "canonical": 1,
        "pending_reviews": 1,
        "active_canonical": 0,
        "proposals_by_status": {"proposed": 1, "approved": 1, "rejected": 0},
        "recent_activity": [],
        "engine": {
            "name": "local",
            "available": True,
            "detail": "",
            "container_tag": "",
            "degraded": False,
        },
    }
    calls = _mock_requests(
        monkeypatch, [(200, overview), (403, {"detail": "Forbidden"})]
    )
    client = Brain(base_url=ROOT)
    assert client.overview() == overview
    with pytest.raises(BrainError, match="HTTP 403"):
        client.overview()
    assert all(
        call[0] == "GET" and _query(call) == ("/api/v1/overview", {}) for call in calls
    )


def test_timeline_client_and_cli(monkeypatch, capsys):
    calls = _mock_requests(
        monkeypatch, [(200, []), (200, [EVENT]), (200, [EVENT]), (200, [])]
    )
    client = Brain(base_url=ROOT)
    assert client.timeline() == []
    assert client.timeline(
        "job_1/x",
        clock="recorded_at",
        event_type="source",
        since=datetime.fromisoformat(SINCE),
        until=UNTIL,
        limit=4,
    ) == [EVENT]
    assert (
        _run_cli(
            "timeline",
            "--job-id",
            "job_1/x",
            "--clock",
            "recorded_at",
            "--event-type",
            "source",
            "--since",
            SINCE,
            "--until",
            UNTIL,
            "--limit",
            "4",
            "--json",
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out) == [EVENT]
    assert _run_cli("timeline") == 0
    assert capsys.readouterr().out == "No timeline events.\n"
    workspace = ("/api/v1/timeline", {"clock": ["occurred_at"]})
    job = (
        "/api/v1/jobs/job_1%2Fx/timeline",
        {
            "clock": ["recorded_at"],
            "event_type": ["source"],
            "since": [SINCE],
            "until": [UNTIL],
            "limit": ["4"],
        },
    )
    assert [_query(call) for call in calls] == [workspace, job, job, workspace]
    assert all(call[0] == "GET" and call[2] is None for call in calls)


def test_timeline_errors(monkeypatch, capsys):
    error = (404, {"detail": "Job not found"})
    _mock_requests(monkeypatch, [error, error])
    with pytest.raises(BrainError, match="Job not found"):
        Brain(base_url=ROOT).timeline("missing")
    assert _run_cli("timeline", "--job-id", "missing") == 1
    assert "HTTP 404: Job not found" in capsys.readouterr().err


def test_bitemporal_search_client_and_cli(monkeypatch, capsys):
    matches = [{"id": "kn_1", "statement": "Rollout approved", "as_of": SINCE}]
    calls = _mock_requests(monkeypatch, [(200, matches), (200, [])])
    client = Brain(base_url=ROOT)
    assert (
        client.search(
            "rollout",
            limit=5,
            as_of=datetime.fromisoformat(SINCE),
            known_at=datetime.fromisoformat(UNTIL),
            include_superseded=True,
        )
        == matches
    )
    assert (
        _run_cli(
            "search",
            "rollout",
            "--limit",
            "5",
            "--as-of",
            SINCE,
            "--known-at",
            UNTIL,
            "--include-superseded",
            "--json",
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out) == []
    expected = (
        "/api/v1/knowledge",
        {
            "q": ["rollout"],
            "limit": ["5"],
            "as_of": [SINCE],
            "known_at": [UNTIL],
            "include_superseded": ["true"],
        },
    )
    assert [_query(call) for call in calls] == [expected, expected]


def test_capture_and_redact_client(monkeypatch):
    calls = _mock_requests(monkeypatch, [(201, CAPTURED), (201, CAPTURED), (204, None)])
    client = Brain(base_url=ROOT)
    assert client.capture_job_source("job/x", **SOURCE) == CAPTURED
    assert (
        client.capture_job_transcript(
            "job/x",
            **SOURCE,
            occurred_at=datetime.fromisoformat(SINCE),
            retention_days=7,
        )
        == CAPTURED
    )
    assert client.redact_source("src/x") is None
    assert [call[:3] for call in calls] == [
        ("POST", f"{ROOT}/api/v1/jobs/job%2Fx/sources", SOURCE),
        (
            "POST",
            f"{ROOT}/api/v1/jobs/job%2Fx/transcripts",
            {**SOURCE, "occurred_at": SINCE, "retention_days": 7},
        ),
        ("POST", f"{ROOT}/api/v1/sources/src%2Fx/redact", None),
    ]


def test_capture_and_redact_cli(monkeypatch, capsys):
    calls = _mock_requests(monkeypatch, [(201, CAPTURED), (201, CAPTURED), (204, None)])
    args = (
        "job_1",
        "--title",
        SOURCE["title"],
        "--content",
        SOURCE["content"],
        "--sensitivity",
        "private",
        "--occurred-at",
        SINCE,
    )
    assert _run_cli("jobs", "capture-source", *args, "--kind", "note", "--json") == 0
    assert json.loads(capsys.readouterr().out) == CAPTURED
    assert _run_cli("jobs", "capture-transcript", *args, "--retention-days", "7") == 0
    assert capsys.readouterr().out == "Captured transcript: src_1\n"
    assert _run_cli("redact-source", "src_1", "--json") == 0
    assert json.loads(capsys.readouterr().out) is None
    common = {
        **SOURCE,
        "sensitivity": "private",
        "client": "openbrain-cli",
        "occurred_at": SINCE,
    }
    assert [(m, urlsplit(url).path, body) for m, url, body, _ in calls] == [
        ("POST", "/api/v1/jobs/job_1/sources", {**common, "kind": "note"}),
        ("POST", "/api/v1/jobs/job_1/transcripts", {**common, "retention_days": 7}),
        ("POST", "/api/v1/sources/src_1/redact", None),
    ]


@pytest.mark.parametrize(
    ("method", "operation", "status", "detail"),
    [
        ("capture_job_source", ("jobs", "capture-source"), 404, "Job not found"),
        (
            "capture_job_transcript",
            ("jobs", "capture-transcript"),
            409,
            "Capture disabled",
        ),
        ("redact_source", ("redact-source",), 403, "Admin role required"),
    ],
)
def test_capture_and_redact_errors(
    monkeypatch, capsys, method, operation, status, detail
):
    _mock_requests(monkeypatch, [(status, {"detail": detail})] * 2)
    kwargs = SOURCE if operation[0] == "jobs" else {}
    with pytest.raises(BrainError, match=detail):
        getattr(Brain(base_url=ROOT), method)("missing", **kwargs)
    args = (
        ("--title", SOURCE["title"], "--content", SOURCE["content"]) if kwargs else ()
    )
    assert _run_cli(*operation, "missing", *args) == 1
    assert f"HTTP {status}: {detail}" in capsys.readouterr().err
