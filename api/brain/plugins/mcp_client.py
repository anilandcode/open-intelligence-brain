"""Bounded Streamable HTTP JSON-RPC client routed through declared-host egress."""

from __future__ import annotations

import json
from typing import Any

from . import egress

PROTOCOL_VERSION = "2025-06-18"
MAX_PAGES = 10
MAX_TOOLS = 500
MAX_TEXT_CHARS = 20_000
MAX_RESULT_BYTES = 100 * 1024
_ACCEPT = "application/json, text/event-stream"


class McpError(RuntimeError):
    def __init__(
        self,
        code: str,
        message: str = "",
        *,
        status_code: int | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(code)
        self.code = str(code)[:200]
        self.message = message[:200]
        self.status_code = status_code
        self.headers = headers or {}


class McpClient:
    def __init__(
        self,
        url: str,
        *,
        token: str | None,
        allowed_hosts: tuple[str, ...] | set[str] | frozenset[str],
    ) -> None:
        self.url = url
        self.token = token
        self.allowed_hosts = allowed_hosts
        self.session_id = ""
        self._next_id = 0
        self.initialized = False

    def _headers(self, *, initialized: bool = True) -> dict[str, str]:
        headers = {
            "Accept": _ACCEPT,
            "Content-Type": "application/json",
        }
        if initialized:
            headers["MCP-Protocol-Version"] = PROTOCOL_VERSION
        if self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
        return headers

    def _send(self, body: dict, *, initialized: bool = True) -> egress.RawResponse:
        return egress.send_raw(
            "POST",
            self.url,
            token=self.token,
            allowed_hosts=self.allowed_hosts,
            headers=self._headers(initialized=initialized),
            content=json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode(),
        )

    @staticmethod
    def _check_status(response: egress.RawResponse) -> None:
        if response.status_code == 401:
            raise McpError(
                "unauthorized",
                status_code=response.status_code,
                headers=response.headers,
            )
        if response.status_code < 200 or response.status_code >= 300:
            raise McpError(
                f"http_{response.status_code}",
                status_code=response.status_code,
                headers=response.headers,
            )

    def _parse(self, response: egress.RawResponse, expected_id: int) -> dict[str, Any]:
        self._check_status(response)
        if "text/event-stream" in response.content_type:
            messages: list[dict[str, Any]] = []
            data_lines: list[str] = []
            for line in response.body.decode("utf-8", errors="replace").splitlines() + [""]:
                if line.startswith("data:"):
                    data_lines.append(line[5:].lstrip())
                elif not line and data_lines:
                    try:
                        message = json.loads("\n".join(data_lines))
                    except ValueError:
                        data_lines = []
                        continue
                    data_lines = []
                    if isinstance(message, dict) and message.get("id") == expected_id:
                        messages.append(message)
                        break
            if not messages:
                raise McpError("response_id_not_found")
            message = messages[0]
        elif "application/json" in response.content_type:
            try:
                message = json.loads(response.body)
            except (ValueError, UnicodeDecodeError):
                raise McpError("invalid_response", status_code=response.status_code) from None
            if not isinstance(message, dict) or message.get("id") != expected_id:
                raise McpError("response_id_not_found", status_code=response.status_code)
        else:
            raise McpError("unsupported_content_type", status_code=response.status_code)
        if message.get("jsonrpc") != "2.0":
            raise McpError("invalid_response", status_code=response.status_code)
        error = message.get("error")
        if isinstance(error, dict):
            code = error.get("code", "rpc_error")
            text = str(error.get("message", ""))
            raise McpError(str(code), text, status_code=response.status_code)
        result = message.get("result")
        if not isinstance(result, dict):
            raise McpError("invalid_response", status_code=response.status_code)
        return result

    def _request(self, method: str, params: dict | None = None) -> dict[str, Any]:
        self._next_id += 1
        request_id = self._next_id
        body: dict[str, Any] = {"jsonrpc": "2.0", "id": request_id, "method": method}
        if params is not None:
            body["params"] = params
        response = self._send(body, initialized=self.initialized)
        if not self.initialized:
            self.session_id = response.headers.get("mcp-session-id", "")
        return self._parse(response, request_id)

    def _notification(self, method: str) -> None:
        body = {"jsonrpc": "2.0", "method": method}
        response = self._send(body)
        self._check_status(response)

    def initialize(self) -> None:
        self._request(
            "initialize",
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "open-brain", "version": "1.0.0"},
            },
        )
        self.initialized = True
        self._notification("notifications/initialized")

    def list_tools(self) -> list[dict[str, Any]]:
        if not self.initialized:
            self.initialize()
        tools: list[dict[str, Any]] = []
        cursor: str | None = None
        for page in range(MAX_PAGES):
            params = {"cursor": cursor} if cursor else {}
            result = self._request("tools/list", params)
            items = result.get("tools")
            if not isinstance(items, list):
                raise McpError("invalid_tool_list")
            tools.extend(item for item in items if isinstance(item, dict))
            if len(tools) > MAX_TOOLS:
                raise McpError("tool_list_limit")
            next_cursor = result.get("nextCursor")
            if not isinstance(next_cursor, str) or not next_cursor:
                return tools
            if page == MAX_PAGES - 1:
                raise McpError("tool_list_limit")
            cursor = next_cursor
        raise McpError("tool_list_limit")

    def call_tool(self, name: str, arguments: dict) -> dict[str, Any]:
        if not self.initialized:
            self.initialize()
        result = self._request("tools/call", {"name": name, "arguments": arguments})
        return trim_result(result)

    def close(self) -> None:
        if not self.session_id:
            return
        try:
            egress.send_raw(
                "DELETE",
                self.url,
                token=self.token,
                allowed_hosts=self.allowed_hosts,
                headers={
                    "Accept": _ACCEPT,
                    "MCP-Protocol-Version": PROTOCOL_VERSION,
                    "Mcp-Session-Id": self.session_id,
                },
                content=b"",
            )
        except Exception:
            return


