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
from dataclasses import dataclass, field
from datetime import UTC, datetime

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from .access import ReadScope, WorkspaceAccess
from .database import SessionLocal
from .extraction import readable_statement, sentence_spans
from .models import Knowledge, KnowledgeRevision, SourceSpan, SourceVersion
from .retrieval import sync_fts_delete, sync_fts_insert
from .services import audit

CUT_OFF = "cut_off"
FORMATTING = "formatting"
SHORT = "short"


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
    for begin, end, text in sentence_spans(content):
        if begin <= start < end:
            wording = readable_statement(text)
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


def list_retired(db: Session, scope: ReadScope, limit: int = 200) -> list[Knowledge]:
    return list(
        db.scalars(
            scope.apply(select(Knowledge).where(Knowledge.status == "retired"), Knowledge)
            .order_by(Knowledge.approved_at.desc(), Knowledge.id)
            .limit(limit)
        )
    )


def _sync_index(item: Knowledge, *, present: bool) -> None:
    """Best effort, like every index write: searches also filter on status."""
    try:
        with SessionLocal() as db:
            sync_fts_delete(db, item.id)
            if present:
                sync_fts_insert(db, item)
            db.commit()
    except Exception:  # noqa: BLE001 — the knowledge row is the source of truth
        pass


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
    db.commit()
    db.refresh(item)
    _sync_index(item, present=to == "canonical")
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
