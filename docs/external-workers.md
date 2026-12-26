# External workers

An outside tool (Claude Code, Codex, Hermes, or anything that can call REST or
MCP) can take a step from the orchestrator, do it with its own model, and hand
the result back. The step stays inside the run's governance: the result is an
unreviewed draft, it can cite only approved knowledge the run may read, and the
built-in Verifier checks it.

## Who can do what

| Action | Needs |
| --- | --- |
| Offer a step (`external_agents` on dispatch) | `jobs:write` |
| List, claim, heartbeat, report, release | `work:execute` and `memory:read` |
| Keep an agent built in (`external_allowed`) | owner or admin |

Mint a worker key with only `memory:read` and `work:execute`. It cannot
dispatch, approve, or write knowledge. The Verifier is never offered.

## The protocol

| Step | REST | MCP tool | CLI |
| --- | --- | --- | --- |
| Offer | `POST /api/v1/agent-runs` with `external_agents` | `agent_run_dispatch` | `openbrain runs dispatch JOB --external researcher` |
| See the queue | `GET /api/v1/agent-work` | `agent_work_list` | `openbrain runs work list` |
| Claim | `POST /api/v1/agent-work/claim` | `agent_work_claim` | `openbrain runs work claim WORKER` |
| Heartbeat | `POST /api/v1/agent-work/{id}/heartbeat` | `agent_work_heartbeat` | `openbrain runs work heartbeat ID TOKEN` |
| Result | `POST /api/v1/agent-work/{id}/result` | `agent_work_result` | `openbrain runs work result ID TOKEN --output @out.json` |
| Release | `POST /api/v1/agent-work/{id}/release` | `agent_work_release` | `openbrain runs work release ID TOKEN` |

1. **Claim.** Send a stable `worker_id`. The reply's `work` is `null` when
   nothing is on offer. Otherwise it carries the question, instructions, the
   expected result shape, the inputs from earlier steps, and for research the
   candidate knowledge the run may read. The `lease_token` is shown once.
2. **Heartbeat** every `heartbeat_seconds` with the token, optionally with a
   line of `progress`. A `409` means stop: its `code` says why (`lease_lost`,
   `lease_expired`, `cancelled`, `stopped`, `access_revoked`).
3. **Result.** A Researcher sends `findings` (which candidate ids answer each
   sub-question). A Summarizer sends `claims`, each citing evidence ids from the
   Researcher step. Anything outside the run's scope is dropped and listed in
   `dropped`. Sending the same result twice is safe.
4. **Release** to hand the step back, or report `status: "failed"`. Both count
   as an attempt; the step is offered again until `max_attempts`.

A step nobody claims waits until the run's time budget ends, or falls back to
the built-in agent after `external_claim_timeout_seconds` if the dispatcher set
it. `external_client` reserves the offered steps for one client label.

## Parallel sub-runs

A research question with independent parts ("which regions go first, and who
signs off?") is split into sub-runs, up to the run's fan-out budget. The
orchestrator runs them at the same time (`parallelism`, default 4) and merges
their evidence; outside workers can each claim one. They share the run's step
and spend budgets. Set `fanout_budget` to 1 to keep research in one run.

## Example

`examples/external_worker.py` is a complete worker in about 80 lines.

```bash
export BRAIN_URL=http://localhost:8000 BRAIN_TOKEN=brn_live_...
python examples/external_worker.py --worker-id codex-1 --client codex
```