def _trim_value(value: Any, *, depth: int = 0) -> Any:
    if depth > 20:
        return {"omitted": True}
    if isinstance(value, str):
        return value[:MAX_TEXT_CHARS]
    if isinstance(value, list):
        return [_trim_value(item, depth=depth + 1) for item in value]
    if isinstance(value, dict):
        kind = value.get("type")
        if kind in {"image", "audio", "audio_data", "audio_resource"}:
            return {"type": str(kind), "omitted": True}
        return {
            str(key)[:200]: _trim_value(item, depth=depth + 1)
            for key, item in value.items()
            if isinstance(key, str)
        }
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return str(value)[:MAX_TEXT_CHARS]


def trim_result(result: dict[str, Any]) -> dict[str, Any]:
    content = result.get("content")
    trimmed_content = (
        [_trim_value(item) for item in content if isinstance(item, dict)]
        if isinstance(content, list)
        else []
    )
    trimmed: dict[str, Any] = {
        "content": trimmed_content,
        "structuredContent": _trim_value(result.get("structuredContent"))
        if result.get("structuredContent") is not None
        else None,
        "isError": bool(result.get("isError", False)),
    }

    def encoded_size() -> int:
        return len(json.dumps(trimmed, ensure_ascii=False, separators=(",", ":")).encode())

    if encoded_size() > MAX_RESULT_BYTES:
        trimmed["structuredContent"] = None
    while trimmed_content and encoded_size() > MAX_RESULT_BYTES:
        trimmed_content.pop()
    if encoded_size() > MAX_RESULT_BYTES:
        trimmed["content"] = [{"type": "text", "text": "[result omitted: exceeds 100 KB]"}]
    return trimmed


def list_tools(
    url: str,
    *,
    token: str | None,
    allowed_hosts: tuple[str, ...] | set[str] | frozenset[str],
) -> list[dict[str, Any]]:
    client = McpClient(url, token=token, allowed_hosts=allowed_hosts)
    try:
        return client.list_tools()
    finally:
        client.close()


def call_tool(
    url: str,
    *,
    token: str | None,
    allowed_hosts: tuple[str, ...] | set[str] | frozenset[str],
    name: str,
    arguments: dict,
) -> dict[str, Any]:
    client = McpClient(url, token=token, allowed_hosts=allowed_hosts)
    try:
        return client.call_tool(name, arguments)
    finally:
        client.close()
