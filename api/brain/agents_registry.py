"""Built-in agents, their declared capabilities, and the deterministic router.

An agent here is a bounded, read-only plan over approved knowledge. None of
them holds an approval capability, writes canonical knowledge, or performs an
external write: the registry refuses a definition that declares a tool class
outside `ALLOWED_TOOL_CLASSES`, and a provider write can only ever be staged
for a person through `StagedAction`.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from threading import Lock

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .access import SENSITIVITY_RANK, ReadScope
from .answers import supported, write_answer
from .models import AgentDefinition, Knowledge, Source, new_id, now_utc
from .services import (
    grounded_candidates,
    is_expired,
    knowledge_is_stale,
    latest_source_version,
)

ORCHESTRATOR = "orchestrator"
# What an agent may do. Approval and canonical writes are deliberately absent,
# and an external write exists only as a staged action a person approves.
ALLOWED_TOOL_CLASSES = frozenset({"knowledge_read", "job_draft", "staged_external_write"})
FORBIDDEN_TOOL_CLASSES = frozenset({"approval", "canonical_write", "external_write"})
# Steps an outside worker may take. Verification always stays built in, so a
# worker's draft is checked by code the workspace runs itself.
EXTERNAL_AGENTS = ("researcher", "summarizer")
EVIDENCE_PER_QUESTION = 3
MAX_SUB_QUESTIONS = 4


class BudgetExhausted(Exception):
    def __init__(self, budget: str):
        super().__init__(f"{budget} budget exhausted")
        self.budget = budget


class BudgetLedger:
    """What is left of a run's step and spend budgets, shared by sub-runs that
    execute at the same time so together they cannot overspend it."""

    def __init__(self, steps: int, spend: int):
        self._lock = Lock()
        self.steps = steps
        self.spend = spend

    def charge(self, cost: int) -> None:
        with self._lock:
            if self.steps <= 0:
                raise BudgetExhausted("step")
            if cost > self.spend:
                raise BudgetExhausted("spend")
            self.steps -= 1
            self.spend -= cost


class RunContext:
    """Charges every step against the run's step, time and spend budgets."""

    def __init__(
        self,
        *,
        step_budget: int,
        spend_budget: int,
        deadline_passed: Callable[[], bool],
        ledger: BudgetLedger | None = None,
    ):
        self.step_budget = step_budget
        self.spend_budget = spend_budget
        self.deadline_passed = deadline_passed
        self.ledger = ledger
        self.steps: list[dict] = []
        self.spend = 0

    def step(self, tool: str, summary: str, cost: int = 0) -> None:
        if self.deadline_passed():
            raise BudgetExhausted("time")
        if len(self.steps) >= self.step_budget:
            raise BudgetExhausted("step")
        if self.spend + cost > self.spend_budget:
            raise BudgetExhausted("spend")
        if self.ledger is not None:
            self.ledger.charge(cost)
        self.spend += cost
        self.steps.append({"tool": tool, "summary": summary[:400], "cost": cost})


@dataclass(frozen=True)
class BuiltinAgent:
    key: str
    version: int
    name: str
    description: str
    capabilities: tuple[str, ...]
    tool_classes: tuple[str, ...]
    step_budget: int
    run: Callable[[Session, ReadScope, str, dict, RunContext], dict]
    requires: tuple[str, ...] = field(default=())


_SPLIT = re.compile(
    r"\?\s+|;\s+|\n+|\s+and\s+(?=(?:what|who|when|where|which|how|why|is|are|does|do|did|can|"
    r"should)\b)",
    re.IGNORECASE,
)


# Instructions to the agent, not words the evidence should contain.
_INSTRUCTION = re.compile(
    r"^(?:please\s+)?(?:summari[sz]e|recap|draft|write|prepare|find|look ?up|list|search(?:\s+for)?|"
    r"give me|tell me|explain|describe)\b\s*(?:a |an |the )?"
    r"(?:(?:brief|hand ?off|summary|recap|digest|evidence|sources?)\s+(?:for|of|on|about)\s+)?",
    re.IGNORECASE,
)


