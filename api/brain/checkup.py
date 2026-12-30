"""Going back over approved knowledge, one item at a time.

Approval in bulk, or by an earlier and cruder sentence splitter, leaves items
nobody has really read. This module lists them, worst wording first, and holds
the one decision the console was missing: retiring an item.

- **Keep** is `services.mark_reviewed`.
- **Fix** is `services.supersede_knowledge`, which adds a revision.
- **Retire** (here) takes an item out of search, answers and agent context
  while keeping the row, its revisions and its evidence, so it can be restored.

Nothing here decides anything: problems and suggested wording only help the
person who does.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Literal

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from .access import ReadScope, WorkspaceAccess
from .extraction import (
    has_url_cutoff,
    is_heading_or_label,
    is_low_value_fragment,
    is_task_fragment,
    non_claim_reasons,
    readable_statement,
    sentence_spans,
)
from .models import Knowledge, KnowledgeRevision, SourceSpan, SourceVersion
from .retrieval import sync_fts_update
from .schemas import CleanupItemRead, CleanupReportRead
from .services import audit

CUT_OFF = "cut_off"
FORMATTING = "formatting"
SHORT = "short"
_NON_REPLACEABLE = frozenset({"open_question", "prompt_instruction", "link_only", "task_fragment"})
_REPAIRABLE = frozenset({"url_cutoff", CUT_OFF, FORMATTING})
_TERMINAL = re.compile(r"""[.!]["'”’)]*$""")
_CLOSING_QUOTES = re.compile(r"""["'”’]+""")
_RAW_MARKS = re.compile(r"`{2,}|~~")
_TODO_LINE = re.compile(r"^\s*(?:[-*+]\s+)?to[ -]?do\s*:", re.I)


@dataclass(frozen=True)
class CheckupItem:
    item: Knowledge
    problems: list[str] = field(default_factory=list)
    # The whole sentence the item was cut from, without Markdown marks.
    # Offered for editing, never applied.
    suggestion: str | None = None


@dataclass(frozen=True)
class Checkup:
    remaining: int
    kept: int
    retired: int
    items: list[CheckupItem]


@dataclass(frozen=True)
class CleanupItem:
    item: Knowledge
    reasons: list[str]
    recommended_action: Literal["retire", "supersede"]
    suggestion: str | None


@dataclass(frozen=True)
class CleanupReport:
    scanned: int
    flagged: int
    by_reason: dict[str, int]
    items: list[CleanupItem]


def wording_problems(statement: str, before: str, after: str) -> list[str]:
    """What is visibly wrong with an item's wording.

    `before` and `after` are the source characters either side of its evidence.
    A letter or slash straight after it means the splitter stopped inside a
    link or name; a full stop straight before it means it began inside one.
    """
    problems = []
    if re.match(r"[\w/]", after) or before in (".", "?", "!"):
        problems.append(CUT_OFF)
    if readable_statement(statement) != re.sub(r"\s+", " ", statement).strip() or (
        statement.count("|") >= 2
    ):
        problems.append(FORMATTING)
    if len(statement.split()) < 6:
        problems.append(SHORT)
    return problems


def _suggest(content: str, start: int, statement: str) -> str | None:
    continuation = None
    for begin, end, text in sentence_spans(content):
        if begin <= start < end:
            suffix = content[start:end]
            if (
                begin < start
                and content[start - 1] in ".!?"
                and _CLOSING_QUOTES.fullmatch(suffix)
                and statement.startswith(suffix)
            ):
                continuation = readable_statement(statement[len(suffix) :])
                if not continuation:
                    return None
                tail = content[end:]
                start = end + len(tail) - len(tail.lstrip())
                continue
            wording = readable_statement(text)
            if continuation is not None and not wording.startswith(continuation):
                return None
            return wording if wording != statement and 3 <= len(wording) <= 5_000 else None
    return None


