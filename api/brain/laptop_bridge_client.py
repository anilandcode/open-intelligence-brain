"""Run a laptop bridge using the laptop's existing Codex or Claude Code login."""

import argparse
import logging
import os
from collections.abc import Callable, Sequence
from threading import Event
from uuid import uuid4

import httpx

from . import local_agents
from .laptop_bridge import PROTOCOL_PATH
from .model_router import LOOPBACK_HOSTS, ChatRequest, EndpointError

log = logging.getLogger(__name__)


class BridgeHTTPError(Exception):
    def __init__(self, status_code: int) -> None:
        self.status_code = status_code
        super().__init__(f"Laptop bridge server returned HTTP {status_code}")


class LaptopBridgeClient:
    def __init__(
        self,
        server_url: str,
        token: str,
        agent_kinds: Sequence[str],
        bridge_id: str | None = None,
        runner: Callable[..., local_agents.Parsed] | None = None,
        http_client: httpx.Client | None = None,
    ) -> None:
        url = httpx.URL(server_url)
        if (
            not url.host
            or url.userinfo
            or url.query
            or url.fragment
            or (url.scheme != "https" and not (url.scheme == "http" and url.host in LOOPBACK_HOSTS))
        ):
            raise ValueError("The bridge server URL must be HTTPS (or HTTP on loopback)")
        if not token:
            raise ValueError("A bridge token is required")
        self._base_url = str(url).rstrip("/") + PROTOCOL_PATH
        self._authorization = {"Authorization": f"Bearer {token}"}
        self.agent_kinds = list(dict.fromkeys(agent_kinds))
        if not self.agent_kinds or set(self.agent_kinds) - local_agents.AGENTS.keys():
            raise ValueError("Select at least one supported laptop agent")
        self.bridge_id = bridge_id or uuid4().hex
        self._runner = runner if runner is not None else local_agents.run_agent
        self._owns_client = http_client is None
        self._http = (
            http_client if http_client is not None else httpx.Client(trust_env=False, timeout=20.0)
        )

    def close(self) -> None:
        if self._owns_client:
            self._http.close()

    def _post(self, path: str, body: dict) -> dict:
        response = self._http.post(
            self._base_url + path,
            headers=self._authorization,
            json=body,
            follow_redirects=False,
        )
        if not response.is_success:
            raise BridgeHTTPError(response.status_code)
        return response.json()

    def register(self) -> dict:
        return self._post(
            "/register", {"agent_kinds": self.agent_kinds, "bridge_id": self.bridge_id}
        )

    def heartbeat(self) -> dict:
        return self._post("/heartbeat", {"agent_kinds": self.agent_kinds})

    def poll_once(self, wait_seconds: float = 0.0) -> bool:
        job = self._post("/jobs/claim", {"wait_seconds": wait_seconds})["job"]
        if job is None:
            return False
        kind = job["agent_kind"]
        if kind not in self.agent_kinds:
            raise ValueError("The bridge returned an unadvertised agent kind")
        result = {"fence_token": job["fence_token"]}
        try:
            text, input_tokens, output_tokens = self._runner(
                kind,
                ChatRequest(job["system"], job["user"], job["temperature"], job["json_mode"]),
                model=job["model"],
            )
        except EndpointError as exc:
            result.update(ok=False, error_code=exc.code)
        except Exception:  # noqa: BLE001 — never transmit exceptions containing prompts or paths
            result.update(ok=False, error_code="bridge_agent_failed")
        else:
            result.update(
                ok=True, text=text, input_tokens=input_tokens, output_tokens=output_tokens
            )
        try:
            self._post(f"/jobs/{job['id']}/result", result)
        except BridgeHTTPError as exc:
            if exc.status_code != 409:
                raise
        return True

    def run_forever(self, stop_event: Event | None = None, wait_seconds: float = 1.0) -> None:
        stop = stop_event if stop_event is not None else Event()
        registered = False
        while not stop.is_set():
            try:
                if not registered:
                    self.register()
                    registered = True
                if not self.poll_once(wait_seconds):
                    stop.wait(0.25)
            except BridgeHTTPError as exc:
                if exc.status_code < 500 and exc.status_code != 429:
                    raise
                registered = False
                stop.wait(1.0)
            except httpx.RequestError:
                registered = False
                stop.wait(1.0)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--server-url", required=True)
    parser.add_argument("--agent", action="append", choices=local_agents.AGENTS, required=True)
    parser.add_argument("--bridge-id")
    args = parser.parse_args(argv)
    token = os.environ.get("BRAIN_LAPTOP_BRIDGE_TOKEN")
    if not token:
        parser.error("set BRAIN_LAPTOP_BRIDGE_TOKEN to a laptop bridge token")
    try:
        client = LaptopBridgeClient(args.server_url, token, args.agent, args.bridge_id)
    except ValueError as exc:
        parser.error(str(exc))
    try:
        client.run_forever()
    except KeyboardInterrupt:
        return 0
    except BridgeHTTPError as exc:
        log.error("Laptop bridge stopped: %s", exc)
        return 1
    finally:
        client.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
