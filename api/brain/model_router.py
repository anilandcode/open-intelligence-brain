"""Model endpoints and the fallback chain across them.

A workspace's enabled providers, in `position` order, are its chain; a workspace
with none uses the single `BRAIN_LLM_*` endpoint. Each call walks the chain:

- a provider's keys are a pool: rate, billing and auth failures (429, 402,
  401, 403) rest that key and try the next one;
- anything else (timeout, 5xx, unknown model, unreadable reply) moves to the
  next provider.

Cooldowns are per process. A new way of reaching a model is a new entry in
`ADAPTERS`, stored on the provider as `kind`. Kinds in `LOCAL_AGENT_KINDS`
(`local_agents.py`) run a coding agent on this machine instead of calling a
URL; they cost the workspace nothing, so they go first in a new chain.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC
from email.utils import parsedate_to_datetime
from math import isfinite
from urllib.parse import urlsplit
from weakref import ReferenceType, ref

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import get_settings
from .model_metering import record_attempt
from .plugins import egress, vault
from .plugins.models import ModelProvider, ModelProviderKey

log = logging.getLogger(__name__)

LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}
KEY_COOLDOWNS = {401: 300.0, 402: 3600.0, 403: 300.0, 429: 60.0}
AGENT_KEY_COOLDOWNS = {
    "agent_not_signed_in": KEY_COOLDOWNS[401],
    "agent_usage_limit": KEY_COOLDOWNS[429],
}
PROVIDER_COOLDOWN = 60.0
DEFAULT_TIMEOUT = 30.0
MAX_COOLDOWN = 3600.0
ANTHROPIC_VERSION = "2026-10-21"
ANTHROPIC_MAX_TOKENS = 8192


@dataclass(frozen=True)
class ApiKey:
    id: str | None
    value: str = field(repr=False)


@dataclass(frozen=True)
class Endpoint:
    """One link of the chain. `id` is None for the `BRAIN_LLM_*` endpoint."""

    id: str | None
    name: str
    base_url: str
    model: str
    timeout: float
    keys: tuple[ApiKey, ...] = ()
    kind: str = "openai_chat"
    public_only: bool = False
    workspace_id: str | None = None
    registry_session: ReferenceType[Session] | None = field(default=None, repr=False, compare=False)


@dataclass(frozen=True)
class ChatRequest:
    system: str
    user: str
    temperature: float = 0.0
    json_mode: bool = False


@dataclass(frozen=True)
class Completion:
    text: str
    endpoint_id: str | None
    endpoint_name: str
    model: str
    input_tokens: int | None = None
    output_tokens: int | None = None


class EndpointError(Exception):
    """A failed attempt. `status` is None when there was no HTTP status."""

    def __init__(self, code: str, status: int | None = None, retry_after: float | None = None):
        super().__init__(code)
        self.code = code
        self.status = status
        self.retry_after = retry_after


Adapter = Callable[[Endpoint, str, ChatRequest], Completion]


def _retry_after(response: httpx.Response) -> float | None:
    value = response.headers.get("retry-after")
    if value is None:
        return None
    try:
        seconds = float(value)
    except ValueError:
        try:
            until = parsedate_to_datetime(value)
            if until.tzinfo is None:
                until = until.replace(tzinfo=UTC)
            seconds = until.timestamp() - time.time()
        except (ValueError, OverflowError, OSError):
            return None
    return seconds if isfinite(seconds) and seconds > 0 else None


def auth_headers(kind: str, api_key: str) -> dict[str, str]:
    """The headers that carry `api_key` in a wire format."""
    if kind == "anthropic_messages":
        headers = {"anthropic-version": ANTHROPIC_VERSION}
        if api_key:
            headers["x-api-key"] = api_key
        return headers
    return {"Authorization": f"Bearer {api_key}"} if api_key else {}


def _without_field(payload: dict, path: str) -> dict:
    name, dot, tail = path.partition(".")
    if name not in payload:
        return payload
    if dot:
        parent = payload[name]
        if not isinstance(parent, dict):
            return payload
        updated = _without_field(parent, tail)
        if updated is parent:
            return payload
        if updated:
            return {**payload, name: updated}
    return {key: value for key, value in payload.items() if key != name}


def _post(
    endpoint: Endpoint,
    path: str,
    api_key: str,
    payload: dict,
    droppable: tuple[str, ...] = (),
) -> dict:
    """POST to the endpoint. A `droppable` field named in a 400 is left out and retried."""
    url = f"{endpoint.base_url.rstrip('/')}{path}"
    if endpoint.public_only:
        try:
            egress.validate_public_host(urlsplit(url).hostname or "")
        except (egress.EgressRefused, egress.EgressFailed) as exc:
            raise EndpointError(exc.code) from None
    headers = auth_headers(endpoint.kind, api_key)
    remaining = list(droppable)
    try:
        while True:
            response = httpx.post(url, headers=headers, json=payload, timeout=endpoint.timeout)
            if response.status_code != 400:
                break
            for name in remaining:
                if name not in response.text:
                    continue
                updated = _without_field(payload, name)
                if updated is not payload:
                    remaining.remove(name)
                    payload = updated
                    break
            else:
                break
    except (httpx.HTTPError, httpx.InvalidURL) as exc:
        raise EndpointError(type(exc).__name__) from None
    if response.status_code >= 300:
        raise EndpointError(
            f"http_{response.status_code}", response.status_code, _retry_after(response)
        )
    try:
        body = response.json()
    except ValueError:
        raise EndpointError("unreadable_reply", 200) from None
    if not isinstance(body, dict):
        raise EndpointError("unreadable_reply", 200)
    return body


def _completion(
    endpoint: Endpoint, text: str, body: dict, input_key: str, output_key: str
) -> Completion:
    usage = body.get("usage") if isinstance(body.get("usage"), dict) else {}
    return Completion(
        text=text,
        endpoint_id=endpoint.id,
        endpoint_name=endpoint.name,
        model=endpoint.model,
        input_tokens=usage.get(input_key),
        output_tokens=usage.get(output_key),
    )


def _messages(request: ChatRequest) -> list[dict[str, str]]:
    return [
        {"role": "system", "content": request.system},
        {"role": "user", "content": request.user},
    ]


def openai_chat(endpoint: Endpoint, api_key: str, request: ChatRequest) -> Completion:
    """`POST {base}/chat/completions`."""
    payload: dict = {
        "model": endpoint.model,
        "temperature": request.temperature,
        "messages": _messages(request),
    }
    if request.json_mode:
        payload["response_format"] = {"type": "json_object"}
    body = _post(
        endpoint, "/chat/completions", api_key, payload, ("response_format", "temperature")
    )
    try:
        text = body["choices"][0]["message"]["content"] or ""
    except (KeyError, IndexError, TypeError):
        raise EndpointError("unreadable_reply", 200) from None
    return _completion(endpoint, text, body, "prompt_tokens", "completion_tokens")


def openai_responses(endpoint: Endpoint, api_key: str, request: ChatRequest) -> Completion:
    """`POST {base}/responses`, asking the provider not to store the exchange."""
    payload: dict = {
        "model": endpoint.model,
        "temperature": request.temperature,
        # JSON mode looks for the word "JSON" in `input`, not in `instructions`.
        "input": _messages(request),
        "store": False,
    }
    if request.json_mode:
        payload["text"] = {"format": {"type": "json_object"}}
    body = _post(endpoint, "/responses", api_key, payload, ("text.format", "temperature"))
    try:
        text = "".join(
            part["text"]
            for item in body["output"]
            if item.get("type") == "message"
            for part in item["content"]
            if part.get("type") == "output_text"
        )
    except (KeyError, TypeError, AttributeError):
        raise EndpointError("unreadable_reply", 200) from None
    # A failed or refused response is a 200 with no text.
    if not text:
        raise EndpointError("no_text_in_reply", 200)
    return _completion(endpoint, text, body, "input_tokens", "output_tokens")


def anthropic_messages(endpoint: Endpoint, api_key: str, request: ChatRequest) -> Completion:
    """`POST {base}/messages`. This API version takes no temperature."""
    system = request.system
    if request.json_mode:
        # JSON mode needs a schema here, so it is asked for in words.
        system = f"{system}\n\nReply with a single JSON object and nothing else."
    payload = {
        "model": endpoint.model,
        "max_tokens": ANTHROPIC_MAX_TOKENS,
        "system": system,
        "messages": [{"role": "user", "content": request.user}],
    }
    body = _post(endpoint, "/messages", api_key, payload)
    try:
        text = "".join(part["text"] for part in body["content"] if part.get("type") == "text")
    except (KeyError, TypeError, AttributeError):
        raise EndpointError("unreadable_reply", 200) from None
    if not text:
        raise EndpointError("no_text_in_reply", 200)
    return _completion(endpoint, text, body, "input_tokens", "output_tokens")


ADAPTERS: dict[str, Adapter] = {
    "openai_chat": openai_chat,
    "openai_responses": openai_responses,
    "anthropic_messages": anthropic_messages,
}


# Kinds that run a program on this machine; filled in by `local_agents`.
LOCAL_AGENT_KINDS: set[str] = set()
BRIDGE_KINDS: set[str] = set()


def is_local_agent(kind: str) -> bool:
    return kind in LOCAL_AGENT_KINDS


def is_bridge_kind(kind: str) -> bool:
    return kind in BRIDGE_KINDS


def is_zero_cost_kind(kind: str) -> bool:
    return is_local_agent(kind) or is_bridge_kind(kind)


def is_zero_cost(endpoint: Endpoint) -> bool:
    """A link that spends the user's own plan rather than a workspace key."""
    return is_zero_cost_kind(endpoint.kind)