def build_checkup(db: Session, scope: ReadScope, limit: int = 20) -> Checkup:
    """Approved items no person has confirmed since approval, worst wording first."""
    now = datetime.now(UTC)
    unexpired = or_(Knowledge.expires_at.is_(None), Knowledge.expires_at > now)

    def count(*where) -> int:
        return db.scalar(scope.apply(select(func.count(Knowledge.id)).where(*where), Knowledge))

    unchecked = (
        Knowledge.status == "canonical",
        Knowledge.last_reviewed_at.is_(None),
        unexpired,
    )
    rows = db.execute(
        scope.apply(
            select(
                Knowledge,
                SourceSpan.source_version_id,
                SourceSpan.start_offset,
                func.substr(SourceVersion.content, SourceSpan.start_offset, 1),
                func.substr(SourceVersion.content, SourceSpan.end_offset + 1, 1),
            )
            .outerjoin(
                KnowledgeRevision,
                (KnowledgeRevision.knowledge_id == Knowledge.id)
                & (KnowledgeRevision.revision == Knowledge.version),
            )
            .outerjoin(SourceSpan, SourceSpan.id == KnowledgeRevision.source_span_id)
            .outerjoin(SourceVersion, SourceVersion.id == SourceSpan.source_version_id)
            .where(*unchecked),
            Knowledge,
        )
    ).all()
    found = [
        (item, wording_problems(item.statement, before or "", after or ""), version_id, start)
        for item, version_id, start, before, after in rows
    ]
    found.sort(key=lambda row: (CUT_OFF not in row[1], -len(row[1]), row[0].approved_at, row[0].id))
    page = found[:limit]
    needed = {version_id for _, problems, version_id, _ in page if problems and version_id}
    contents: dict[str, str] = {}
    if needed:
        contents = {
            version_id: content
            for version_id, content in db.execute(
                select(SourceVersion.id, SourceVersion.content).where(SourceVersion.id.in_(needed))
            ).all()
        }
    return Checkup(
        remaining=len(found),
        kept=count(
            Knowledge.status == "canonical",
            Knowledge.last_reviewed_at.is_not(None),
            unexpired,
        ),
        retired=count(Knowledge.status == "retired"),
        items=[
            CheckupItem(
                item,
                problems,
                _suggest(contents[version_id], start, item.statement)
                if version_id in contents
                else None,
            )
            for item, problems, version_id, start in page
        ],
    )


def cleanup_reasons(statement: str, kind: str, before: str = "", after: str = "") -> list[str]:
    reasons = non_claim_reasons(statement)
    if kind == "question" and "open_question" not in reasons:
        reasons.append("open_question")
    problems = wording_problems(statement, before, after)
    if has_url_cutoff(statement, before, after):
        reasons.append("url_cutoff")
    if CUT_OFF in problems or (re.match(r"[\w/]", before) and re.match(r"\w", statement.lstrip())):
        reasons.append(CUT_OFF)
    if is_task_fragment(statement) or _TODO_LINE.match(statement):
        reasons.append("task_fragment")
    if is_heading_or_label(statement):
        reasons.append("heading_or_label")
    if FORMATTING in problems or _RAW_MARKS.search(statement):
        reasons.append(FORMATTING)
    if not reasons and is_low_value_fragment(statement):
        reasons.append("low_value_fragment")
    return reasons


