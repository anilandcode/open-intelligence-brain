"""The single bounded egress path for manifest-declared HTTP tools."""

from __future__ import annotations

import ipaddress
import json as json_module
import socket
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


@dataclass(frozen=True)
class RawResponse:
    status_code: int
    headers: dict[str, str]
    content_type: str
    body: bytes


def _resolve(host: str) -> tuple[str, ...]:
    try:
        return tuple(
            dict.fromkeys(
                result[4][0] for result in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
            )
        )
    except OSError:
        return ()


def _validate_destination(
    url: str, allowed_hosts: tuple[str, ...] | set[str] | frozenset[str]
) -> None:
    parsed = urlsplit(url)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.netloc != parsed.hostname
        or parsed.hostname not in allowed_hosts
    ):
        raise EgressRefused("host_not_allowed")
    validate_public_host(parsed.hostname)


def validate_public_host(host: str) -> None:
    addresses = _resolve(host)
    if not addresses:
        raise EgressFailed("host_resolution_failed")
    try:
        if any(
            not ipaddress.ip_address(address.split("%", 1)[0]).is_global for address in addresses
        ):
            raise EgressRefused("host_not_public")
    except ValueError:
        raise EgressRefused("host_not_public") from None


def _request_headers(token: str | None, headers: dict[str, str] | None) -> dict[str, str]:
    request_headers = dict(headers or {})
    if token:
        request_headers["Authorization"] = f"Bearer {token}"
    return request_headers


def send(
    method: str,
    url: str,
    *,
    token: str | None,
    allowed_hosts: tuple[str, ...] | set[str] | frozenset[str],
    params: dict[str, str] | None = None,
    json: dict | None = None,
    content: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> EgressResponse:
    _validate_destination(url, allowed_hosts)
    request_headers = _request_headers(token, headers)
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


def send_raw(
    method: str,
    url: str,
    *,
    token: str | None,
    allowed_hosts: tuple[str, ...] | set[str] | frozenset[str],
    headers: dict[str, str] | None = None,
    content: bytes | None = None,
) -> RawResponse:
    """Send a bounded request and preserve the provider response body and headers."""
    _validate_destination(url, allowed_hosts)
    request_headers = _request_headers(token, headers)
    try:
        with httpx.Client(follow_redirects=False, timeout=TIMEOUT_SECONDS) as client:
            with client.stream(
                method,
                url,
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
                response_headers = {key.lower(): value for key, value in response.headers.items()}
                return RawResponse(
                    status_code=response.status_code,
                    headers=response_headers,
                    content_type=response_headers.get("content-type", "").lower(),
                    body=b"".join(chunks),
                )
    except EgressRefused:
        raise
    except (httpx.ConnectError, httpx.ConnectTimeout):
        raise EgressFailed("connect_failed") from None
    except httpx.TransportError:
        raise EgressUnknown("outcome_unknown") from None
