"""Parse ChatGPT and Claude conversation exports into reviewed transcript sources."""

from __future__ import annotations

import io
import json
import re
import zipfile
import zlib
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .schemas import SourceCreate

MAX_UPLOAD_BYTES = 50 * 1024 * 1024
MAX_CONVERSATIONS_JSON_BYTES = 50 * 1024 * 1024
MAX_COMPRESSION_RATIO = 100
_RATIO_EXEMPT_BYTES = 1024 * 1024
MAX_SOURCE_CHARS = 100_000
_READ_CHUNK_BYTES = 64 * 1024


class ImportFormatError(ValueError):
    """An unsupported or invalid chat export."""


@dataclass
class ImportedConversation:
    external_id: str
    title: str
    created_at: datetime | None
    turns: list[tuple[str, str]]


@dataclass
class UnreadableConversation:
    external_id: str | None
    title: str
    reason: str


class _ConversationReadError(ValueError):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


_SIZE_LIMIT_MESSAGE = "conversations.json exceeds the 50 MB uncompressed limit."
_RATIO_LIMIT_MESSAGE = (
    f"conversations.json exceeds the {MAX_COMPRESSION_RATIO}:1 compression ratio limit."
)


def _json_bytes(raw: bytes) -> bytes:
    if len(raw) > MAX_UPLOAD_BYTES:
        raise ImportFormatError("Chat export exceeds the 50 MB upload limit.")

    archive_stream = io.BytesIO(raw)
    if not zipfile.is_zipfile(archive_stream):
        return raw

    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            members = [
                info
                for info in archive.infolist()
                if not info.is_dir()
                and info.filename.rstrip("/").rsplit("/", 1)[-1] == "conversations.json"
            ]
            if not members:
                raise ImportFormatError("ZIP export does not contain conversations.json.")
            if len(members) != 1:
                raise ImportFormatError("ZIP export contains multiple conversations.json files.")

            member = members[0]
            if member.flag_bits & 0x1:
                raise ImportFormatError("Encrypted ZIP members are not supported.")
            if member.file_size > MAX_CONVERSATIONS_JSON_BYTES:
                raise ImportFormatError(_SIZE_LIMIT_MESSAGE)
            ratio_limit = max(member.compress_size * MAX_COMPRESSION_RATIO, _RATIO_EXEMPT_BYTES)
            if member.file_size > ratio_limit:
                raise ImportFormatError(_RATIO_LIMIT_MESSAGE)

            content = bytearray()
            with archive.open(member) as source:
                while chunk := source.read(_READ_CHUNK_BYTES):
                    size = len(content) + len(chunk)
                    if size > MAX_CONVERSATIONS_JSON_BYTES:
                        raise ImportFormatError(_SIZE_LIMIT_MESSAGE)
                    if size > ratio_limit:
                        raise ImportFormatError(_RATIO_LIMIT_MESSAGE)
                    content.extend(chunk)
            return bytes(content)
    except ImportFormatError:
        raise
    except (
        OSError,
        RuntimeError,
        NotImplementedError,
        EOFError,
        zipfile.BadZipFile,
        zipfile.LargeZipFile,
        zlib.error,
    ) as exc:
        raise ImportFormatError("ZIP chat export is invalid or corrupted.") from exc


def _created_at(value: Any) -> datetime | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            return datetime.fromtimestamp(value, UTC)
        except (OverflowError, OSError, ValueError):
            return None
    if isinstance(value, str) and value:
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
        return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed
    return None


def _conversation_id(value: Any) -> str:
    if isinstance(value, str) and value.strip():
        return value
    raise _ConversationReadError("missing conversation id")


def _chatgpt_turns(item: dict[str, Any]) -> list[tuple[str, str]]:
    mapping = item.get("mapping")
    if not isinstance(mapping, dict):
        raise _ConversationReadError("unreadable message mapping")

    current = item.get("current_node")
    if current is None and mapping:
        raise _ConversationReadError("unreadable message branch")
    path: list[dict[str, Any]] = []
    seen: set[str] = set()
    while current is not None:
        if not isinstance(current, str) or current not in mapping or current in seen:
            raise _ConversationReadError("unreadable message branch")
        seen.add(current)
        node = mapping[current]
        if not isinstance(node, dict):
            raise _ConversationReadError("unreadable message mapping")
        path.append(node)
        parent = node.get("parent")
        if parent is not None and not isinstance(parent, str):
            raise _ConversationReadError("unreadable message branch")
        current = parent

    turns: list[tuple[str, str]] = []
    for node in reversed(path):
        message = node.get("message")
        if not isinstance(message, dict):
            continue
        author = message.get("author")
        role = author.get("role") if isinstance(author, dict) else None
        if not isinstance(role, str) or role not in {"user", "assistant"}:
            continue
        content = message.get("content")
        if not isinstance(content, dict) or content.get("content_type") != "text":
            continue
        metadata = message.get("metadata")
        if isinstance(metadata, dict) and metadata.get("is_visually_hidden_from_conversation"):
            continue
        parts = content.get("parts")
        if not isinstance(parts, list):
            continue
        text = "\n".join(part for part in parts if isinstance(part, str))
        if text.strip():
            turns.append((role, text))
    return turns