def decompose(question: str) -> list[str]:
    """Split a multi-part brief into the questions it actually asks."""
    parts = [
        _INSTRUCTION.sub("", part.strip(" ?."), count=1).strip() or part.strip(" ?.")
        for part in _SPLIT.split(question)
        if part and part.strip(" ?.")
    ]
    unique = list(dict.fromkeys(part for part in parts if len(part) >= 8))
    return unique[:MAX_SUB_QUESTIONS] or [question.strip()]


def _evidence(db: Session, scope: ReadScope, item: Knowledge) -> dict | None:
    """A citation the caller may read, pinned to the revision and source version."""
    if is_expired(item) or knowledge_is_stale(db, item):
        return None
    source = db.scalar(scope.apply(select(Source).where(Source.id == item.source_id), Source))
    latest = latest_source_version(db, item.source_id)
    if source is None or latest is None:
        return None
    return {
        "knowledge_id": item.id,
        "version": item.version,
        "statement": item.statement,
        "source_id": source.id,
        "source_title": source.title,
        "source_version_id": latest.id,
        "excerpt": item.source_excerpt,
    }


def run_researcher(
    db: Session, scope: ReadScope, question: str, payload: dict, ctx: RunContext
) -> dict:
    """Collect grounded evidence per sub-question; abstain when none answers."""
    evidence: dict[str, dict] = {}
    findings = []
    for part in decompose(question):
        _, answering = grounded_candidates(db, scope, part)
        cited = []
        for item in answering[:EVIDENCE_PER_QUESTION]:
            row = evidence.get(item.id) or _evidence(db, scope, item)
            if row:
                evidence[item.id] = row
                cited.append(item.id)
        ctx.step(
            "search_knowledge",
            f"{len(cited)} grounded item(s) for: {part}",
            cost=len(part) + sum(len(evidence[i]["statement"]) for i in cited),
        )
        findings.append({"question": part, "knowledge_ids": cited, "abstained": not cited})
    return {
        "question": question,
        "sub_questions": findings,
        "evidence": list(evidence.values()),
        "abstained": not evidence,
    }


def merge_research(question: str, parts: list[dict]) -> dict:
    """Join the results of sub-runs that each researched one sub-question."""
    evidence: dict[str, dict] = {}
    findings = []
    for part in parts:
        findings.extend(part.get("sub_questions") or [])
        for row in part.get("evidence") or []:
            evidence.setdefault(row["knowledge_id"], row)
    return {
        "question": question,
        "sub_questions": findings,
        "evidence": list(evidence.values()),
        "abstained": not evidence,
    }


def _readable(db: Session, scope: ReadScope, ids: list[str]) -> dict[str, Knowledge]:
    if not ids:
        return {}
    rows = db.scalars(scope.apply(select(Knowledge).where(Knowledge.id.in_(ids)), Knowledge))
    return {row.id: row for row in rows}


def _draft(claims: list[dict]) -> str:
    return "\n".join(f"- {claim['text']} [{', '.join(claim['knowledge_ids'])}]" for claim in claims)


def run_summarizer(
    db: Session, scope: ReadScope, question: str, payload: dict, ctx: RunContext
) -> dict:
    """Turn evidence into a cited handoff draft. Every claim names its items."""
    research = payload.get("researcher") or {}
    evidence = research.get("evidence") or []
    open_questions = [
        part["question"] for part in research.get("sub_questions", []) if part.get("abstained")
    ]
    if not evidence:
        ctx.step("draft", "No evidence to summarize; abstaining.")
        return {
            "abstained": True,
            "claims": [],
            "draft": "No approved evidence answers this yet.",
            "open_questions": open_questions,
            "evidence": [],
            "written_by": "none",
        }
    items = _readable(db, scope, [row["knowledge_id"] for row in evidence])
    cost = sum(len(row["statement"]) for row in evidence)
    written = write_answer(question, list(items.values()))
    if written and written.sentences:
        claims = [
            {"text": sentence.text, "knowledge_ids": list(sentence.knowledge_ids)}
            for sentence in written.sentences
        ]
        writer = "model"
    else:
        # No model, or nothing it wrote could be traced: quote the approved wording.
        claims = [
            {"text": row["statement"], "knowledge_ids": [row["knowledge_id"]]} for row in evidence
        ]
        writer = "deterministic"
    ctx.step("draft", f"Drafted {len(claims)} cited claim(s) ({writer}).", cost=cost)
    return {
        "abstained": False,
        "claims": claims,
        "draft": _draft(claims),
        "open_questions": open_questions,
        "evidence": evidence,
        "written_by": writer,
    }


