"""A complete outside worker for Open Brain: claim a step, keep it alive, report a result.

    export BRAIN_URL=http://localhost:8000 BRAIN_TOKEN=brn_live_...
    python examples/external_worker.py --worker-id codex-1 --client codex

The key needs the memory:read and work:execute scopes. Replace research() and
summarize() with calls to your own model; what they return is stored as an
unreviewed draft and checked by the built-in Verifier.
"""

import argparse
import os
import threading
import time

import httpx


def research(work: dict) -> dict:
    """Say which candidate knowledge answers each sub-question."""
    by_question: dict[str, list[str]] = {}
    for row in work["candidates"]:
        by_question.setdefault(row["question"], []).append(row["knowledge_id"])
    return {
        "findings": [
            {"question": q, "knowledge_ids": ids} for q, ids in by_question.items()
        ]
    }


def summarize(work: dict) -> dict:
    """Write claims, each citing evidence the Researcher step found."""
    evidence = work["inputs"].get("researcher", {}).get("evidence", [])
    return {
        "claims": [
            {"text": row["statement"], "knowledge_ids": [row["knowledge_id"]]}
            for row in evidence
        ]
    }


def work_once(http: httpx.Client, worker_id: str, client: str) -> bool:
    reply = http.post(
        "/api/v1/agent-work/claim", json={"worker_id": worker_id, "client": client}
    )
    reply.raise_for_status()
    work = reply.json()["work"]
    if work is None:
        return False
    base, token = f"/api/v1/agent-work/{work['work_id']}", work["lease_token"]
    print(
        f"claimed {work['work_id']} ({work['agent']}): {work['question']}", flush=True
    )
    stop = threading.Event()

    def heartbeat() -> None:
        while not stop.wait(work["heartbeat_seconds"]):
            beat = http.post(
                f"{base}/heartbeat", json={"lease_token": token, "progress": "working"}
            )
            if beat.status_code == 409:  # Lease lost or run ended: stop working.
                stop.set()

    threading.Thread(target=heartbeat, daemon=True).start()
    try:
        output = research(work) if work["agent"] == "researcher" else summarize(work)
    except Exception as exc:
        http.post(
            f"{base}/result",
            json={"lease_token": token, "status": "failed", "error": str(exc)[:400]},
        )
        raise
    finally:
        stop.set()
    result = http.post(f"{base}/result", json={"lease_token": token, "output": output})
    if result.status_code == 409:
        print(f"result refused: {result.json()['detail']['code']}", flush=True)
        return True
    result.raise_for_status()
    landed = result.json()
    print(
        f"{landed['work_id']} {landed['status']} dropped={landed['dropped']}",
        flush=True,
    )
    return True


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--worker-id", default="example-worker")
    parser.add_argument("--client", default="api")
    parser.add_argument(
        "--once", action="store_true", help="Exit when nothing is on offer"
    )
    parser.add_argument("--poll-seconds", type=float, default=2.0)
    args = parser.parse_args()
    headers = {"X-Brain-Token": os.environ["BRAIN_TOKEN"]}
    with httpx.Client(
        base_url=os.environ.get("BRAIN_URL", "http://localhost:8000"), headers=headers
    ) as http:
        while True:
            if not work_once(http, args.worker_id, args.client):
                if args.once:
                    return
                time.sleep(args.poll_seconds)


if __name__ == "__main__":
    main()
