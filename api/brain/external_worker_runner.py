"""Run one demo delivery: python -m brain.external_worker_runner --worker-id demo.

Set BRAIN_WORKER_TOKEN to a dedicated credential scoped to
turns:execute, brain:read and memory:write.
The demo publishes an unreviewed job draft and never calls any tools.
"""

import argparse
import os
from collections.abc import Callable
from typing import Any

import httpx

RUNS = "/api/v1/agent-runs"


class ExternalWorkerClient:
    def __init__(self, http: httpx.Client, worker_id: str) -> None:
        self.http = http
        self.worker_id = worker_id

    def _post(self, path: str, **payload: Any) -> Any:
        response = self.http.post(path, json={"worker_id": self.worker_id, **payload})
        response.raise_for_status()
        return response.json()

    def claim(self, run_id: str | None = None) -> list[dict[str, Any]]:
        return self._post(f"{RUNS}/claim", run_id=run_id, tool_classes=["job_draft"])

    def heartbeat(self, lease: dict[str, Any]) -> dict[str, Any]:
        return self._post(f"{RUNS}/{lease['run_id']}/heartbeat", fence_token=lease["fence_token"])

    def submit_result(
        self, lease: dict[str, Any], idempotency_key: str, output: dict[str, Any]
    ) -> dict[str, Any]:
        return self._post(
            f"{RUNS}/{lease['run_id']}/result",
            fence_token=lease["fence_token"],
            idempotency_key=idempotency_key,
            status="completed",
            output=output,
        )


def _demo_draft(_lease: dict[str, Any]) -> dict[str, Any]:
    return {"verdict": "unverified", "draft": "Reference worker processed one delivery."}


def run_once(
    worker: ExternalWorkerClient,
    run_id: str | None = None,
    work: Callable[[dict[str, Any]], dict[str, Any]] = _demo_draft,
) -> dict[str, Any] | None:
    """Process one short delivery; longer handlers must heartbeat while working."""
    leases = worker.claim(run_id)
    if not leases:
        return None
    lease = leases[0]
    worker.heartbeat(lease)
    output = work(lease)
    key = f"delivery:{lease['run_id']}:{lease['fence_token']}"
    return worker.submit_result(lease, key, output)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://localhost:8000")
    parser.add_argument("--worker-id", required=True)
    parser.add_argument("--workspace")
    parser.add_argument("--run-id")
    args = parser.parse_args()
    token = os.environ.get("BRAIN_WORKER_TOKEN")
    if not token:
        parser.error("Set BRAIN_WORKER_TOKEN to a worker credential")
    headers = {"X-Brain-Token": token}
    if args.workspace:
        headers["X-Brain-Workspace"] = args.workspace
    with httpx.Client(base_url=args.url, headers=headers, timeout=15) as http:
        result = run_once(ExternalWorkerClient(http, args.worker_id), args.run_id)
    if result is None:
        print("No run available.")
    else:
        print(f"{result['id']}: {result['status']}")


if __name__ == "__main__":
    main()