_resting: dict[str, float] = {}


def cooldown_seconds(item_id: str | None) -> int:
    """How much longer a key or provider is resting, or 0."""
    remaining = _resting.get(item_id or "", 0.0) - time.monotonic()
    return int(remaining) + 1 if remaining > 0 else 0


def rest(item_id: str | None, seconds: float) -> None:
    if item_id:
        _resting[item_id] = time.monotonic() + min(seconds, MAX_COOLDOWN)


def wake(*item_ids: str | None) -> None:
    for item_id in item_ids:
        _resting.pop(item_id or "", None)


def complete(endpoints: Sequence[Endpoint], request: ChatRequest) -> Completion | None:
    """The first answer from the chain, or None when every link failed."""
    # A provider that just failed goes last rather than being dropped, so a
    # one-link chain still gets tried.
    for index, endpoint in enumerate(
        sorted(endpoints, key=lambda item: cooldown_seconds(item.id) > 0)
    ):
        adapter = ADAPTERS.get(endpoint.kind)
        if adapter is None:
            log.warning("model provider %s has unknown kind %s", endpoint.name, endpoint.kind)
            continue
        keys = [key for key in endpoint.keys if not cooldown_seconds(key.id)]
        if endpoint.keys and not keys:
            log.warning("model provider %s: every key is cooling down", endpoint.name)
            continue
        for key in keys or [ApiKey(None, "")]:
            result = None
            error_code = None
            try:
                result = adapter(endpoint, key.value, request)
            except EndpointError as exc:
                error_code = exc.code
                log.warning("model provider %s failed: %s", endpoint.name, exc.code)
                if exc.status in KEY_COOLDOWNS:
                    rest(key.id or endpoint.id, exc.retry_after or KEY_COOLDOWNS[exc.status])
                    continue
                if key.id and is_local_agent(endpoint.kind) and exc.code in AGENT_KEY_COOLDOWNS:
                    rest(key.id, AGENT_KEY_COOLDOWNS[exc.code])
                    continue
                if exc.status is None or exc.status >= 500 or exc.status == 408:
                    delay = exc.retry_after if exc.status == 503 else None
                    rest(endpoint.id, delay or PROVIDER_COOLDOWN)
                break
            except Exception as exc:  # noqa: BLE001 — a model call never fails capture
                error_code = "adapter_error"
                log.warning("model provider %s failed: %s", endpoint.name, type(exc).__name__)
                break
            finally:
                record_attempt(endpoint, fallback=index > 0, result=result, error_code=error_code)
            wake(endpoint.id, key.id)
            return result
    return None


