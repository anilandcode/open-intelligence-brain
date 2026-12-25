from __future__ import annotations

import random
import string
from time import monotonic

import pytest
from sqlalchemy import select

from brain.access import ReadScope, resolve_workspace
from brain.config import Settings
from brain.database import SessionLocal
from brain.mcp_server import brain_shell_scoped
from brain.models import DEFAULT_WORKSPACE_ID, AuditEvent
from brain.vfs import Entry
from brain.vfs_shell import Shell, acquire, release


class StubFS:
    def __init__(self):
        self.data = {"/test.txt": "pine:2\napple:10\npine:2\nAPRICOT:1\n"}

    def lookup(self, path):
        if path == "/":
            return Entry(path, "directory")
        if path not in self.data:
            raise FileNotFoundError("No such file or directory")
        return Entry(path, "source_content", "src_test")

    def children(self, root):
        if root.path == "/":
            for path in self.data:
                yield self.lookup(path)

    def read(self, entry):
        yield self.data[entry.path]


@pytest.fixture
def fs():
    return StubFS()


def _run(fs, command, *, cwd="/", **settings):
    return Shell(fs, Settings(**settings)).run(command, cwd)


@pytest.mark.parametrize(
    ("command", "stdout", "code"),
    [
        ("pwd; cd / && cat /test.txt | head -n 1", "/\npine:2\n", 0),
        ("cat '/test.txt' | sort | uniq -c | tail -n 1", "2 pine:2\n", 0),
        ("grep -inF 'PINE:' /*.txt", "/test.txt:1:pine:2\n/test.txt:3:pine:2\n", 0),
        ('grep -E "^apple:10$" /test.txt', "apple:10\n", 0),
        ("grep -l apple /test.txt", "/test.txt\n", 0),
        ("grep -cv pine /test.txt", "2\n", 0),
        ("grep -F no-match /test.txt", "", 1),
        ("cat /nope 2>/dev/null || head -1 /test.txt", "pine:2\n", 0),
        ("cat /nope 2>/dev/null && pwd", "", 1),
        ("cat /test.txt | cut -d : -f1 | wc -l", "4\n", 0),
        ("head -1 /test.txt | cut -c 2-4", "ine\n", 0),
        ("find / -name '*.txt' -type f", "/test.txt\n", 0),
        ("tree -L 1 /", "/\n  test.txt\n", 0),
        ("stat /test.txt", "/test.txt\nType: file\n", 0),
        ("cat /test.txt; pwd;", "pine:2\napple:10\npine:2\nAPRICOT:1\n/\n", 0),
        ("", "", 0),
    ],
)
def test_shell_commands(fs, command, stdout, code):
    result = _run(fs, command)
    assert result.stdout == stdout
    assert result.stderr == ""
    assert result.exit_code == code


def test_output_provenance_follows_text_not_listings(fs):
    assert _run(fs, "ls /").files == []
    assert _run(fs, "cat /test.txt | wc -l").files == []
    assert not _run(fs, "cat /test.txt | grep zzz").contains_unreviewed
    result = _run(fs, "cat /test.txt | grep -F pine | head -n 1")
    assert result.contains_unreviewed
    assert [(file.id, file.path) for file in result.files] == [("src_test", "/test.txt")]


@pytest.mark.parametrize(
    "command",
    [
        "pwd > /new",
        "pwd >> /new",
        "pwd 2>/new",
        "pwd && rm /old",
        "mv /old /new",
        "cp /old /new",
        "touch /new",
        "mkdir /new",
        "sed -i /old",
        "pwd | tee /new",
    ],
)
def test_shell_refuses_writes_even_in_unexecuted_branches(fs, command):
    result = _run(fs, command)
    assert result.exit_code == 1
    assert result.stdout == ""
    assert "Read-only file system" in result.stderr
    assert all(
        tool in result.stderr for tool in ("capture_source", "propose_update", "scratch_write")
    )


