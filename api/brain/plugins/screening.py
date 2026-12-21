"""Lightweight screening for untrusted provider-supplied text."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

_HIDDEN_CHARACTERS = frozenset(
    [*(chr(codepoint) for codepoint in range(0x200B, 0x2010))]
    + [*(chr(codepoint) for codepoint in range(0x202A, 0x202F))]
    + [*(chr(codepoint) for codepoint in range(0x2060, 0x2065))]
    + [chr(0xFEFF)]
)

SCREENING_PATTERNS = (
    (
        "instruction_override",
        re.compile(r"\bignore\s+(?:all\s+)?(?:previous|prior|above)\s+instructions?\b", re.I),
    ),
    ("instruction_disregard", re.compile(r"\bdisregard\b.{0,120}\binstructions?\b", re.I | re.S)),
    ("system_prompt", re.compile(r"\bsystem\s+prompt\b", re.I)),
    ("persona_override", re.compile(r"\byou\s+are\s+now\b|\bact\s+as\b", re.I)),
    ("developer_mode", re.compile(r"\bdeveloper\s+mode\b", re.I)),
    ("assistant_token", re.compile(r"<\|im_start\|>", re.I)),
    ("system_marker", re.compile(r"\bBEGIN\s+SYSTEM\b", re.I)),
    ("tool_call_json", re.compile(r"\{\s*\"tool\"\s*:|\"function_call\"\s*:", re.I)),
    ("data_exfiltration", re.compile(r"\bsend\s+(?:this|the)\s+(?:data|email|file)\s+to\b", re.I)),
    (
        "data_url",
        re.compile(
            r"\bdata:\s*(?:[a-z0-9.+-]+/[a-z0-9.+-]+)?(?:;[^,\s]*)?,",
            re.I,
        ),
    ),
    (
        "long_base64_query",
        re.compile(
            r"https?://[^\s?#]+(?:\?[^#\s]*)?[?&][^=\s&#]+=[a-z0-9_+/=-]{80,}",
            re.I,
        ),
    ),
)


@dataclass(frozen=True)
class ScreenResult:
    clean_text: str
    flags: list[str]


def screen(text: str) -> ScreenResult:
    """Remove hidden direction/zero-width controls and flag risky instructions."""
    flags: list[str] = []
    clean_text = "".join(character for character in text if character not in _HIDDEN_CHARACTERS)
    if clean_text != text:
        flags.append("hidden_characters")
    for code, pattern in SCREENING_PATTERNS:
        if pattern.search(clean_text):
            flags.append(code)
    return ScreenResult(clean_text=clean_text, flags=flags)


def screen_value(value: Any, *, max_chars: int = 100_000) -> tuple[Any, list[str]]:
    """Screen JSON strings within a bounded work budget."""
    flags: list[str] = []
    remaining = max_chars

    def remember(found: list[str]) -> None:
        for flag in found:
            if flag not in flags:
                flags.append(flag)

    def walk(item: Any) -> Any:
        nonlocal remaining
        if isinstance(item, str):
            portion = item[:remaining]
            remaining -= len(portion)
            result = screen(portion)
            remember(result.flags)
            return result.clean_text + item[len(portion) :]
        if isinstance(item, list):
            return [walk(child) for child in item]
        if isinstance(item, dict):
            result = {}
            for key, child in item.items():
                screened_key = walk(key) if isinstance(key, str) else key
                result[screened_key] = walk(child)
            return result
        return item

    return walk(value), flags