def run_verifier(
    db: Session, scope: ReadScope, question: str, payload: dict, ctx: RunContext
) -> dict:
    """Re-check every claim against the evidence as it stands now."""
    summary = payload.get("summarizer") or {}
    pinned = {row["knowledge_id"]: row for row in summary.get("evidence") or []}
    checked = []
    for claim in summary.get("claims") or []:
        ids = [str(value) for value in claim.get("knowledge_ids") or []]
        current = _readable(db, scope, ids)
        status = "verified"
        if not ids or any(i not in current for i in ids):
            status = "missing"
        elif any(i.status != "canonical" or i.valid_to is not None for i in current.values()):
            status = "superseded"
        elif any(is_expired(item) for item in current.values()):
            status = "expired"
        elif any(knowledge_is_stale(db, item) for item in current.values()):
            status = "stale"
        elif any(i in pinned and pinned[i]["version"] != current[i].version for i in ids):
            status = "changed"
        elif not supported(str(claim.get("text", "")), list(current.values())):
            status = "unsupported"
        ctx.step(
            "verify_claim",
            f"{status}: {str(claim.get('text', ''))[:160]}",
            cost=len(str(claim.get("text", ""))),
        )
        checked.append({"text": claim.get("text", ""), "knowledge_ids": ids, "status": status})
    verified = [claim for claim in checked if claim["status"] == "verified"]
    if not checked:
        verdict = "abstained"
        ctx.step("verify_claim", "Nothing to verify.")
    elif len(verified) == len(checked):
        verdict = "pass"
    else:
        verdict = "partial" if verified else "fail"
    used = {i for claim in verified for i in claim["knowledge_ids"]}
    return {
        "verdict": verdict,
        "claims": checked,
        "verified_draft": _draft(verified) if verified else "",
        "evidence": [row for i, row in pinned.items() if i in used],
        "open_questions": summary.get("open_questions") or [],
    }


BUILTIN_AGENTS: dict[str, BuiltinAgent] = {
    agent.key: agent
    for agent in (
        BuiltinAgent(
            key="researcher",
            version=1,
            name="Researcher",
            description="Finds approved evidence for each part of a question and abstains "
            "when nothing answers it.",
            capabilities=("grounded_evidence", "abstention", "question_decomposition"),
            tool_classes=("knowledge_read",),
            step_budget=MAX_SUB_QUESTIONS,
            run=run_researcher,
        ),
        BuiltinAgent(
            key="summarizer",
            version=1,
            name="Summarizer",
            description="Writes a handoff draft in which every claim cites the approved "
            "items it relies on. The draft is unreviewed working state.",
            capabilities=("cited_draft", "handoff"),
            tool_classes=("knowledge_read", "job_draft"),
            step_budget=2,
            run=run_summarizer,
            requires=("researcher",),
        ),
        BuiltinAgent(
            key="verifier",
            version=1,
            name="Verifier",
            description="Checks each claim against current evidence and drops what is "
            "missing, superseded, expired, stale, changed or unsupported.",
            capabilities=("claim_verification", "staleness_check"),
            tool_classes=("knowledge_read",),
            step_budget=16,
            run=run_verifier,
            requires=("researcher", "summarizer"),
        ),
    )
}
PIPELINE = ("researcher", "summarizer", "verifier")


def validate_tool_classes(tool_classes: tuple[str, ...] | list[str]) -> None:
    refused = [name for name in tool_classes if name not in ALLOWED_TOOL_CLASSES]
    if refused:
        raise ValueError(f"Agents cannot hold these tool classes: {', '.join(sorted(refused))}")


for _agent in BUILTIN_AGENTS.values():
    validate_tool_classes(_agent.tool_classes)


def _definitions(db: Session, workspace_id: str) -> dict[tuple[str, int], AgentDefinition]:
    return {
        (row.key, row.version): row
        for row in db.scalars(
            select(AgentDefinition).where(AgentDefinition.workspace_id == workspace_id)
        )
    }