@pytest.mark.parametrize(
    "command",
    [
        "cat $FILE",
        'cat "$FILE"',
        "cat $(pwd)",
        "cat `pwd`",
        "for n in word; do pwd; done",
        "while pwd; do pwd; done",
        "pwd &",
        "cat << EOF",
        "cat < /test.txt",
        "pwd |",
        "pwd &&",
        "cat 'unterminated",
        "cat /test.txt\x00",
        "grep -E '[' /test.txt",
    ],
)
def test_shell_disallows_unsupported_syntax(fs, command):
    result = _run(fs, command)
    assert result.exit_code == 2
    assert result.stderr
    assert result.files == []


def test_shell_never_dispatches_to_os_and_re2_handles_nested_quantifiers(fs, monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("Virtual commands must not use the host")

    fs.data["/pattern.txt"] = "a" * 120_000 + "b"
    shell = Shell(fs, Settings())
    with monkeypatch.context() as patches:
        for target in ("builtins.open", "subprocess.Popen", "os.system"):
            patches.setattr(target, unexpected)
        start = monotonic()
        result = shell.run("ls /; grep -E '(a+)+$' /pattern.txt; pwd")
        assert monotonic() - start < 2
    assert result.exit_code == 0
    assert result.stdout.endswith("/\n")
    assert result.stderr == ""
    assert not result.truncated


def test_parser_fuzz_always_returns_bounded_results(fs):
    randomizer = random.Random(7082)
    alphabet = string.ascii_letters + string.digits + " -/\\''\"()&|<>;*[]$@\n\x00"
    for _ in range(800):
        tail = "".join(randomizer.choices(alphabet, k=randomizer.randint(0, 125)))
        result = _run(fs, randomizer.choice(("cat ", "grep ", "pwd && ", "")) + tail)
        assert result.exit_code in (0, 1, 2, 127)
        assert len(result.stdout) + len(result.stderr) <= 30_000


@pytest.mark.parametrize(
    ("command", "settings", "error"),
    [
        ("pwd; pwd", {"fs_max_command_chars": 3}, "Command length limit"),
        ("pwd | cat", {"fs_max_pipeline_stages": 1}, "Pipeline stage limit"),
        ("cat /test.txt", {"fs_max_stage_bytes": 3}, "Stage byte limit"),
        ("cat /test.txt", {"fs_max_scan_bytes": 3}, "Scan byte limit"),
        ("cat /test.txt", {"fs_timeout_seconds": 0.000001}, "Command timed out"),
    ],
)
def test_limits_are_clean_errors(fs, command, settings, error):
    result = _run(fs, command, **settings)
    assert result.exit_code == 2
    assert result.truncated
    assert error in result.stderr


def test_listing_and_final_output_limits(fs):
    fs.data["/other.txt"] = "other"
    listed = _run(fs, "ls /", fs_max_ls_entries=1)
    assert listed.exit_code == 0 and listed.truncated
    assert listed.stdout == "test.txt\nListing limited; use find or search.\n"
    limited = _run(fs, "cat /test.txt", fs_max_output_chars=10)
    assert limited.exit_code == 0 and limited.truncated
    assert limited.stdout == "pine:2\n"


def test_per_credential_concurrency_and_empty_workspace_restore(client, headers):
    settings = Settings(fs_enabled=True, fs_max_concurrent_per_credential=1)
    with SessionLocal() as db:
        access = resolve_workspace(db, headers["X-Brain-Token"])
        key = (DEFAULT_WORKSPACE_ID, "owner")
        assert acquire(key, 1)
        try:
            limited = brain_shell_scoped(db, access, "ls /", settings=settings)
            assert limited.exit_code == 2 and "Concurrent command limit" in limited.stderr
        finally:
            release(key)
        allowed = brain_shell_scoped(db, access, "ls /", settings=settings)
        assert allowed.stdout == "README.md\nentities\nhistory\nknowledge\nsources\n"
        assert list(db.scalars(select(AuditEvent))) == []
        assert ReadScope.of(access).workspace_id == DEFAULT_WORKSPACE_ID

    backup = client.get("/api/v1/export", headers=headers).json()
    preview = client.post("/api/v1/restore/preview", headers=headers, json={"backup": backup})
    assert preview.json()["empty_workspace"] is True
    assert preview.json()["valid"] is True
    restore = client.post(
        "/api/v1/restore",
        headers=headers,
        json={"backup": backup, "confirm_empty_workspace": True},
    )
    assert restore.status_code == 200, restore.text
