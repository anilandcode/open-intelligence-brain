"""Remove a redacted source's wording from stored agent runs and jobs.

Sources, spans and revisions stay as immutable evidence behind the read scope.
Runs, checkpoints and artifacts are unreviewed copies with no scope of their own,
so their text is overwritten.
"""

import json
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from .models import (
    AgentRun,
    Job,
    JobArtifact,
    JobCheckpoint,
    Knowledge,
    KnowledgeRevision,
    Proposal,
    RunAttempt,
    Source,
    SourceSpan,
    SourceVersion,
    now_utc,
)

REDACTED = "[redacted]"
# Shorter wording is too common to match inside other text.
_MIN_MATCH = 12
# Stored copies can be clipped, so match on the head of long wording.
_MATCH_HEAD = 160


def _normalize(text: str) -> str:
    return " ".join(text.split()).lower().rstrip(".!?")


class _Matcher:
    def __init__(self, ids: set[str], wording: set[str]) -> None:
        self.ids = ids
        normalized = {_normalize(text) for text in wording if text}
        self.exact = normalized - {""}
        self.parts = {text[:_MATCH_HEAD] for text in normalized if len(text) >= _MIN_MATCH}

    def hits(self, value: Any) -> bool:
        if isinstance(value, dict):
            return any(self.hits(key) or self.hits(item) for key, item in value.items())
        if isinstance(value, list):
            return any(self.hits(item) for item in value)
        if not isinstance(value, str):
            return False
        text = _normalize(value)
        return (
            text in self.exact
            or any(record_id in value for record_id in self.ids)
            or any(part in text for part in self.parts)
        )

    def scrub(self, value: Any) -> Any:
        if isinstance(value, dict):
            return {key: self.scrub(item) for key, item in value.items() if not self.hits(str(key))}
        if isinstance(value, list):
            return [self.scrub(item) for item in value]
        return REDACTED if self.hits(value) else value


def _matcher(db: Session, source: Source) -> _Matcher:
    items = list(db.scalars(select(Knowledge).where(Knowledge.source_id == source.id)))
    ids = {source.id, *(item.id for item in items)}
    rows: list = [*items]
    rows += db.scalars(
        select(KnowledgeRevision).where(
            or_(
                KnowledgeRevision.source_id == source.id,
                KnowledgeRevision.knowledge_id.in_([item.id for item in items]),
            )
        )
    )
    rows += db.scalars(select(Proposal).where(Proposal.source_id == source.id))
    wording = {text for row in rows for text in (row.statement, row.source_excerpt)}
    versions = select(SourceVersion.id).where(SourceVersion.source_id == source.id)
    wording.update(
        db.scalars(select(SourceSpan.text).where(SourceSpan.source_version_id.in_(versions)))
    )
    wording.add(source.content)
    return _Matcher(ids, wording)


def _scrub_runs(db: Session, workspace_id: str, matcher: _Matcher) -> set[str]:
    """Discard the whole tree of any run that used the source.

    Its drafts and verdicts may paraphrase the evidence, so matching single
    strings is not enough. An unfinished tree is cancelled, which stops its
    worker from writing the wording back.
    """
    trees: dict[str, list[tuple[AgentRun, list[RunAttempt]]]] = {}
    for run in db.scalars(select(AgentRun).where(AgentRun.workspace_id == workspace_id)):
        attempts = list(db.scalars(select(RunAttempt).where(RunAttempt.run_id == run.id)))
        trees.setdefault(run.root_run_id or run.id, []).append((run, attempts))
    now = now_utc()
    affected: set[str] = set()
    for root_id, tree in trees.items():
        stored = [
            text
            for run, attempts in tree
            for text in (
                run.question,
                json.loads(run.input_json or "{}"),
                json.loads(run.output_json or "{}"),
                *(json.loads(attempt.steps_json or "[]") for attempt in attempts),
                *(attempt.detail for attempt in attempts),
            )
        ]
        if not matcher.hits(stored):
            continue
        affected.add(root_id)
        for run, attempts in tree:
            run.question = matcher.scrub(run.question)
            run.input_json = "{}"
            if json.loads(run.output_json or "{}"):
                run.output_json = json.dumps({"redacted": True})
            if run.status in ("pending", "running"):
                run.status = "cancelled"
                run.stop_reason = "source_redacted"
                run.leased_by = None
                run.lease_expires_at = None
                run.finished_at = now
                run.updated_at = now
            for attempt in attempts:
                attempt.steps_json = "[]"
                attempt.detail = matcher.scrub(attempt.detail)
                if attempt.status == "running":
                    attempt.status = "cancelled"
                    attempt.finished_at = now
    return affected


def _scrub_jobs(db: Session, workspace_id: str, matcher: _Matcher, run_ids: set[str]) -> None:
    jobs = select(Job.id).where(Job.workspace_id == workspace_id)
    for job in db.scalars(select(Job).where(Job.workspace_id == workspace_id)):
        job.title = matcher.scrub(job.title)
        job.goal = matcher.scrub(job.goal)
    published: set[tuple[str, int]] = set()
    for checkpoint in db.scalars(select(JobCheckpoint).where(JobCheckpoint.job_id.in_(jobs))):
        checkpoint.summary = matcher.scrub(checkpoint.summary)
        state = json.loads(checkpoint.state_json or "{}")
        # A discarded run's drafts go too, even where they paraphrase the source.
        if state.get("metadata", {}).get("agent_run_id") in run_ids:
            published.add((checkpoint.job_id, checkpoint.version))
            state["open_questions"] = []
            state["unreviewed_drafts"] = []
        checkpoint.state_json = json.dumps(matcher.scrub(state), ensure_ascii=False)
    for artifact in db.scalars(select(JobArtifact).where(JobArtifact.job_id.in_(jobs))):
        if (artifact.job_id, artifact.checkpoint_version) in published:
            artifact.content = REDACTED
        artifact.title = matcher.scrub(artifact.title)
        artifact.content = matcher.scrub(artifact.content)
        artifact.uri = matcher.scrub(artifact.uri)


def scrub_redacted_source(db: Session, source: Source) -> None:
    """Overwrite copies of the source's wording; the caller commits."""
    matcher = _matcher(db, source)
    run_ids = _scrub_runs(db, source.workspace_id, matcher)
    _scrub_jobs(db, source.workspace_id, matcher, run_ids)