def ensure_builtin_agents(db: Session, workspace_id: str) -> dict[str, AgentDefinition]:
    """Mirror the current built-in versions into the workspace registry."""
    rows = _definitions(db, workspace_id)
    missing = [a for a in BUILTIN_AGENTS.values() if (a.key, a.version) not in rows]
    if missing:
        try:
            with db.begin_nested():
                for agent in missing:
                    previous = max(
                        (r for (key, _), r in rows.items() if key == agent.key),
                        key=lambda r: r.version,
                        default=None,
                    )
                    db.add(
                        AgentDefinition(
                            id=new_id("agd"),
                            workspace_id=workspace_id,
                            key=agent.key,
                            version=agent.version,
                            name=agent.name,
                            description=agent.description,
                            capabilities_json=json.dumps(agent.capabilities),
                            tool_classes_json=json.dumps(agent.tool_classes),
                            step_budget=agent.step_budget,
                            # A new version inherits the admin's switch and ceiling.
                            enabled=previous.enabled if previous else True,
                            external_allowed=(
                                agent.key in EXTERNAL_AGENTS
                                and (previous.external_allowed if previous else True)
                            ),
                            max_sensitivity=previous.max_sensitivity if previous else "private",
                            created_at=now_utc(),
                            updated_at=now_utc(),
                        )
                    )
        except IntegrityError:
            # Another request registered them first.
            pass
        rows = _definitions(db, workspace_id)
    return {agent.key: rows[(agent.key, agent.version)] for agent in BUILTIN_AGENTS.values()}


def lowest_sensitivity(*ceilings: str | None) -> str:
    """The strictest of several ceilings. None means that party adds no limit."""
    named = [value for value in ceilings if value is not None]
    return min(named, key=lambda value: SENSITIVITY_RANK[value]) if named else "private"


@dataclass(frozen=True)
class Route:
    plan: tuple[str, ...]
    rule: str
    reason: str
    fallbacks: tuple[str, ...] = ()

    def record(self, requested: str) -> dict:
        return {
            "requested": requested,
            "plan": list(self.plan),
            "rule": self.rule,
            "reason": self.reason,
            "fallbacks": list(self.fallbacks),
        }


class RouteRefused(Exception):
    pass


_SUMMARY_WORDS = re.compile(r"\b(summar\w*|brief|hand ?off|recap|digest)\b", re.IGNORECASE)
_LOOKUP_WORDS = re.compile(r"\b(find|look ?up|list|search|evidence for|sources? for)\b", re.I)


def route(requested: str, question: str, enabled: dict[str, bool]) -> Route:
    """Choose the agents for a request by fixed rules, and say why.

    The plan is decided once at dispatch and stored, so a later rule change
    never re-labels what an earlier run was told to do.
    """
    if requested == "auto":
        if _LOOKUP_WORDS.search(question) and not _SUMMARY_WORDS.search(question):
            plan, rule = ("researcher",), "lookup"
            reason = "The request asks for evidence only."
        else:
            plan, rule = PIPELINE, "default_pipeline"
            reason = "Research, draft and verify is the default for an open request."
    elif requested == "pipeline":
        plan, rule, reason = PIPELINE, "explicit_pipeline", "The caller asked for the pipeline."
    elif requested in BUILTIN_AGENTS:
        agent = BUILTIN_AGENTS[requested]
        plan, rule = (*agent.requires, requested), "explicit_agent"
        reason = f"The caller asked for {agent.name}."
        if agent.requires:
            reason += f" It needs output from: {', '.join(agent.requires)}."
    else:
        raise RouteRefused(f"Unknown agent '{requested}'")
    fallbacks = []
    kept = []
    for key in plan:
        if enabled.get(key, False):
            kept.append(key)
        elif key == "researcher":
            raise RouteRefused("The Researcher is disabled, so no agent can gather evidence")
        elif key == "summarizer":
            raise_if = "verifier" in plan and requested in ("verifier",)
            if raise_if:
                raise RouteRefused("The Verifier needs a Summarizer draft, which is disabled")
            fallbacks.append("summarizer_disabled: returning evidence without a draft")
            break
        else:
            fallbacks.append(f"{key}_disabled: the draft is returned unverified")
    return Route(tuple(kept), rule, reason, tuple(fallbacks))
