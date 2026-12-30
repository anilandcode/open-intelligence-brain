"""Open Intelligence Brain Python SDK.

Official Python client for Open Intelligence Brain: local-first governed intelligence
with span verification, conflict radar, bi-temporal history, and immutable provenance.
"""

from __future__ import annotations

import json
import secrets
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any, NotRequired, Optional, Self, TypedDict


class ProposalStatusCounts(TypedDict):
    proposed: int
    approved: int
    rejected: int


class BrainStatus(TypedDict):
    sources: int
    proposals: int
    canonical: int
    pending_reviews: int
    active_canonical: int
    proposals_by_status: ProposalStatusCounts


class Overview(BrainStatus):
    recent_activity: list[dict[str, Any]]
    engine: dict[str, Any]
    legacy_read_access_count: NotRequired[int | None]


class BrainError(Exception):
    """Base exception for Open Intelligence Brain SDK errors."""

    def __init__(
        self,
        message: str,
        status_code: int | None = None,
        detail: Any = None,
        headers: Optional[dict[str, str]] = None,  # noqa: UP045
    ):
        super().__init__(message)
        self.status_code = status_code
        self.detail = detail
        self.headers = headers or {}
        self.retry_after = next(
            (
                value
                for key, value in self.headers.items()
                if key.lower() == "retry-after"
            ),
            None,
        )