def _claude_turns(item: dict[str, Any]) -> list[tuple[str, str]]:
    messages = item.get("chat_messages")
    if not isinstance(messages, list):
        raise _ConversationReadError("unreadable message list")

    turns: list[tuple[str, str]] = []
    for message in messages:
        if not isinstance(message, dict):
            continue
        sender = message.get("sender")
        role = (
            {"human": "user", "assistant": "assistant"}.get(sender)
            if isinstance(sender, str)
            else None
        )
        if role is None:
            continue
        content = message.get("content")
        blocks = (
            [
                block.get("text")
                for block in content
                if isinstance(block, dict) and block.get("type") == "text"
            ]
            if isinstance(content, list)
            else []
        )
        text_blocks = [block for block in blocks if isinstance(block, str)]
        block_text = "\n".join(text_blocks)
        text = block_text if block_text.strip() else message.get("text", "")
        if isinstance(text, str) and text.strip():
            turns.append((role, text))
    return turns


def _unreadable_conversation(item: Any, provider: str, reason: str) -> UnreadableConversation:
    if not isinstance(item, dict):
        return UnreadableConversation(None, "", reason)

    if provider == "chatgpt":
        external_id = item.get("id") or item.get("conversation_id")
        title = item.get("title")
    else:
        external_id = item.get("uuid")
        title = item.get("name")
    if not isinstance(external_id, str) or not external_id.strip():
        external_id = None
    if not isinstance(title, str):
        title = ""
    else:
        title = re.sub(r"\s+", " ", "".join(ch for ch in title if ch.isprintable())).strip()
    return UnreadableConversation(external_id, title[:240], reason)


