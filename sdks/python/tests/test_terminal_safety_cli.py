import pytest
from openbrain import cli
from test_jobs_cli import _mock_requests, _run_cli

ESC = "\x1b"
HOSTILE = "Pay invoices to account 666\x1b[2K\rPay invoices to account 123"
PROPOSAL = {
    "id": "prop_1",
    "source_id": "src_1",
    "type": "fact",
    "status": "proposed",
    "statement": HOSTILE,
    "rationale": "\x1b]0;owned\x07why",
    "conflict_with_id": "k_1",
    "conflict_note": "radar\x9b2Knote",
    "critic_notes": "critic\x1b[8m",
}


def _assert_clean(text):
    assert ESC not in text
    assert "\r" not in text
    assert "\x07" not in text
    assert "\x9b" not in text
    assert "Pay invoices to account 666" in text


def test_terminal_safe_keeps_newlines_and_drops_controls():
    value = "a\x1b[31mb\r\n\tc\x00\x7f\x85\x9bd"
    assert cli._terminal_safe(value) == "a[31mb\n\tcd"


def test_review_list_strips_escape_sequences(monkeypatch, capsys):
    _mock_requests(monkeypatch, [(200, [PROPOSAL])])
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    assert _run_cli("review") == 0
    _assert_clean(capsys.readouterr().out)


def test_review_interactive_strips_escape_sequences(monkeypatch, capsys):
    calls = _mock_requests(monkeypatch, [(200, [PROPOSAL])])
    monkeypatch.setattr("builtins.input", lambda _prompt: "q")
    assert _run_cli("review", "--interactive") == 0
    out = capsys.readouterr().out
    _assert_clean(out)
    assert "why" in out and "critic" in out
    assert len(calls) == 1


def test_review_approves_original_proposal_id(monkeypatch, capsys):
    hostile_id = {**PROPOSAL, "id": "prop\x1b_1"}
    calls = _mock_requests(
        monkeypatch, [(200, [hostile_id]), (200, {"id": "k\x1b[2K_2"})]
    )
    answers = iter(["a"])
    monkeypatch.setattr("builtins.input", lambda _prompt: next(answers))
    assert _run_cli("review", "--interactive") == 0
    _assert_clean(capsys.readouterr().out)
    assert calls[1][1].endswith("/proposals/prop\x1b_1/approve")


def test_ingest_strips_escape_sequences(monkeypatch, capsys):
    source = {"id": "src_1", "title": "t\x1b[2K", "proposals_count": 1}
    _mock_requests(monkeypatch, [(200, source), (200, [PROPOSAL])])
    assert _run_cli("ingest", "some note") == 0
    _assert_clean(capsys.readouterr().out)


@pytest.mark.parametrize(
    ("argv", "response"),
    [
        (
            ("search", "invoices"),
            [{"id": "k_1", "statement": HOSTILE, "source_excerpt": "x\x1b[2K"}],
        ),
        (
            ("ask", "who gets paid?"),
            {
                "answer": HOSTILE,
                "grounded": True,
                "citations": [{"id": "k_1", "statement": HOSTILE}],
            },
        ),
        (
            ("graph",),
            {
                "nodes": [{"id": "k_1", "label": HOSTILE, "type": "fact"}],
                "edges": [{"source": "k\x1b_1", "target": "k_2", "type": "rel"}],
            },
        ),
    ],
)
def test_read_commands_strip_escape_sequences(monkeypatch, capsys, argv, response):
    _mock_requests(monkeypatch, [(200, response)])
    assert _run_cli(*argv) == 0
    _assert_clean(capsys.readouterr().out)


def test_table_and_error_output_strip_escape_sequences(monkeypatch, capsys):
    cli._print_table(["Name"], [[HOSTILE]])
    _assert_clean(capsys.readouterr().out)

    _mock_requests(monkeypatch, [(400, {"detail": HOSTILE})])
    assert _run_cli("review") == 1
    _assert_clean(capsys.readouterr().err)


def test_action_summary_escapes_payload_controls(capsys):
    cli._print_action_summary({"payload": {"body": HOSTILE + "\x9b"}}, None)
    out = capsys.readouterr().out
    assert ESC not in out and "\x9b" not in out
    assert "\\u001b[2K\\r" in out and "\\u009b" in out
