"""The single bounded egress path for manifest-declared HTTP tools."""

from __future__ import annotations

import json as json_module
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx

MAX_RESPONSE_BYTES = 5 * 1024 * 1024
TIMEOUT_SECONDS = 20.0


class EgressRefused(RuntimeError):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class EgressFailed(RuntimeError):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class EgressUnknown(RuntimeError):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class EgressResponse:
    status_code: int
    json_or_none: dict | list | None
    text_truncated: bool = False


def send(
    method: str,
    url: str,
    *,
    token: str,
    allowed_hosts: tuple[str, ...] | set[str] | frozenset[str],
    params: dict[str, str] | None = None,
    json: dict | None = None,
    content: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> EgressResponse:
    parsed = urlsplit(url)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.netloc != parsed.hostname
        or parsed.hostname not in allowed_hosts
    ):
        raise EgressRefused("host_not_allowed")
    request_headers = {"Authorization": f"Bearer {token}", **(headers or {})}
    try:
        with httpx.Client(follow_redirects=False, timeout=TIMEOUT_SECONDS) as client:
            with client.stream(
                method,
                url,
                params=params,
                json=json,
                content=content,
                headers=request_headers,
            ) as response:
                chunks: list[bytes] = []
                length = 0
                for chunk in response.iter_bytes():
                    length += len(chunk)
                    if length > MAX_RESPONSE_BYTES:
                        raise EgressRefused("response_too_large")
                    chunks.append(chunk)
                raw = b"".join(chunks)
                try:
                    payload = json_module.loads(raw) if raw else None
                except (ValueError, UnicodeDecodeError):
                    payload = None
                if not isinstance(payload, (dict, list)):
                    payload = None
                return EgressResponse(response.status_code, payload, False)
    except EgressRefused:
        raise
    except (httpx.ConnectError, httpx.ConnectTimeout):
        raise EgressFailed("connect_failed") from None
    except httpx.TransportError:
        raise EgressUnknown("outcome_unknown") from None