class Brain:
    """Client for interacting with Open Intelligence Brain API."""

    def __init__(
        self,
        base_url: str = "http://localhost:8000",
        api_key: str | None = None,
        workspace_id: str | None = None,
        timeout: float = 30.0,
        session: str | None = None,
    ):
        if api_key is not None and session is not None:
            raise ValueError("api_key and session are mutually exclusive")
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.session = session
        self.workspace_id = workspace_id
        self.timeout = timeout

    def _request(
        self,
        method: str,
        path: str,
        data: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> Any:
        url = f"{self.base_url}{path}"
        if params:
            query = urllib.parse.urlencode(
                {k: v for k, v in params.items() if v is not None}
            )
            if query:
                url = f"{url}?{query}"

        req_headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "openbrain-python-sdk/2.19.1",
        }
        if self.session:
            req_headers["X-Brain-Session"] = self.session
        elif self.api_key:
            req_headers["X-Brain-Token"] = self.api_key
        if self.workspace_id:
            req_headers["X-Brain-Workspace"] = self.workspace_id
        if headers:
            req_headers.update(headers)
        auth_headers = {
            key.lower()
            for key, value in req_headers.items()
            if key.lower() in {"x-brain-session", "x-brain-token"} and value
        }
        if len(auth_headers) > 1:
            raise ValueError("X-Brain-Session and X-Brain-Token are mutually exclusive")

        body = json.dumps(data).encode("utf-8") if data is not None else None
        req = urllib.request.Request(url, data=body, headers=req_headers, method=method)

        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as response:
                raw = response.read().decode("utf-8")
                if not raw:
                    return None
                try:
                    return json.loads(raw)
                except json.JSONDecodeError:
                    return raw
        except urllib.error.HTTPError as exc:
            raw_err = exc.read().decode("utf-8")
            try:
                detail = json.loads(raw_err)
                msg = (
                    detail.get("detail", raw_err)
                    if isinstance(detail, dict)
                    else raw_err
                )
            except (json.JSONDecodeError, ValueError):
                detail = raw_err
                msg = raw_err
            raise BrainError(
                f"HTTP {exc.code}: {msg}",
                status_code=exc.code,
                detail=detail,
                headers=dict(exc.headers.items()) if exc.headers else {},
            ) from exc
        except urllib.error.URLError as exc:
            raise BrainError(
                f"Network error connecting to {self.base_url}: {exc.reason}"
            ) from exc

    def _multipart_request(
        self,
        path: str,
        file_path: str | Path,
        fields: dict[str, str] | None = None,
    ) -> Any:
        boundary = f"openbrain-{secrets.token_hex(16)}"
        body = bytearray()
        for name, value in (fields or {}).items():
            body.extend(f"--{boundary}\r\n".encode())
            body.extend(
                f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode()
            )
            body.extend(value.encode("utf-8"))
            body.extend(b"\r\n")

        path_value = Path(file_path)
        filename = path_value.name.replace('"', "_").replace("\r", "").replace("\n", "")
        body.extend(f"--{boundary}\r\n".encode())
        body.extend(
            (
                f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'
                "Content-Type: application/octet-stream\r\n\r\n"
            ).encode()
        )
        body.extend(path_value.read_bytes())
        body.extend(f"\r\n--{boundary}--\r\n".encode())

        headers = {
            "Content-Type": f"multipart/form-data; boundary={boundary}",
            "Accept": "application/json",
            "User-Agent": "openbrain-python-sdk/2.19.1",
        }
        if self.session:
            headers["X-Brain-Session"] = self.session
        elif self.api_key:
            headers["X-Brain-Token"] = self.api_key
        if self.workspace_id:
            headers["X-Brain-Workspace"] = self.workspace_id
        req = urllib.request.Request(
            f"{self.base_url}{path}", data=bytes(body), headers=headers, method="POST"
        )

        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as response:
                raw = response.read().decode("utf-8")
                if not raw:
                    return None
                try:
                    return json.loads(raw)
                except json.JSONDecodeError:
                    return raw
        except urllib.error.HTTPError as exc:
            raw_err = exc.read().decode("utf-8")
            try:
                detail = json.loads(raw_err)
                msg = (
                    detail.get("detail", raw_err)
                    if isinstance(detail, dict)
                    else raw_err
                )
            except (json.JSONDecodeError, ValueError):
                detail = raw_err
                msg = raw_err
            raise BrainError(
                f"HTTP {exc.code}: {msg}",
                status_code=exc.code,
                detail=detail,
                headers=dict(exc.headers.items()) if exc.headers else {},
            ) from exc
        except urllib.error.URLError as exc:
            raise BrainError(
                f"Network error connecting to {self.base_url}: {exc.reason}"
            ) from exc

    def health(self) -> dict[str, Any]:
        """Check Brain service health and status."""
        return self._request("GET", "/health/live")

    def overview(self) -> Overview:
        """Return workspace counts and activity visible to this client."""
        return self._request("GET", "/api/v1/overview")

    def add(
        self,
        content: str,
        title: str | None = None,
        kind: str = "note",
        sensitivity: str = "internal",
    ) -> dict[str, Any]:
        """Ingest raw content into Brain as an immutable source with span extraction.

        Args:
            content: Raw text content to ingest.
            title: Title for the source. Defaults to opening line or timestamp.
            kind: Source kind ("note", "decision", "interview", "conversation").
            sensitivity: Access sensitivity ("public", "internal", "restricted").
        """
        payload = {
            "content": content,
            "title": title or (content.strip().split("\n")[0][:60] or "Captured Note"),
            "kind": kind,
            "sensitivity": sensitivity,
        }
        return self._request("POST", "/api/v1/sources", data=payload)

    def preview_chat_import(self, path: str | Path) -> dict[str, Any]:
        """Preview a ChatGPT or Claude conversation export without importing it."""
        return self._multipart_request("/api/v1/import/chats/preview", path)

    def import_chats(
        self,
        path: str | Path,
        conversation_ids: list[str] | None = None,
        all: bool = False,
        include_assistant: bool = False,
        sensitivity: str = "private",
    ) -> dict[str, Any]:
        """Import selected conversations as private-by-default transcript sources."""
        fields = {
            "include_assistant": str(include_assistant).lower(),
            "sensitivity": sensitivity,
        }
        if conversation_ids is not None:
            fields["conversation_ids"] = json.dumps(conversation_ids)
        if all:
            fields["all"] = "true"
        return self._multipart_request("/api/v1/import/chats", path, fields)

    def deletion_preview(self, source_id: str) -> dict[str, Any]:
        """Preview deletion of a source and check for canonical dependencies."""
        return self._request("GET", f"/api/v1/sources/{source_id}/deletion-preview")

    def delete_source(self, source_id: str) -> dict[str, Any]:
        """Execute reviewed deletion of a source (blocked if canonical knowledge depends on it)."""
        return self._request("DELETE", f"/api/v1/sources/{source_id}")

    def redact_source(self, source_id: str) -> None:
        """Hide an immutable source and its timeline evidence without deleting it."""
        source = urllib.parse.quote(source_id, safe="")
        self._request("POST", f"/api/v1/sources/{source}/redact")

    def list_jobs(self, limit: int | None = None) -> list[dict[str, Any]]:
        """List the most recently updated jobs visible in this workspace."""
        return self._request("GET", "/api/v1/jobs", params={"limit": limit})

    def timeline(
        self,
        job_id: str | None = None,
        *,
        event_type: str | None = None,
        clock: str = "occurred_at",
        since: datetime | str | None = None,
        until: datetime | str | None = None,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        """Read the workspace or job timeline on the selected clock."""
        path = "/api/v1/timeline"
        if job_id is not None:
            path = f"/api/v1/jobs/{urllib.parse.quote(job_id, safe='')}/timeline"
        return self._request(
            "GET",
            path,
            params={
                "event_type": event_type,
                "clock": clock,
                "since": since.isoformat() if isinstance(since, datetime) else since,
                "until": until.isoformat() if isinstance(until, datetime) else until,
                "limit": limit,
            },
        )

    def capture_job_source(
        self,
        job_id: str,
        *,
        title: str,
        content: str,
        kind: str | None = None,
        sensitivity: str | None = None,
        client: str | None = None,
        occurred_at: datetime | str | None = None,
    ) -> dict[str, Any]:
        """Capture an immutable source on a job without auto-approval."""
        payload = {
            "title": title,
            "content": content,
            "kind": kind,
            "sensitivity": sensitivity,
            "client": client,
            "occurred_at": occurred_at.isoformat()
            if isinstance(occurred_at, datetime)
            else occurred_at,
        }
        job = urllib.parse.quote(job_id, safe="")
        return self._request(
            "POST",
            f"/api/v1/jobs/{job}/sources",
            data={name: value for name, value in payload.items() if value is not None},
        )

    def capture_job_transcript(
        self,
        job_id: str,
        *,
        title: str,
        content: str,
        sensitivity: str | None = None,
        client: str | None = None,
        occurred_at: datetime | str | None = None,
        retention_days: int | None = None,
    ) -> dict[str, Any]:
        """Capture a transcript on an opted-in job, with server-managed expiry."""
        payload = {
            "title": title,
            "content": content,
            "sensitivity": sensitivity,
            "client": client,
            "occurred_at": occurred_at.isoformat()
            if isinstance(occurred_at, datetime)
            else occurred_at,
            "retention_days": retention_days,
        }
        job = urllib.parse.quote(job_id, safe="")
        return self._request(
            "POST",
            f"/api/v1/jobs/{job}/transcripts",
            data={name: value for name, value in payload.items() if value is not None},
        )

    def create_job(
        self,
        title: str,
        goal: str,
        *,
        client: str | None = None,
        sensitivity: str | None = None,
        capture_transcripts: bool | None = None,
    ) -> dict[str, Any]:
        """Create a job whose goal and working state can be shared across clients."""
        payload = {
            "title": title,
            "goal": goal,
            "client": client,
            "sensitivity": sensitivity,
            "capture_transcripts": capture_transcripts,
        }
        return self._request(
            "POST",
            "/api/v1/jobs",
            data={key: value for key, value in payload.items() if value is not None},
        )

    def inspect_job(self, job_id: str) -> dict[str, Any]:
        """Return the job, its latest checkpoint, and readable artifacts."""
        job = urllib.parse.quote(job_id, safe="")
        return self._request("GET", f"/api/v1/jobs/{job}")

    def resume_job(
        self,
        job_id: str,
        *,
        limit: int | None = None,
        max_chars: int | None = None,
        client: str | None = None,
    ) -> dict[str, Any]:
        """Fetch a bounded handoff brief by job ID, without restating the goal."""
        job = urllib.parse.quote(job_id, safe="")
        return self._request(
            "GET",
            f"/api/v1/jobs/{job}/resume",
            params={"limit": limit, "max_chars": max_chars, "client": client},
        )

    def checkpoint_job(
        self,
        job_id: str,
        *,
        expected_version: int,
        summary: str,
        client: str | None = None,
        status: str | None = None,
        next_steps: list[str] | None = None,
        decisions: list[str] | None = None,
        open_questions: list[str] | None = None,
        unreviewed_drafts: list[str] | None = None,
        metadata: dict[str, Any] | None = None,
        artifacts: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Save working state. A stale write raises BrainError with the 409 response."""
        job = urllib.parse.quote(job_id, safe="")
        payload = {
            "expected_version": expected_version,
            "summary": summary,
            "client": client,
            "status": status,
            "next_steps": next_steps,
            "decisions": decisions,
            "open_questions": open_questions,
            "unreviewed_drafts": unreviewed_drafts,
            "metadata": metadata,
            "artifacts": artifacts,
        }
        return self._request(
            "POST",
            f"/api/v1/jobs/{job}/checkpoint",
            data={key: value for key, value in payload.items() if value is not None},
        )

    def list_agent_definitions(self) -> list[dict[str, Any]]:
        """List the built-in agents, their tool classes, and whether each is enabled."""
        return self._request("GET", "/api/v1/agents")

    def update_agent_definition(
        self,
        key: str,
        *,
        enabled: bool | None = None,
        max_sensitivity: str | None = None,
        external_allowed: bool | None = None,
    ) -> dict[str, Any]:
        """Enable, disable, cap, or keep built in a built-in agent (admin only)."""
        payload = {
            "enabled": enabled,
            "max_sensitivity": max_sensitivity,
            "external_allowed": external_allowed,
        }
        agent = urllib.parse.quote(key, safe="")
        return self._request(
            "PATCH",
            f"/api/v1/agents/{agent}",
            data={name: value for name, value in payload.items() if value is not None},
        )

    def dispatch_agent_run(
        self,
        job_id: str,
        *,
        question: str | None = None,
        agent: str | None = None,
        client: str | None = None,
        idempotency_key: str | None = None,
        step_budget: int | None = None,
        time_budget_seconds: int | None = None,
        spend_budget: int | None = None,
        fanout_budget: int | None = None,
        max_attempts: int | None = None,
        external_agents: list[str] | None = None,
        external_client: str | None = None,
        external_claim_timeout_seconds: int | None = None,
        parallelism: int | None = None,
    ) -> dict[str, Any]:
        """Queue agents on a job. Repeating an idempotency key returns the same run.

        Agents named in external_agents are offered to outside workers (claim_agent_work).
        """
        payload = {
            "job_id": job_id,
            "question": question,
            "agent": agent,
            "client": client,
            "idempotency_key": idempotency_key,
            "step_budget": step_budget,
            "time_budget_seconds": time_budget_seconds,
            "spend_budget": spend_budget,
            "fanout_budget": fanout_budget,
            "max_attempts": max_attempts,
            "external_agents": external_agents,
            "external_client": external_client,
            "external_claim_timeout_seconds": external_claim_timeout_seconds,
            "parallelism": parallelism,
        }
        return self._request(
            "POST",
            "/api/v1/agent-runs",
            data={name: value for name, value in payload.items() if value is not None},
        )

    def list_agent_runs(
        self, *, limit: int | None = None, job_id: str | None = None
    ) -> list[dict[str, Any]]:
        """List recent top-level runs with their child agent runs."""
        return self._request(
            "GET", "/api/v1/agent-runs", params={"limit": limit, "job_id": job_id}
        )

    def inspect_agent_run(self, run_id: str) -> dict[str, Any]:
        """Return a run tree: routing decision, attempts, steps, and outputs."""
        run = urllib.parse.quote(run_id, safe="")
        return self._request("GET", f"/api/v1/agent-runs/{run}")

    def cancel_agent_run(self, run_id: str) -> dict[str, Any]:
        """Cancel a run and its unfinished child runs."""
        run = urllib.parse.quote(run_id, safe="")
        return self._request("POST", f"/api/v1/agent-runs/{run}/cancel")

    def list_agent_work(self, *, limit: int = 30) -> list[dict[str, Any]]:
        """List steps offered to outside workers or claimed by one."""
        return self._request("GET", "/api/v1/agent-work", params={"limit": limit})

    def claim_agent_work(
        self,
        worker_id: str,
        *,
        client: str | None = None,
        agents: list[str] | None = None,
        job_id: str | None = None,
        run_id: str | None = None,
        lease_seconds: int | None = None,
    ) -> dict[str, Any]:
        """Take one offered step. "work" is None when nothing is on offer.

        The lease token in the reply is shown once; send it with every
        heartbeat and with the result.
        """
        payload = {
            "worker_id": worker_id,
            "client": client,
            "agents": agents,
            "job_id": job_id,
            "run_id": run_id,
            "lease_seconds": lease_seconds,
        }
        return self._request(
            "POST",
            "/api/v1/agent-work/claim",
            data={name: value for name, value in payload.items() if value is not None},
        )

    def heartbeat_agent_work(
        self,
        work_id: str,
        lease_token: str,
        *,
        progress: str | None = None,
        lease_seconds: int | None = None,
    ) -> dict[str, Any]:
        """Keep a claim alive. A 409 means stop: the lease moved or the run ended."""
        payload = {
            "lease_token": lease_token,
            "progress": progress,
            "lease_seconds": lease_seconds,
        }
        work = urllib.parse.quote(work_id, safe="")
        return self._request(
            "POST",
            f"/api/v1/agent-work/{work}/heartbeat",
            data={name: value for name, value in payload.items() if value is not None},
        )

    def submit_agent_work_result(
        self,
        work_id: str,
        lease_token: str,
        *,
        output: dict[str, Any] | None = None,
        status: str = "completed",
        error: str | None = None,
        steps: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Report a step's result. It is stored as an unreviewed draft, once."""
        payload = {
            "lease_token": lease_token,
            "status": status,
            "output": output,
            "error": error,
            "steps": steps,
        }
        work = urllib.parse.quote(work_id, safe="")
        return self._request(
            "POST",
            f"/api/v1/agent-work/{work}/result",
            data={name: value for name, value in payload.items() if value is not None},
        )

    def release_agent_work(
        self, work_id: str, lease_token: str, *, reason: str | None = None
    ) -> dict[str, Any]:
        """Hand a claimed step back so another worker can take it."""
        payload = {"lease_token": lease_token, "reason": reason}
        work = urllib.parse.quote(work_id, safe="")
        return self._request(
            "POST",
            f"/api/v1/agent-work/{work}/release",
            data={name: value for name, value in payload.items() if value is not None},
        )

    def stage_agent_run_delivery(
        self,
        run_id: str,
        *,
        tool_name: str,
        account_alias: str | None = None,
        connection_id: str | None = None,
        payload: dict[str, Any] | None = None,
        draft_field: str | None = None,
    ) -> dict[str, Any]:
        """Stage a run's verified draft as an external write that waits for approval."""
        body = {
            "tool_name": tool_name,
            "account_alias": account_alias,
            "connection_id": connection_id,
            "payload": payload,
            "draft_field": draft_field,
        }
        run = urllib.parse.quote(run_id, safe="")
        return self._request(
            "POST",
            f"/api/v1/agent-runs/{run}/deliveries",
            data={name: value for name, value in body.items() if value is not None},
        )

    def search(
        self,
        query: str = "",
        limit: int = 20,
        as_of: datetime | str | None = None,
        include_superseded: bool = False,
        *,
        known_at: datetime | str | None = None,
    ) -> list[dict[str, Any]]:
        """Search canonical knowledge using hybrid BM25 and vector retrieval.

        Args:
            query: Keyword or conceptual query. Empty returns latest knowledge.
            limit: Maximum items to return.
            as_of: Bi-temporal time-travel filter: retrieve facts valid on this date.
            include_superseded: Whether to include historically superseded facts.
            known_at: What the Brain knew at this system time.
        """
        as_of_str = as_of.isoformat() if isinstance(as_of, datetime) else as_of
        params = {
            "q": query,
            "limit": limit,
            "as_of": as_of_str,
            "known_at": known_at.isoformat()
            if isinstance(known_at, datetime)
            else known_at,
            "include_superseded": str(include_superseded).lower()
            if include_superseded
            else None,
        }
        return self._request("GET", "/api/v1/knowledge", params=params)

    def ask(self, question: str) -> dict[str, Any]:
        """Ask a grounded question against canonical knowledge.

        Returns:
            dict containing "answer", "citations", and "grounded" flag.
        """
        return self._request("POST", "/api/v1/chat", data={"question": question})

    def proposals(self, status: str = "proposed") -> list[dict[str, Any]]:
        """List proposals awaiting human review or resolution."""
        return self._request("GET", "/api/v1/proposals", params={"status": status})

    def approve(
        self,
        proposal_id: str,
        statement: str | None = None,
        rationale: str | None = None,
        supersedes_knowledge_id: str | None = None,
        valid_from: datetime | str | None = None,
    ) -> dict[str, Any]:
        """Approve a proposal to become canonical knowledge.

        Args:
            proposal_id: The proposal to approve.
            statement: Optional edited statement. Defaults to proposal statement.
            rationale: Optional updated rationale.
            supersedes_knowledge_id: Optional ID of existing knowledge item superseded by this.
            valid_from: Bi-temporal start timestamp in the real world.
        """
        v_from_str = (
            valid_from.isoformat() if isinstance(valid_from, datetime) else valid_from
        )
        payload = {
            "statement": statement,
            "rationale": rationale,
            "supersedes_knowledge_id": supersedes_knowledge_id,
            "valid_from": v_from_str,
        }
        return self._request(
            "POST", f"/api/v1/proposals/{proposal_id}/approve", data=payload
        )

    def batch_approve(self, proposal_ids: list[str]) -> dict[str, Any]:
        """Batch approve multiple proposals in one call."""
        return self._request(
            "POST",
            "/api/v1/proposals/batch-approve",
            data={"proposal_ids": proposal_ids},
        )

    def reject(
        self, proposal_id: str, reason: str = "Rejected by reviewer"
    ) -> dict[str, Any]:
        """Reject a proposed candidate fact."""
        return self._request(
            "POST", f"/api/v1/proposals/{proposal_id}/reject", data={"reason": reason}
        )

    def batch_reject(
        self, proposal_ids: list[str], reason: str = "Batch rejected"
    ) -> dict[str, Any]:
        """Batch reject multiple proposals in one call."""
        return self._request(
            "POST",
            "/api/v1/proposals/batch-reject",
            data={"proposal_ids": proposal_ids, "reason": reason},
        )

    def history(self, knowledge_id: str) -> list[dict[str, Any]]:
        """Retrieve the immutable revision history for a canonical knowledge atom."""
        return self._request("GET", f"/api/v1/knowledge/{knowledge_id}/revisions")

    def graph(self, include_superseded: bool = False) -> dict[str, Any]:
        """Fetch the knowledge graph nodes and edges."""
        return self._request(
            "GET",
            "/api/v1/graph",
            params={
                "include_superseded": str(include_superseded).lower()
                if include_superseded
                else None
            },
        )

    def reindex(self) -> dict[str, Any]:
        """Trigger reindexing of vector embeddings and full-text search."""
        return self._request("POST", "/api/v1/knowledge/reindex")

    def get_policy(self, workspace_slug: str = "default") -> dict[str, Any]:
        """Get the deterministic auto-approval policy for a workspace."""
        return self._request("GET", f"/api/v1/workspaces/{workspace_slug}/policy")

    def update_policy(
        self, workspace_slug: str = "default", **kwargs: Any
    ) -> dict[str, Any]:
        """Update the auto-approval policy for a workspace."""
        return self._request(
            "PUT", f"/api/v1/workspaces/{workspace_slug}/policy", data=kwargs
        )

    def _token_workspace_slug(self) -> str:
        """Resolve a configured workspace id to the slug required by token routes."""
        try:
            workspaces = self._request("GET", "/api/v1/workspaces")
        except BrainError as exc:
            if not self.workspace_id and "several workspaces" in str(exc).lower():
                raise BrainError(
                    "This credential reaches multiple workspaces; pass --workspace to choose one."
                ) from exc
            raise
        if not self.workspace_id:
            if len(workspaces) == 1:
                return str(workspaces[0]["slug"])
            if len(workspaces) > 1:
                raise BrainError(
                    "This credential reaches multiple workspaces; pass --workspace to choose one."
                )
            raise BrainError("No reachable workspace; pass --workspace to choose one.")
        for workspace in workspaces:
            if self.workspace_id in (workspace.get("id"), workspace.get("slug")):
                return str(workspace["slug"])
        raise BrainError("The selected workspace is not reachable; check --workspace.")

    def create_token(
        self,
        name: str,
        role: str = "member",
        scopes: list[str] | None = None,
        max_sensitivity: str | None = None,
        expires_in_hours: int | None = None,
    ) -> dict[str, Any]:
        """Create an API key; the returned raw principal is shown only once."""
        workspace = urllib.parse.quote(self._token_workspace_slug(), safe="")
        return self._request(
            "POST",
            f"/api/v1/workspaces/{workspace}/tokens",
            data={
                "name": name,
                "role": role,
                "scopes": scopes,
                "max_sensitivity": max_sensitivity,
                "expires_in_hours": expires_in_hours,
            },
        )

    def list_tokens(self) -> list[dict[str, Any]]:
        """List credential previews and their access settings."""
        workspace = urllib.parse.quote(self._token_workspace_slug(), safe="")
        return self._request("GET", f"/api/v1/workspaces/{workspace}/tokens")

    def revoke_token(self, credential_id: str) -> None:
        """Revoke a credential and its linked hosted MCP OAuth tokens."""
        workspace = urllib.parse.quote(self._token_workspace_slug(), safe="")
        credential = urllib.parse.quote(credential_id, safe="")
        self._request("DELETE", f"/api/v1/workspaces/{workspace}/tokens/{credential}")

    def agent_activity(
        self, actor: str | None = None, limit: int = 100
    ) -> list[dict[str, Any]]:
        """List recent agent reads (requires owner/admin credentials)."""
        return self._request(
            "GET",
            "/api/v1/agents/activity",
            params={"actor": actor, "limit": limit},
        )

    def export_backup(self, passphrase: str | None = None) -> dict[str, Any]:
        """Export a full workspace backup, optionally encrypted with a passphrase."""
        if passphrase is not None:
            return self._request(
                "POST", "/api/v1/export", data={"passphrase": passphrase}
            )
        return self._request("GET", "/api/v1/export")

    def preview_restore(
        self, backup_data: dict[str, Any], passphrase: str | None = None
    ) -> dict[str, Any]:
        """Preview restoration of a backup archive into the workspace."""
        headers = {"X-Brain-Encryption-Passphrase": passphrase} if passphrase else None
        return self._request(
            "POST", "/api/v1/restore/preview", data=backup_data, headers=headers
        )

    def restore_backup(
        self, backup_data: dict[str, Any], passphrase: str | None = None
    ) -> dict[str, Any]:
        """Restore a backup archive into the workspace (requires empty workspace)."""
        headers = {"X-Brain-Encryption-Passphrase": passphrase} if passphrase else None
        return self._request(
            "POST", "/api/v1/restore", data=backup_data, headers=headers
        )

    def plugins(self) -> list[dict[str, Any]]:
        """List plugins available in the selected workspace."""
        return self._request("GET", "/api/v1/plugins")

    def set_plugin(
        self,
        plugin_id: str,
        enabled: Optional[bool] = None,  # noqa: UP045
        services: Optional[list[str]] = None,  # noqa: UP045
    ) -> dict[str, Any]:
        """Enable or disable a plugin and optionally set its enabled services."""
        payload: dict[str, Any] = {}
        if enabled is not None:
            payload["enabled"] = enabled
        if services is not None:
            payload["services"] = services
        plugin = urllib.parse.quote(plugin_id, safe="")
        return self._request("PATCH", f"/api/v1/plugins/{plugin}", data=payload)

    def connections(self, plugin_id: str) -> list[dict[str, Any]]:
        """List this caller's saved connections for a plugin."""
        plugin = urllib.parse.quote(plugin_id, safe="")
        return self._request("GET", f"/api/v1/plugins/{plugin}/connections")

    def connect_token(self, plugin_id: str, alias: str, token: str) -> dict[str, Any]:
        """Save a provider token in the server-side vault."""
        plugin = urllib.parse.quote(plugin_id, safe="")
        return self._request(
            "POST",
            f"/api/v1/plugins/{plugin}/connections",
            data={"alias": alias, "access_token": token},
        )

    def start_oauth(
        self, plugin_id: str, alias: str, cli_redirect_port: int | None = None
    ) -> dict[str, Any]:
        """Start a provider OAuth flow and return its authorization URL."""
        plugin = urllib.parse.quote(plugin_id, safe="")
        payload: dict[str, Any] = {"alias": alias}
        if cli_redirect_port is not None:
            payload["cli_redirect_port"] = cli_redirect_port
        return self._request(
            "POST",
            f"/api/v1/plugins/{plugin}/oauth/start",
            data=payload,
        )

    def confirm_oauth(
        self, plugin_id: str, state: str, confirmation: str
    ) -> dict[str, Any]:
        """Finish loopback OAuth using the credential that started the flow."""
        plugin = urllib.parse.quote(plugin_id, safe="")
        return self._request(
            "POST",
            f"/api/v1/plugins/{plugin}/oauth/confirm",
            data={"state": state, "confirmation": confirmation},
        )

    def revoke_connection(self, plugin_id: str, connection_id: str) -> None:
        """Revoke a saved provider connection."""
        plugin = urllib.parse.quote(plugin_id, safe="")
        connection = urllib.parse.quote(connection_id, safe="")
        self._request("DELETE", f"/api/v1/plugins/{plugin}/connections/{connection}")

    def sync_jobs(self) -> list[dict[str, Any]]:
        """List this caller's provider sync jobs."""
        return self._request("GET", "/api/v1/sync-jobs")

    def create_sync_job(
        self,
        connection_id: str,
        service: str,
        sensitivity: str = "private",
        interval_minutes: int = 60,
    ) -> dict[str, Any]:
        """Create a sync job for a saved connection and service."""
        return self._request(
            "POST",
            "/api/v1/sync-jobs",
            data={
                "connection_id": connection_id,
                "service": service,
                "sensitivity": sensitivity,
                "interval_minutes": interval_minutes,
            },
        )

    def run_sync_job(self, job_id: str) -> dict[str, Any]:
        """Queue a sync job for its next worker sweep."""
        job = urllib.parse.quote(job_id, safe="")
        return self._request("POST", f"/api/v1/sync-jobs/{job}/run")

    def delete_sync_job(self, job_id: str) -> None:
        """Stop a sync job while keeping its previously captured sources."""
        job = urllib.parse.quote(job_id, safe="")
        self._request("DELETE", f"/api/v1/sync-jobs/{job}")

    def start_push(self, job_id: str) -> dict[str, Any]:
        """Enable provider push notifications for a sync job."""
        job = urllib.parse.quote(job_id, safe="")
        return self._request("POST", f"/api/v1/sync-jobs/{job}/push")

    def stop_push(self, job_id: str) -> None:
        """Stop provider push notifications for a sync job."""
        job = urllib.parse.quote(job_id, safe="")
        self._request("DELETE", f"/api/v1/sync-jobs/{job}/push")

    def triggers(self) -> list[dict[str, Any]]:
        """List provider watch channels for the selected workspace."""
        return self._request("GET", "/api/v1/triggers")

    def find_tools(self, query: str = "", plugin: str = "") -> list[dict[str, Any]]:
        """Find runnable provider tools available to this caller."""
        return self._request(
            "GET",
            "/api/v1/tools",
            params={"query": query, "plugin": plugin},
        )

    def tool_schema(self, name: str) -> dict[str, Any]:
        """Get a tool's input schema and approval metadata."""
        tool = urllib.parse.quote(name, safe="")
        return self._request("GET", f"/api/v1/tools/{tool}")

    def run_tool(
        self, name: str, connection_id: str, arguments: dict[str, Any]
    ) -> dict[str, Any]:
        """Run a read tool or stage a write for owner approval."""
        detail = self.tool_schema(name)
        if detail.get("risk") == "read":
            tool = urllib.parse.quote(name, safe="")
            return self._request(
                "POST",
                f"/api/v1/tools/{tool}/run",
                data={"connection_id": connection_id, "arguments": arguments},
            )
        return self._request(
            "POST",
            "/api/v1/staged-actions",
            data={
                "tool_name": name,
                "connection_id": connection_id,
                "payload": arguments,
            },
        )

    def tool_calls(self, limit: int = 50) -> list[dict[str, Any]]:
        """List recent tool calls, capped locally to the requested count."""
        rows = self._request("GET", "/api/v1/tool-calls")
        return rows[: max(0, limit)]

    def staged_actions(
        self,
        status: Optional[str] = None,  # noqa: UP045
    ) -> list[dict[str, Any]]:
        """List staged actions, optionally filtering by status locally."""
        rows = self._request("GET", "/api/v1/staged-actions")
        if status is None:
            return rows
        expected = status.upper()
        return [row for row in rows if str(row.get("status", "")).upper() == expected]

    def approve_action(
        self,
        action_id: str,
        payload_sha256: Optional[str] = None,  # noqa: UP045
    ) -> dict[str, Any]:
        """Approve a staged action, optionally pinning its payload digest."""
        action = urllib.parse.quote(action_id, safe="")
        data = (
            {"payload_sha256": payload_sha256} if payload_sha256 is not None else None
        )
        return self._request(
            "POST", f"/api/v1/staged-actions/{action}/approve", data=data
        )

    def reject_action(self, action_id: str) -> dict[str, Any]:
        """Reject a pending staged action."""
        action = urllib.parse.quote(action_id, safe="")
        return self._request("POST", f"/api/v1/staged-actions/{action}/reject")

    def tool_grants(self) -> list[dict[str, Any]]:
        """List grants for provider tools on this caller's connections."""
        return self._request("GET", "/api/v1/tool-grants")

    def grant_tools(
        self, credential_id: str, connection_id: str, tool_names: list[str]
    ) -> list[dict[str, Any]]:
        """Grant an API credential access to selected provider tools."""
        return self._request(
            "POST",
            "/api/v1/tool-grants",
            data={
                "credential_id": credential_id,
                "connection_id": connection_id,
                "tools": tool_names,
            },
        )

    def revoke_grant(self, grant_id: str) -> None:
        """Revoke a provider tool grant."""
        grant = urllib.parse.quote(grant_id, safe="")
        self._request("DELETE", f"/api/v1/tool-grants/{grant}")

    def webhooks(self) -> list[dict[str, Any]]:
        """List webhook triggers for this caller."""
        return self._request("GET", "/api/v1/webhooks")

    def create_webhook(
        self, name: str, channel: str, format: str = "brain"
    ) -> dict[str, Any]:
        """Create a signed webhook; its secret is returned only once."""
        return self._request(
            "POST",
            "/api/v1/webhooks",
            data={"name": name, "channel": channel, "format": format},
        )

    def delete_webhook(self, webhook_id: str) -> None:
        """Disable a webhook trigger."""
        webhook = urllib.parse.quote(webhook_id, safe="")
        self._request("DELETE", f"/api/v1/webhooks/{webhook}")

    def mcp_servers(self) -> list[dict[str, Any]]:
        """List imported MCP servers in this workspace."""
        return self._request("GET", "/api/v1/mcp-servers")

    def mcp_catalog(self) -> dict[str, Any]:
        """List the curated hosted MCP app catalog."""
        return self._request("GET", "/api/v1/mcp-catalog")

    def connect_mcp_catalog(
        self,
        slug: str,
        alias: Optional[str] = None,  # noqa: UP045
    ) -> dict[str, Any]:
        """Start OAuth for a curated hosted MCP app."""
        app = urllib.parse.quote(slug, safe="")
        payload = {"alias": alias} if alias is not None else {}
        return self._request("POST", f"/api/v1/mcp-catalog/{app}/connect", data=payload)

    def plugin_oauth_app(self, plugin_id: str) -> dict[str, Any]:
        """Read the selected workspace's OAuth app metadata for a plugin."""
        plugin = urllib.parse.quote(plugin_id, safe="")
        return self._request("GET", f"/api/v1/plugins/{plugin}/oauth-app")

    def set_plugin_oauth_app(
        self,
        plugin_id: str,
        client_id: str,
        client_secret: Optional[str] = None,  # noqa: UP045
    ) -> dict[str, Any]:
        """Save OAuth app credentials; the server never returns the secret."""
        plugin = urllib.parse.quote(plugin_id, safe="")
        payload: dict[str, Any] = {"client_id": client_id}
        if client_secret is not None:
            payload["client_secret"] = client_secret
        return self._request("PUT", f"/api/v1/plugins/{plugin}/oauth-app", data=payload)

    def delete_plugin_oauth_app(self, plugin_id: str) -> None:
        """Remove a console-managed OAuth app for a plugin."""
        plugin = urllib.parse.quote(plugin_id, safe="")
        self._request("DELETE", f"/api/v1/plugins/{plugin}/oauth-app")

    def enable_mcp_server_tools(self, server_id: str, scope: str) -> dict[str, Any]:
        """Enable eligible pending-review tools in bulk."""
        server = urllib.parse.quote(server_id, safe="")
        return self._request(
            "POST",
            f"/api/v1/mcp-servers/{server}/tools/enable",
            data={"scope": scope},
        )

    def add_mcp_server(
        self, name: str, slug: str, url: str, auth_type: str
    ) -> dict[str, Any]:
        """Import a remote MCP server for administrator review."""
        return self._request(
            "POST",
            "/api/v1/mcp-servers",
            data={
                "name": name,
                "slug": slug,
                "url": url,
                "auth_type": auth_type,
            },
        )

    def refresh_mcp_server(self, server_id: str) -> dict[str, Any]:
        """Refresh a server's remote tool definitions."""
        server = urllib.parse.quote(server_id, safe="")
        return self._request("POST", f"/api/v1/mcp-servers/{server}/refresh")

    def set_mcp_tool(
        self,
        server_id: str,
        tool_id: str,
        status: Optional[str] = None,  # noqa: UP045
        risk: Optional[str] = None,  # noqa: UP045
    ) -> dict[str, Any]:
        """Review an MCP tool's status or risk classification."""
        server = urllib.parse.quote(server_id, safe="")
        tool = urllib.parse.quote(tool_id, safe="")
        data: dict[str, Any] = {}
        if status is not None:
            data["status"] = status
        if risk is not None:
            data["risk"] = risk
        return self._request(
            "PATCH",
            f"/api/v1/mcp-servers/{server}/tools/{tool}",
            data=data,
        )

    def delete_mcp_server(self, server_id: str) -> None:
        """Disable a remote MCP server and revoke its connections."""
        server = urllib.parse.quote(server_id, safe="")
        self._request("DELETE", f"/api/v1/mcp-servers/{server}")

    def tool_policies(self) -> list[dict[str, Any]]:
        """List workspace provider-tool policy rules."""
        return self._request("GET", "/api/v1/tool-policies")

    def create_tool_policy(
        self,
        tool_pattern: str,
        effect: str,
        recipient_domains: Optional[list[str]] = None,  # noqa: UP045
        applies_to: str = "all",
        enabled: bool = True,
        name: Optional[str] = None,  # noqa: UP045
    ) -> dict[str, Any]:
        """Create a provider-tool rule; defaults its display name to the pattern."""
        return self._request(
            "POST",
            "/api/v1/tool-policies",
            data={
                "name": name or tool_pattern,
                "tool_pattern": tool_pattern,
                "effect": effect,
                "recipient_domains": recipient_domains,
                "applies_to": applies_to,
                "enabled": enabled,
            },
        )

    def delete_tool_policy(self, policy_id: str) -> None:
        """Delete a provider-tool policy rule."""
        policy = urllib.parse.quote(policy_id, safe="")
        self._request("DELETE", f"/api/v1/tool-policies/{policy}")

    def get_profile(
        self,
        limit: int = 25,
        user_id: Optional[str] = None,  # noqa: UP045
    ) -> dict[str, Any]:
        """Read the workspace's maintained owner profile (static + dynamic)."""
        params: dict[str, Any] = {"limit": limit}
        if user_id:
            params["user_id"] = user_id
        return self._request("GET", "/api/v1/profile", params=params)

    def rebuild_profile(
        self,
        limit: int = 25,
        user_id: Optional[str] = None,  # noqa: UP045
    ) -> dict[str, Any]:
        """Rebuild the workspace's maintained owner profile from approved canonical knowledge."""
        params: dict[str, Any] = {"limit": limit}
        if user_id:
            params["user_id"] = user_id
        return self._request("POST", "/api/v1/profile/rebuild", params=params)

    def model_providers(self) -> list[dict[str, Any]]:
        """List the workspace's model providers in fallback order."""
        return self._request("GET", "/api/v1/model-providers")

    def add_model_provider(
        self,
        name: str,
        base_url: str,
        model: str,
        api_keys: list[str] | None = None,
        kind: str = "openai_chat",
    ) -> dict[str, Any]:
        """Append a model endpoint to the fallback chain; keys go to the vault."""
        return self._request(
            "POST",
            "/api/v1/model-providers",
            data={
                "name": name,
                "kind": kind,
                "base_url": base_url,
                "model": model,
                "api_keys": api_keys or [],
            },
        )

    def local_agents(self) -> list[dict[str, Any]]:
        """Coding agents installed next to a local Brain, and whether each is signed in."""
        return self._request("GET", "/api/v1/model-providers/local-agents")

    def update_model_provider(self, provider_id: str, **changes: Any) -> dict[str, Any]:
        provider = urllib.parse.quote(provider_id, safe="")
        return self._request(
            "PATCH", f"/api/v1/model-providers/{provider}", data=changes
        )

    def delete_model_provider(self, provider_id: str) -> None:
        provider = urllib.parse.quote(provider_id, safe="")
        self._request("DELETE", f"/api/v1/model-providers/{provider}")

    def order_model_providers(self, provider_ids: list[str]) -> list[dict[str, Any]]:
        """Set the fallback order; every provider id must be listed once."""
        return self._request(
            "PUT",
            "/api/v1/model-providers/order",
            data={"provider_ids": provider_ids},
        )

    def add_model_provider_key(
        self, provider_id: str, api_key: str, label: str = ""
    ) -> dict[str, Any]:
        provider = urllib.parse.quote(provider_id, safe="")
        return self._request(
            "POST",
            f"/api/v1/model-providers/{provider}/keys",
            data={"api_key": api_key, "label": label},
        )

    def delete_model_provider_key(self, provider_id: str, key_id: str) -> None:
        provider = urllib.parse.quote(provider_id, safe="")
        key = urllib.parse.quote(key_id, safe="")
        self._request("DELETE", f"/api/v1/model-providers/{provider}/keys/{key}")

    def test_model_provider(self, provider_id: str) -> dict[str, Any]:
        provider = urllib.parse.quote(provider_id, safe="")
        return self._request("POST", f"/api/v1/model-providers/{provider}/test")

    def vault_status(self) -> dict[str, Any]:
        """Return key identifiers and encrypted-entry counts, never key material."""
        return self._request("GET", "/api/v1/admin/vault/status")

    def __enter__(self) -> Self:
        return self

    def __exit__(self, exc_type: object, exc_val: object, exc_tb: object) -> None:
        pass


BrainClient = Brain
