"""Loopback receiver for the CLI's browser OAuth confirmation."""

from __future__ import annotations

import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs


class _CallbackHandler(BaseHTTPRequestHandler):
    server: OAuthCallbackServer

    def do_GET(self) -> None:
        path, _, query = self.path.partition("?")
        if path != "/oauth/callback":
            self.send_error(404)
            return

        fields = parse_qs(query, keep_blank_values=True)
        confirmations = fields.get("confirmation", [])
        errors = fields.get("error", [])
        confirmation = (
            confirmations[0]
            if len(confirmations) == 1 and 1 <= len(confirmations[0]) <= 200
            else ""
        )
        error = ""
        if errors:
            error = (errors[0] or "unknown") if len(errors) == 1 else "unknown"
        self.server.callback = (confirmation, error)
        message = (
            b"Browser confirmation received. Return to the terminal to finish."
            if confirmation and not error
            else b"OAuth did not complete. Return to the terminal for details."
        )
        try:
            self.send_response(200 if confirmation and not error else 400)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Length", str(len(message)))
            self.end_headers()
            self.wfile.write(message)
        except OSError:
            pass

    def log_message(self, format: str, *args: object) -> None:
        pass


class OAuthCallbackServer(HTTPServer):
    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _CallbackHandler)
        self.callback: tuple[str, str] | None = None

    def get_request(self):
        request, address = super().get_request()
        request.settimeout(min(self.timeout, 1.0))
        return request, address

    def wait_for_callback(self, timeout: float) -> tuple[str, str] | None:
        deadline = time.monotonic() + timeout
        while self.callback is None:
            self.timeout = deadline - time.monotonic()
            if self.timeout <= 0:
                break
            self.handle_request()
        return self.callback