def is_loopback_url(url: str) -> bool:
    return (urlsplit(url).hostname or "").lower() in LOOPBACK_HOSTS


def hosted() -> bool:
    """A hosted Brain may only call public HTTPS endpoints that a workspace adds."""
    settings = get_settings()
    return settings.is_public_deployment or settings.env.lower() == "production"


def check_base_url(url: str) -> str:
    """The normalised base URL, or ValueError with a stable code."""
    url = url.strip().rstrip("/")
    parsed = urlsplit(url)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("invalid_base_url")
    parsed.port  # noqa: B018 — raises ValueError on a bad port
    if hosted():
        if parsed.scheme != "https":
            raise ValueError("https_required")
        try:
            egress.validate_public_host(parsed.hostname)
        except (egress.EgressRefused, egress.EgressFailed) as exc:
            raise ValueError(exc.code) from None
    elif parsed.scheme == "http" and not is_loopback_url(url):
        raise ValueError("https_required")
    return url


def open_key(row: ModelProviderKey) -> str:
    return vault.open_secret(
        row.secret_ciphertext,
        row.secret_nonce,
        record_id=row.id,
        workspace_id=row.workspace_id,
        wrapped_dek=row.secret_wrapped_dek,
        kek_id=row.secret_kek_id,
        format=row.secret_format,
    )


