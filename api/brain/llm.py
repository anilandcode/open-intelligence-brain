"""Optional chat model for claim extraction — any OpenAI-compatible endpoint.

Off by default so a fresh clone and the test suite never dial out. Enabled when
a workspace adds providers (`model_router.py`), when `BRAIN_LLM_BASE_URL` is
configured with `BRAIN_LLM_API_KEY`, or when
`BRAIN_LLM_EXTRACTION_ENABLED=true` points at a loopback endpoint such as the
Oracle VM's LLM proxy sidecar (`http://127.0.0.1:6799/v1`) or local Ollama.
Disabled unconditionally when `BRAIN_STRICT_LOCAL=true`.

A model here only ever *proposes*. Its output lands in the review queue like
any other candidate and cannot reach canonical knowledge without a person.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Sequence
from typing import Any, Protocol

from sqlalchemy.orm import Session

from .config import get_settings
from .model_router import (
    ApiKey,
    ChatRequest,
    Endpoint,
    complete,
    is_loopback_url,
    registry_chain,
)

log = logging.getLogger(__name__)


class ChatModel(Protocol):
    model: str

    def complete_json(self, system: str, user: str) -> Any | None:
        """Return the parsed JSON the model answered with, or None on any failure."""
        ...


_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.MULTILINE)


def parse_json_reply(text: str) -> Any | None:
    """Parse a model reply that should be JSON, tolerating a markdown fence."""
    cleaned = _FENCE.sub("", text.strip()).strip()
    try:
        return json.loads(cleaned)
    except ValueError:
        # Some models wrap the object in prose; take the outermost {...} or [...].
        match = re.search(r"(\{.*\}|\[.*\])", cleaned, re.DOTALL)
        if not match:
            return None
        try:
            return json.loads(match.group(1))
        except ValueError:
            return None


class ChainChat:
    """A JSON-only chat call that falls through a chain of endpoints.

    `model` names whichever endpoint answered last.
    """

    def __init__(self, endpoints: Sequence[Endpoint]) -> None:
        self.endpoints = tuple(endpoints)
        self.model = self.endpoints[0].model

    def complete_json(self, system: str, user: str) -> Any | None:
        reply = complete(self.endpoints, ChatRequest(system, user))
        if reply is None:
            log.warning("no chat model answered, using deterministic extraction")
            return None
        self.model = reply.model
        parsed = parse_json_reply(reply.text)
        if parsed is None:
            log.warning("chat model returned non-JSON content; using deterministic extraction")
        return parsed


class OpenAICompatibleChat(ChainChat):
    """The single `BRAIN_LLM_*` endpoint."""

    def __init__(self, base_url: str, api_key: str, model: str, timeout: float) -> None:
        keys = (ApiKey(None, api_key),) if api_key else ()
        super().__init__([Endpoint(None, "env", base_url.rstrip("/"), model, timeout, keys)])


_UNSET = object()
_override: ChatModel | None | object = _UNSET


def set_chat_model(model: ChatModel | None) -> None:
    """Override the model (tests). ``None`` forces the deterministic path."""
    global _override
    _override = model


def reset_chat_model() -> None:
    global _override
    _override = _UNSET


def get_chat_model(db: Session | None = None, workspace_id: str | None = None) -> ChatModel | None:
    """The chat model for a workspace, or None to stay deterministic."""
    if _override is not _UNSET:
        return _override  # type: ignore[return-value]
    settings = get_settings()
    if settings.strict_local:
        return None
    if db is not None and workspace_id:
        chain = registry_chain(db, workspace_id)
        if chain is not None:
            return ChainChat(chain) if chain else None
    base_url = settings.llm_base_url.strip()
    if not base_url:
        return None
    api_key = settings.llm_api_key.strip()
    if not api_key and not (settings.llm_extraction_enabled and is_loopback_url(base_url)):
        return None
    return OpenAICompatibleChat(base_url, api_key, settings.llm_model, settings.llm_timeout)
