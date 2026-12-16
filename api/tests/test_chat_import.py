from __future__ import annotations

import asyncio
import io
import json
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

import pytest
from fastapi import HTTPException
from openbrain import cli as openbrain_cli
from sqlalchemy import func, select
from starlette.testclient import TestClient

from brain import chat_imports
from brain import main as brain_main
from brain.chat_imports import (
    ImportedConversation,
    ImportFormatError,
    conversation_sources,
    read_export,
)
from brain.database import SessionLocal
from brain.models import AuditEvent, Knowledge, Proposal, Source, SourceSpan, SourceVersion
from brain.transcripts import speaker_at

FIXTURES = Path(__file__).parent / "fixtures"


def _fixture_bytes(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def _zip_bytes(member: str, content: bytes, extra: dict[str, bytes] | None = None) -> bytes:
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(member, content)
        for name, body in (extra or {}).items():
            archive.writestr(name, body)
    return output.getvalue()


def test_chatgpt_walks_only_the_visible_branch_and_filters_hidden_and_nontext_messages():
    provider, conversations = read_export(_fixture_bytes("chatgpt_export.json"))

    assert provider == "chatgpt"
    assert len(conversations) == 1
    conversation = conversations[0]
    assert conversation.external_id == "chatgpt-conversation-1"
    assert conversation.created_at == datetime.fromtimestamp(1710000000, UTC)
    assert conversation.turns == [
        ("user", "What is our migration plan for the quarter?"),
        ("assistant", "The planning team chose \nthe amber route."),
        ("user", "We decided to keep the amber route for the quarter."),
        ("assistant", "The next review is scheduled for Friday."),
    ]
    assert not any(
        secret in turn
        for _, turn in conversation.turns
        for secret in (
            "ABANDONED_BRANCH_SECRET",
            "SYSTEM_SECRET",
            "TOOL_SECRET",
            "HIDDEN_SECRET",
            "CODE_SECRET",
        )
    )


def test_claude_prefers_text_blocks_and_falls_back_to_text_field():
    provider, conversations = read_export(_fixture_bytes("claude_export.json"))

    assert provider == "claude"
    assert conversations[0].external_id == "claude-conversation-1"
    assert conversations[0].created_at == datetime(2024, 3, 9, 15, 20, tzinfo=UTC)
    assert conversations[0].turns == [
        ("user", "We agreed to keep the project local."),
        ("assistant", "The local design protects customer data.\nThe team can work offline."),
        ("assistant", "The fallback preserves this assistant turn."),
    ]


def test_zip_reads_nested_conversations_json_only():
    provider, conversations = read_export(
        _zip_bytes(
            "account/export/conversations.json",
            _fixture_bytes("chatgpt_export.json"),
            {"account/profile.json": b'{"secret":"not a conversation"}'},
        )
    )

    assert provider == "chatgpt"
    assert conversations[0].external_id == "chatgpt-conversation-1"


def test_zip_requires_conversations_json():
    with pytest.raises(ImportFormatError, match="does not contain conversations.json"):
        read_export(_zip_bytes("account/profile.json", b"[]"))


def test_zip_rejects_multiple_conversations_json_members():
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("account-one/conversations.json", b"[]")
        archive.writestr("account-two/conversations.json", b"[]")

    with pytest.raises(ImportFormatError, match="multiple conversations.json"):
        read_export(output.getvalue())


def test_corrupt_zip_is_refused():
    corrupted = bytearray(_zip_bytes("conversations.json", b"[]"))
    central_directory = corrupted.index(b"PK\x01\x02")
    corrupted[central_directory + 16] ^= 0x01

    with pytest.raises(ImportFormatError, match="invalid or corrupted"):
        read_export(bytes(corrupted))


def test_encrypted_zip_member_is_refused(monkeypatch):
    archive_bytes = _zip_bytes("conversations.json", b"[]")
    original_infolist = zipfile.ZipFile.infolist

    def encrypted_infolist(archive):
        members = original_infolist(archive)
        members[0].flag_bits |= 0x1
        return members

    monkeypatch.setattr(zipfile.ZipFile, "infolist", encrypted_infolist)
    with pytest.raises(ImportFormatError, match="Encrypted ZIP members"):
        read_export(archive_bytes)


def test_zip_rejects_declared_uncompressed_size_over_limit(monkeypatch):
    monkeypatch.setattr(chat_imports, "MAX_CONVERSATIONS_JSON_BYTES", 16)
    with pytest.raises(ImportFormatError, match="200 MB uncompressed limit"):
        read_export(_zip_bytes("conversations.json", b" " * 17))


def test_zip_enforces_uncompressed_limit_while_reading(monkeypatch):
    monkeypatch.setattr(chat_imports, "MAX_CONVERSATIONS_JSON_BYTES", 32)
    archive_bytes = _zip_bytes("conversations.json", b"[]")
    original_open = zipfile.ZipFile.open

    class ExpandingMember:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return None

        def read(self, _size):
            return b"x" * 33

    def expanding_open(archive, name, *args, **kwargs):
        if getattr(name, "filename", name) == "conversations.json":
            return ExpandingMember()
        return original_open(archive, name, *args, **kwargs)

    monkeypatch.setattr(zipfile.ZipFile, "open", expanding_open)
    with pytest.raises(ImportFormatError, match="200 MB uncompressed limit"):
        read_export(archive_bytes)


def test_unknown_format_error_does_not_echo_export_content():
    secret = "PRIVATE_CHAT_CONTENT_SHOULD_NOT_BE_ECHOED"
    with pytest.raises(ImportFormatError) as error:
        read_export(json.dumps([{"title": secret}]).encode())
    assert secret not in str(error.value)


def test_conversation_sources_default_to_user_turns_and_keep_transcript_speakers():
    _, conversations = read_export(_fixture_bytes("claude_export.json"))

    sources = conversation_sources(conversations[0], "claude")

    assert len(sources) == 1
    source = sources[0]
    assert source.kind == "transcript"
    assert source.sensitivity == "private"
    assert source.title == "Project notes (Claude, 2024-03-09)"
    assert source.content == "Me: We agreed to keep the project local."
    assert "The local design protects customer data." not in source.content
    assert speaker_at(source.content, source.content.index("project")) == "Me"


def test_conversation_sources_can_include_assistant_turns_and_collapse_whitespace():
    conversation = ImportedConversation(
        external_id="long-id",
        title="Team call",
        created_at=datetime(2024, 1, 2, tzinfo=UTC),
        turns=[
            ("user", "I decided\n  to keep   this."),
            ("assistant", "A model answer\nwith extra   spacing."),
        ],
    )

    source = conversation_sources(conversation, "chatgpt", include_assistant=True)[0]

    assert source.content == (
        "Me: I decided to keep this.\nChatGPT: A model answer with extra spacing."
    )
    assert speaker_at(source.content, source.content.index("A model")) == "ChatGPT"


def test_conversation_sources_skip_short_conversations():
    conversation = ImportedConversation(
        external_id="short",
        title="",
        created_at=None,
        turns=[("user", "A" * 19), ("assistant", "excluded by default")],
    )

    assert conversation_sources(conversation, "chatgpt") == []

    exactly_twenty_characters = ImportedConversation(
        external_id="twenty",
        title="",
        created_at=None,
        turns=[("user", "A" * 20)],
    )
    assert len(conversation_sources(exactly_twenty_characters, "chatgpt")) == 1


def test_long_conversation_is_split_at_turn_boundaries_under_source_limit():
    conversation = ImportedConversation(
        external_id="long",
        title="Long conversation",
        created_at=datetime(2024, 1, 2, tzinfo=UTC),
        turns=[
            ("user", "A" * 60_000),
            ("user", "B" * 60_000),
        ],
    )

    sources = conversation_sources(conversation, "claude")

    assert len(sources) == 2
    assert [source.title for source in sources] == [
        "Long conversation (Claude, 2024-01-02) (part 1)",
        "Long conversation (Claude, 2024-01-02) (part 2)",
    ]
    assert all(len(source.content) <= chat_imports.MAX_SOURCE_CHARS for source in sources)
    assert all(source.content.startswith("Me: ") for source in sources)


def test_long_conversation_rebalances_a_short_final_part():
    conversation = ImportedConversation(
        external_id="long-tail",
        title="Long tail",
        created_at=datetime(2024, 1, 2, tzinfo=UTC),
        turns=[("user", "A" * 99_996), ("user", "x")],
    )

    sources = conversation_sources(conversation, "chatgpt")

    assert len(sources) == 2
    assert all(20 <= len(source.content) <= chat_imports.MAX_SOURCE_CHARS for source in sources)


def _chat_file(name: str = "claude_export.json") -> dict[str, tuple[str, bytes, str]]:
    return {"file": (name, _fixture_bytes(name), "application/json")}


def test_preview_reports_conversations_without_creating_sources(client: TestClient, headers):
    response = client.post(
        "/api/v1/import/chats/preview",
        headers=headers,
        files=_chat_file(),
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["provider"] == "claude"
    assert body["total"] == 1
    assert body["conversations"][0]["external_id"] == "claude-conversation-1"
    assert body["conversations"][0]["user_turns"] == 1
    assert body["conversations"][0]["assistant_turns"] == 2
    assert body["conversations"][0]["chars"] > 20
    with SessionLocal() as db:
        assert db.scalar(select(func.count(Source.id))) == 0
        assert db.scalar(select(func.count(Proposal.id))) == 0


def test_unknown_format_returns_400_without_echoing_content(client: TestClient, headers):
    secret = "DO_NOT_ECHO_PRIVATE_CHAT_CONTENT"
    response = client.post(
        "/api/v1/import/chats/preview",
        headers=headers,
        files={
            "file": ("unknown.json", json.dumps([{"title": secret}]).encode(), "application/json")
        },
    )

    assert response.status_code == 400
    assert secret not in response.text


def test_import_creates_private_sources_and_proposals_only_without_assistant_text(
    client: TestClient, headers
):
    response = client.post(
        "/api/v1/import/chats",
        headers=headers,
        files=_chat_file(),
        data={"conversation_ids": json.dumps(["claude-conversation-1"])},
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["provider"] == "claude"
    assert len(body["created"]) == 1
    assert body["created"][0]["proposals"] > 0
    assert body["skipped"] == []
    with SessionLocal() as db:
        source = db.get(Source, body["created"][0]["source_id"])
        assert source is not None
        assert source.kind == "transcript"
        assert source.sensitivity == "private"
        assert "We agreed to keep the project local." in source.content
        assert "The local design protects customer data." not in source.content
        assert db.scalar(select(func.count(Knowledge.id))) == 0
        proposals = list(db.scalars(select(Proposal).where(Proposal.source_id == source.id)).all())
        assert proposals
        assert all(
            "The local design protects customer data." not in proposal.statement
            for proposal in proposals
        )
        imports = list(
            db.scalars(select(AuditEvent).where(AuditEvent.action == "source.imported_chats")).all()
        )
        assert len(imports) == 1
        assert "claude" in imports[0].detail
        assert "1 source parts created" in imports[0].detail
        assert "We agreed to keep the project local." not in imports[0].detail
        assert "The local design protects customer data." not in imports[0].detail


def test_import_never_auto_approves_even_when_workspace_policy_would(client: TestClient, headers):
    from brain.services import get_or_create_workspace_policy

    with SessionLocal() as db:
        policy = get_or_create_workspace_policy(db, "ws_default")
        policy.auto_approve_enabled = True
        policy.auto_approve_types = "decision,lesson,evidence,fact,belief,thesis"
        policy.auto_approve_max_sensitivity = "private"
        policy.require_clean_critic = False
        policy.require_zero_conflicts = False
        db.commit()

    response = client.post(
        "/api/v1/import/chats",
        headers=headers,
        files=_chat_file("chatgpt_export.json"),
        data={"conversation_ids": json.dumps(["chatgpt-conversation-1"])},
    )

    assert response.status_code == 200, response.text
    with SessionLocal() as db:
        assert db.scalar(select(func.count(Knowledge.id))) == 0
        proposals = list(db.scalars(select(Proposal)).all())
        assert proposals
        assert all(proposal.status == "proposed" for proposal in proposals)


def test_import_can_include_assistant_turns_and_preserves_speaker_on_spans(
    client: TestClient, headers
):
    response = client.post(
        "/api/v1/import/chats",
        headers=headers,
        files=_chat_file(),
        data={
            "conversation_ids": json.dumps(["claude-conversation-1"]),
            "include_assistant": "true",
        },
    )

    assert response.status_code == 200, response.text
    source_id = response.json()["created"][0]["source_id"]
    with SessionLocal() as db:
        source = db.get(Source, source_id)
        assert source is not None
        assert "Claude: The local design protects customer data." in source.content
        position = source.content.index("The local design protects customer data.")
        assert speaker_at(source.content, position) == "Claude"
        version = db.scalar(select(SourceVersion).where(SourceVersion.source_id == source.id))
        assert version is not None
        spans = list(
            db.scalars(select(SourceSpan).where(SourceSpan.source_version_id == version.id)).all()
        )
        assert any(span.speaker == "Claude" for span in spans)


def test_reimport_skips_identical_source_parts(client: TestClient, headers):
    payload = {
        "headers": headers,
        "files": _chat_file("chatgpt_export.json"),
        "data": {"conversation_ids": json.dumps(["chatgpt-conversation-1"])},
    }
    first = client.post("/api/v1/import/chats", **payload)
    second = client.post("/api/v1/import/chats", **payload)

    assert first.status_code == second.status_code == 200
    assert len(first.json()["created"]) == 1
    assert second.json()["created"] == []
    assert second.json()["skipped"] == [
        {
            "external_id": "chatgpt-conversation-1",
            "title": "Quarterly planning (ChatGPT, 2024-03-09)",
            "reason": "already imported",
        }
    ]
    with SessionLocal() as db:
        assert db.scalar(select(func.count(Source.id))) == 1


def test_import_lists_unknown_ids_and_rejects_more_than_500_ids(client: TestClient, headers):
    unknown = client.post(
        "/api/v1/import/chats",
        headers=headers,
        files=_chat_file(),
        data={"conversation_ids": json.dumps(["not-in-export"])},
    )
    too_many = client.post(
        "/api/v1/import/chats",
        headers=headers,
        files=_chat_file(),
        data={"conversation_ids": json.dumps([f"id-{index}" for index in range(501)])},
    )

    assert unknown.status_code == 200
    assert unknown.json()["skipped"] == [
        {"external_id": "not-in-export", "title": "", "reason": "not in file"}
    ]
    assert too_many.status_code == 400


def test_import_all_rejects_more_than_500_conversations(client: TestClient, headers, monkeypatch):
    conversation = ImportedConversation("id", "", None, [])
    monkeypatch.setattr(
        brain_main,
        "read_export",
        lambda _raw: ("claude", [conversation] * 501),
    )
    response = client.post(
        "/api/v1/import/chats",
        headers=headers,
        files=_chat_file(),
        data={"all": "true"},
    )

    assert response.status_code == 400


def test_import_reports_short_conversation_as_skipped(client: TestClient, headers):
    short_export = json.dumps(
        [
            {
                "uuid": "short-conversation",
                "name": "Short",
                "created_at": "2024-03-09T00:00:00Z",
                "chat_messages": [{"sender": "human", "text": "short"}],
            }
        ]
    ).encode()
    response = client.post(
        "/api/v1/import/chats",
        headers=headers,
        files={"file": ("short.json", short_export, "application/json")},
        data={"all": "true"},
    )

    assert response.status_code == 200, response.text
    assert response.json()["created"] == []
    assert response.json()["skipped"] == [
        {
            "external_id": "short-conversation",
            "title": "Short (Claude, 2024-03-09)",
            "reason": "too short",
        }
    ]


def test_import_requires_selection_or_all(client: TestClient, headers):
    response = client.post(
        "/api/v1/import/chats",
        headers=headers,
        files=_chat_file(),
    )

    assert response.status_code == 400


def test_import_all_accepts_all_form_flag(client: TestClient, headers):
    response = client.post(
        "/api/v1/import/chats",
        headers=headers,
        files=_chat_file(),
        data={"all": "true"},
    )

    assert response.status_code == 200, response.text
    assert len(response.json()["created"]) == 1


@pytest.mark.parametrize("path", ["/api/v1/import/chats/preview", "/api/v1/import/chats"])
def test_member_without_sources_write_scope_cannot_import_or_preview(
    client: TestClient, headers, path: str
):
    token = client.post(
        "/api/v1/workspaces/default/tokens",
        headers=headers,
        json={"role": "member", "scopes": ["brain:read", "sources:read"]},
    ).json()["principal"]

    response = client.post(
        path,
        headers={"X-Brain-Token": token},
        files=_chat_file(),
    )

    assert response.status_code == 403
    assert "sources:write" in response.json()["detail"]


def test_upload_limit_is_enforced_while_streaming(monkeypatch):
    class ChunkedUpload:
        def __init__(self):
            self.chunks = [b"12345", b"67890", b"should not be read"]
            self.read_count = 0

        async def read(self, _size):
            self.read_count += 1
            return self.chunks.pop(0) if self.chunks else b""

    upload = ChunkedUpload()
    monkeypatch.setattr(brain_main, "MAX_UPLOAD_BYTES", 9)
    with pytest.raises(HTTPException) as error:
        asyncio.run(brain_main.read_chat_export_upload(upload))

    assert error.value.status_code == 413
    assert upload.read_count == 2


def test_openbrain_cli_previews_then_imports_through_testclient(client, capsys):
    export_path = FIXTURES / "claude_export.json"

    def fake_urlopen(request, timeout=30.0):
        response = client.post(
            urlsplit(request.full_url).path,
            headers=dict(request.header_items()),
            content=request.data,
        )

        class FakeResponse:
            def __init__(self, body):
                self.body = body

            def read(self):
                return self.body

            def __enter__(self):
                return self

            def __exit__(self, *_):
                return None

        return FakeResponse(response.content)

    with patch("urllib.request.urlopen", side_effect=fake_urlopen):
        preview_args = openbrain_cli.build_parser().parse_args(
            [
                "import-chats",
                str(export_path),
                "--url",
                "http://testserver",
                "--token",
                "test-token",
            ]
        )
        assert preview_args.func(preview_args) == 0
        assert "Nothing was imported." in capsys.readouterr().out

        import_args = openbrain_cli.build_parser().parse_args(
            [
                "import-chats",
                str(export_path),
                "--select",
                "claude-conversation-1",
                "--url",
                "http://testserver",
                "--token",
                "test-token",
            ]
        )
        assert import_args.func(import_args) == 0
        output = capsys.readouterr().out
        assert "1 source part(s) created" in output
        assert "claude-conversation-1" not in output