def build_cleanup_report(
    db: Session, scope: ReadScope, limit: int = 100, *, include_reviewed: bool = True
) -> CleanupReport:
    """Audit active wording without changing approval, review, usage or audit history."""
    criteria = [
        Knowledge.status == "canonical",
        or_(Knowledge.expires_at.is_(None), Knowledge.expires_at > datetime.now(UTC)),
    ]
    if not include_reviewed:
        criteria.append(Knowledge.last_reviewed_at.is_(None))
    rows = db.execute(
        scope.apply(
            select(
                Knowledge,
                SourceVersion.id,
                SourceSpan.start_offset,
                func.substr(SourceVersion.content, SourceSpan.start_offset, 1),
                func.substr(SourceVersion.content, SourceSpan.end_offset + 1, 64),
            )
            .outerjoin(
                KnowledgeRevision,
                (KnowledgeRevision.knowledge_id == Knowledge.id)
                & (KnowledgeRevision.revision == Knowledge.version),
            )
            .outerjoin(SourceSpan, SourceSpan.id == KnowledgeRevision.source_span_id)
            .outerjoin(
                SourceVersion,
                (SourceVersion.id == SourceSpan.source_version_id)
                & (SourceVersion.id == KnowledgeRevision.source_version_id)
                & (SourceVersion.source_id == Knowledge.source_id),
            )
            .where(*criteria),
            Knowledge,
        )
    ).all()
    flagged = []
    by_reason: Counter[str] = Counter()
    for item, version_id, start, before, after in rows:
        if (
            (before or after)
            and item.version > 1
            and readable_statement(item.statement) != readable_statement(item.source_excerpt)
        ):
            before = after = None
        reasons = cleanup_reasons(item.statement, item.type, before or "", after or "")
        if reasons:
            flagged.append((item, reasons, version_id, start))
            by_reason.update(reasons)
    flagged.sort(
        key=lambda row: (
            not {"url_cutoff", CUT_OFF}.intersection(row[1]),
            -len(row[1]),
            row[0].approved_at,
            row[0].id,
        )
    )
    page = flagged[:limit]

    def may_supersede(reasons: list[str]) -> bool:
        return bool(_REPAIRABLE.intersection(reasons)) and not _NON_REPLACEABLE.intersection(
            reasons
        )

    needed = {
        version_id for _, reasons, version_id, _ in page if version_id and may_supersede(reasons)
    }
    contents = (
        dict(
            db.execute(
                select(SourceVersion.id, SourceVersion.content).where(SourceVersion.id.in_(needed))
            ).all()
        )
        if needed
        else {}
    )
    items = []
    for item, reasons, version_id, start in page:
        suggestion = None
        if version_id in contents and may_supersede(reasons):
            candidate = _suggest(contents[version_id], start, item.statement)
            if (
                candidate
                and _TERMINAL.search(candidate)
                and not cleanup_reasons(candidate, item.type)
            ):
                suggestion = candidate
        items.append(
            CleanupItem(item, reasons, "supersede" if suggestion else "retire", suggestion)
        )
    return CleanupReport(len(rows), len(flagged), dict(sorted(by_reason.items())), items)


def cleanup_report_view(report: CleanupReport) -> CleanupReportRead:
    return CleanupReportRead(
        scanned=report.scanned,
        flagged=report.flagged,
        by_reason=report.by_reason,
        items=[
            CleanupItemRead(
                knowledge_id=row.item.id,
                source_id=row.item.source_id,
                statement=row.item.statement,
                reasons=row.reasons,
                recommended_action=row.recommended_action,
                suggestion=row.suggestion,
            )
            for row in report.items
        ],
    )


def list_retired(db: Session, scope: ReadScope, limit: int = 200) -> list[Knowledge]:
    return list(
        db.scalars(
            scope.apply(select(Knowledge).where(Knowledge.status == "retired"), Knowledge)
            .order_by(Knowledge.approved_at.desc(), Knowledge.id)
            .limit(limit)
        )
    )


def _change_status(
    db: Session,
    item: Knowledge,
    *,
    expected: str,
    to: str,
    action: str,
    detail: str,
    actor: WorkspaceAccess | None,
) -> Knowledge:
    if item.status != expected:
        raise ValueError(f"This item is {item.status}, not {expected}")
    item.status = to
    audit(db, item.workspace_id, action, "knowledge", item.id, detail, actor=actor)
    sync_fts_update(db, item)
    db.commit()
    db.refresh(item)
    return item


def retire_knowledge(
    db: Session, item: Knowledge, reason: str, actor: WorkspaceAccess | None
) -> Knowledge:
    return _change_status(
        db,
        item,
        expected="canonical",
        to="retired",
        action="knowledge.retired",
        detail=reason.strip() or "Retired by a reviewer",
        actor=actor,
    )


def restore_knowledge(db: Session, item: Knowledge, actor: WorkspaceAccess | None) -> Knowledge:
    return _change_status(
        db,
        item,
        expected="retired",
        to="canonical",
        action="knowledge.restored",
        detail="Restored to approved knowledge",
        actor=actor,
    )