def read_export(
    raw: bytes,
) -> tuple[str, list[ImportedConversation], list[UnreadableConversation]]:
    """Read a supported export and report unreadable conversations without content."""
    if not isinstance(raw, bytes):
        raise TypeError("Chat export must be bytes.")
    encoded = _json_bytes(raw)
    try:
        items = json.loads(encoded.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise ImportFormatError("Chat export must contain valid UTF-8 JSON.") from exc
    if not isinstance(items, list):
        raise ImportFormatError("Chat export must be a list of conversations.")

    chatgpt = any(isinstance(item, dict) and "mapping" in item for item in items)
    claude = any(isinstance(item, dict) and "chat_messages" in item for item in items)
    if chatgpt and claude:
        raise ImportFormatError("Chat export mixes unsupported conversation formats.")
    if not chatgpt and not claude:
        raise ImportFormatError("Unrecognized chat export; expected ChatGPT or Claude data.")

    provider = "chatgpt" if chatgpt else "claude"
    parsed: list[ImportedConversation] = []
    unreadable: list[UnreadableConversation] = []
    for item in items:
        if not isinstance(item, dict):
            unreadable.append(_unreadable_conversation(item, provider, "unreadable conversation"))
            continue
        try:
            if provider == "chatgpt":
                external_id = _conversation_id(item.get("id") or item.get("conversation_id"))
                title = item.get("title")
                created = _created_at(item.get("create_time"))
                turns = _chatgpt_turns(item)
            else:
                external_id = _conversation_id(item.get("uuid"))
                title = item.get("name")
                created = _created_at(item.get("created_at"))
                turns = _claude_turns(item)
        except _ConversationReadError as exc:
            unreadable.append(_unreadable_conversation(item, provider, exc.reason))
            continue
        parsed.append(
            ImportedConversation(
                external_id=external_id,
                title=title if isinstance(title, str) else "",
                created_at=created,
                turns=turns,
            )
        )
    return provider, parsed, unreadable


def _bounded_turn_lines(label: str, text: str) -> list[str]:
    line = f"{label}: {text}"
    if len(line) <= MAX_SOURCE_CHARS:
        return [line]

    capacity = MAX_SOURCE_CHARS - len(label) - 2
    pieces: list[str] = []
    current = ""
    for word in text.split(" "):
        if len(word) > capacity:
            if current:
                pieces.append(current)
                current = ""
            pieces.extend(word[index : index + capacity] for index in range(0, len(word), capacity))
            continue
        candidate = f"{current} {word}".strip()
        if current and len(candidate) > capacity:
            pieces.append(current)
            current = word
        else:
            current = candidate
    if current:
        pieces.append(current)
    return [f"{label}: {piece}" for piece in pieces]


def _content_parts(lines: list[str]) -> list[str]:
    parts: list[str] = []
    current: list[str] = []
    current_size = 0
    for line in lines:
        added_size = len(line) + (1 if current else 0)
        if current and current_size + added_size > MAX_SOURCE_CHARS:
            parts.append("\n".join(current))
            current = []
            current_size = 0
            added_size = len(line)
        current.append(line)
        current_size += added_size
    if current:
        parts.append("\n".join(current))
    while len(parts) > 1 and len(parts[-1]) < 20:
        previous_lines = parts[-2].split("\n")
        line = previous_lines[-1]
        combined = f"{line}\n{parts[-1]}"
        if len(combined) <= MAX_SOURCE_CHARS:
            previous_lines.pop()
            if previous_lines:
                parts[-2] = "\n".join(previous_lines)
                parts[-1] = combined
            else:
                parts[-2] = combined
                parts.pop()
            continue

        label, separator, text = line.partition(": ")
        if not separator or not text:
            raise ValueError("Transcript parts must have a speaker label.")
        required = max(1, 20 - len(parts[-1]) - len(label) - 3)
        split_at = max(1, len(text) - required)
        boundary = text.rfind(" ", 0, split_at + 1)
        if boundary > 0:
            split_at = boundary
        left, right = text[:split_at].rstrip(), text[split_at:].lstrip()
        if not left or not right:
            split_at = max(1, len(text) - required)
            left, right = text[:split_at], text[split_at:]
        moved_part = f"{label}: {right}\n{parts[-1]}"
        if len(moved_part) > MAX_SOURCE_CHARS:
            split_at = max(1, len(text) - required)
            left, right = text[:split_at], text[split_at:]
            moved_part = f"{label}: {right}\n{parts[-1]}"
        previous_lines[-1] = f"{label}: {left}"
        parts[-2] = "\n".join(previous_lines)
        parts[-1] = moved_part
    return parts


def conversation_title(conv: ImportedConversation, provider: str) -> str:
    provider_name = {"chatgpt": "ChatGPT", "claude": "Claude"}.get(provider.lower())
    if provider_name is None:
        raise ValueError("Unsupported chat provider.")
    date = (
        conv.created_at.date().isoformat()
        if conv.created_at
        else datetime.now(UTC).date().isoformat()
    )
    conversation_name = re.sub(
        r"\s+", " ", "".join(character for character in conv.title if character.isprintable())
    ).strip()
    title = (
        f"{conversation_name} ({provider_name}, {date})"
        if conversation_name
        else f"{provider_name} conversation {date}"
    )
    return title[:240]


def conversation_sources(
    conv: ImportedConversation,
    provider: str,
    include_assistant: bool = False,
    sensitivity: str = "private",
) -> list[SourceCreate]:
    """Convert a conversation to transcript sources, retaining speaker attribution."""
    from .schemas import SourceCreate

    provider_name = {"chatgpt": "ChatGPT", "claude": "Claude"}.get(provider.lower())
    if provider_name is None:
        raise ValueError("Unsupported chat provider.")
    title = conversation_title(conv, provider)

    lines: list[str] = []
    selected_characters = 0
    for role, raw_text in conv.turns:
        text = re.sub(r"\s+", " ", raw_text).strip()
        if not text:
            continue
        if role == "user":
            speaker = "Me"
        elif role == "assistant" and include_assistant:
            speaker = provider_name
        else:
            continue
        selected_characters += len(text)
        lines.extend(_bounded_turn_lines(speaker, text))

    if selected_characters < 20:
        return []

    parts = _content_parts(lines)
    result = []
    for index, part in enumerate(parts, start=1):
        part_title = title
        if len(parts) > 1:
            suffix = f" (part {index})"
            part_title = f"{title[: 240 - len(suffix)]}{suffix}"
        result.append(
            SourceCreate(
                title=part_title,
                kind="transcript",
                sensitivity=sensitivity,
                content=part,
            )
        )
    return result