def provider_keys(db: Session, provider: ModelProvider) -> list[ModelProviderKey]:
    return list(
        db.scalars(
            select(ModelProviderKey)
            .where(
                ModelProviderKey.workspace_id == provider.workspace_id,
                ModelProviderKey.provider_id == provider.id,
            )
            .order_by(ModelProviderKey.position, ModelProviderKey.id)
        )
    )


def workspace_providers(db: Session, workspace_id: str) -> list[ModelProvider]:
    return list(
        db.scalars(
            select(ModelProvider)
            .where(ModelProvider.workspace_id == workspace_id)
            .order_by(ModelProvider.position, ModelProvider.created_at, ModelProvider.id)
        )
    )


def provider_endpoint(db: Session, provider: ModelProvider) -> Endpoint | None:
    """The provider as a chain link, or None when it has no way to authenticate."""
    if is_bridge_kind(provider.kind):
        return Endpoint(
            id=provider.id,
            name=provider.name,
            base_url=provider.base_url,
            model=provider.model,
            timeout=provider.timeout,
            kind=provider.kind,
            workspace_id=provider.workspace_id,
            registry_session=ref(db),
        )
    agent = is_local_agent(provider.kind)
    if agent and hosted():
        return None
    rows = provider_keys(db, provider)
    keys: list[ApiKey] = []
    for row in rows:
        try:
            keys.append(ApiKey(row.id, open_key(row)))
        except (vault.CredentialUnavailable, vault.VaultUnavailable):
            log.warning("model provider %s: a stored key could not be read", provider.name)
    if not keys and (rows or not (agent or is_loopback_url(provider.base_url))):
        return None
    public_only = hosted()
    if public_only and not provider.base_url.startswith("https://"):
        return None
    return Endpoint(
        id=provider.id,
        name=provider.name,
        base_url=provider.base_url,
        model=provider.model,
        timeout=provider.timeout,
        keys=tuple(keys),
        kind=provider.kind,
        public_only=public_only,
        workspace_id=provider.workspace_id,
        registry_session=ref(db),
    )


def registry_chain(db: Session, workspace_id: str) -> list[Endpoint] | None:
    """The workspace's own chain, or None when it has no enabled provider.

    An empty list means providers are configured but none is usable; the
    `BRAIN_LLM_*` endpoint is not substituted, so text only goes where the
    workspace said it may.
    """
    providers = [p for p in workspace_providers(db, workspace_id) if p.enabled]
    if not providers:
        return None
    endpoints = [provider_endpoint(db, provider) for provider in providers]
    return [endpoint for endpoint in endpoints if endpoint is not None]


# Register adapters that use this module.
from . import laptop_bridge, local_agents  # noqa: E402, F401
