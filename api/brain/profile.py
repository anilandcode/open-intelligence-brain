"""Maintained owner profile built strictly from approved canonical knowledge.

One profile per workspace (and optionally per user via ``owner_key``), split into
two sections:

- ``static``: stable facts, preferences, principles, roles, and long-term decisions.
- ``dynamic``: current projects, active focus, time-sensitive facts, and recent context.

Every entry cites the exact canonical ``knowledge_id`` it came from. Expired or
superseded knowledge is excluded both at build time and at read time. Reads are
always narrowed by the caller's ``ReadScope`` (workspace isolation + role and
credential sensitivity ceilings), so private items never leak to members or
narrowly scoped API keys.

Works completely offline with the deterministic local classifier. When a chat
model is configured (``BRAIN_LLM_BASE_URL`` and ``BRAIN_STRICT_LOCAL=false``),
it may optionally distill the wording, but every returned line must cite an
approved ``knowledge_id`` from the input or it is deterministically dropped.
"""

from __future__ import annotations

import json
import logging
import re
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field
from sqlalchemy import DateTime, ForeignKey, Integer, String, Text, UniqueConstraint, event, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from .access import ReadScope
from .database import Base
from .extraction import (
    has_url_cutoff,
    is_low_value_fragment,
    is_non_claim_fragment,
    looks_time_sensitive,
    readable_statement,
)
from .llm import get_chat_model
from .models import (
    DEFAULT_WORKSPACE_ID,
    Knowledge,
    Source,
    User,
    Workspace,
    WorkspaceMember,
    new_id,
    now_utc,
)
from .services import aware_utc, is_expired

log = logging.getLogger(__name__)

DEFAULT_OWNER_KEY = "workspace"
DEFAULT_SECTION_LIMIT = 25
MAX_STORED_PER_SECTION = 100

_DYNAMIC_TYPES = frozenset({"goal", "task", "plan", "project", "status", "update"})
_STATIC_TYPES = frozenset({"preference", "belief", "principle", "lesson", "procedure", "rule"})

_STATIC_TYPE_PRIORITY = {
    "preference": 0,
    "belief": 1,
    "principle": 2,
    "decision": 3,
    "fact": 4,
    "lesson": 5,
    "procedure": 6,
    "rule": 7,
    "note": 8,
}

_STRONG_DYNAMIC_SIGNAL = re.compile(
    r"\b(?:currently|right now|at the moment|working on|building|shipping|migrating|"
    r"focusing on|this (?:week|month|quarter)|next (?:week|month|quarter)|upcoming|"
    r"deadline|sprint|in progress|active (?:project|focus)|"
    r"(?:current|top|main|primary) (?:project|priority|focus|goal)|"
    r"planning to|plan(?:s|ned)? to|roadmap|launching|evaluating|investigating|debugging|"
    r"today|lately|recently)\b",
    re.IGNORECASE,
)

_STRONG_STATIC_SIGNAL = re.compile(
    r"\b(?:prefers?|preference|always|never|principle|based in|lives in|time\s?zone|"
    r"founder|co-founder|works at|by default|favou?rite|dislikes?|avoids?|"
    r"native language|speaks)\b",
    re.IGNORECASE,
)

_PROFILE_PROMPT_INSTRUCTION = re.compile(
    r"^(?:(?:system|assistant|user|developer)(?:\s+prompt)?\s*:|prompt\s*:|"
    r"instructions?\s*:|output\s+format\s*:)"
    r"|^(?:please\s+)?(?:"
    r"your\s+(?:role|job|task|goal|objective)\s+is\s+to\b"
    r"|as\s+an?\s+(?:ai|assistant|language\s+model|llm)\b"
    r"|follow\s+these\s+(?:rules|instructions|guidelines|steps)\b"
    r"|do\s+not\s+(?:mention|reveal|disclose|include)\s+(?:the\s+)?(?:system\s+prompt|instructions?)\b"
    r")",
    re.IGNORECASE,
)

_TEMPLATE_SOURCE_TITLE = re.compile(
    r"\bprompts?\s+(?:templates?|inputs?|personas?|library)\b"
    r"|\bprompts?\s*(?:$|[:(—–-])"
    r"|\b(?:outreach|lead[ -]magnet|copy)\s+(?:templates?|scripts?)\b",
    re.IGNORECASE,
)
_TEMPLATE_SLOT = re.compile(
    r"\[(?:[A-Za-z]|[a-z][a-z_ -]{1,40}|[A-Z][A-Z_ -]{1,40})\](?!\s*[(:\[])"
    r"|\{\{\s*[\w -]+\s*\}\}"
)
_TRUNCATED_TEXT = re.compile(
    r"^(?:\.{3}|…)|(?:\.{3}|…)$|(?:https?://|www\.)[\w-]+\.$", re.IGNORECASE
)
_EXPLICIT_OWNER_SUBJECT = re.compile(r"^(?:I\b|(?i:my|(?:the )?(?:brain|workspace) owner)\b)")
_IMPLIED_OWNER_SIGNAL = re.compile(
    r"^(?:(?:prefers|dislikes|avoids)(?![\w-])|based in\b|"
    r"currently\s+(?:building|working|shipping|focusing|negotiating|preparing|"
    r"debugging|evaluating|migrating|launching|planning|learning|writing|exploring)\b|"
    r"(?:working on|focusing on|planning to)\b)",
    re.IGNORECASE,
)
_NAMED_PERSON_SIGNAL = re.compile(
    r"^(?!The\b|This\b|That\b|A\b|An\b|Every\b|Each\b|It\b|Our\b)"
    r"[A-Z][a-z]+(?:[ -][A-Z][a-z]+){0,2}\s+"
    r"(?:(?:always|never)\s+(?:uses?|writes?|keeps?|runs?|chooses?)\b|"
    r"(?:prefers|dislikes|avoids)(?![\w-])|works\s+(?:on|at|for)\b|"
    r"(?:is\s+)?(?:based|located) in\b|lives in\b|speaks\b|"
    r"is\s+(?:the |a )?(?:founder|co-founder|creator)\b|keeps personal\b)"
)
_OWNER_SOURCE_TITLE_SIGNAL = re.compile(
    r"\b(?:bio|owner\s+profile|about\s+me|my\s+profile|preferences?|personal)\b",
    re.IGNORECASE,
)
_YEAR_CONTEXT_PREFIX = re.compile(r"^(?:[^:]{1,80}:\s+)?(?:in|for)\s+\d{4},\s+", re.I)
_SHARED_SUBJECT = re.compile(r"^(?:,|(?:and/or|and|or)\b|&)", re.I)
_CAREER_CONTEXT = re.compile(
    r"\b(?:job (?:search|hunt|applications?)|career (?:goals?|plan|strategy|positioning)|"
    r"applicant tracking system|ATS (?:link|URL))\b",
    re.IGNORECASE,
)
_WORK_LOCATION_AND_ROLE = re.compile(
    r"^prefer (?:remote|hybrid|on[- ]site)\b.*"
    r"\b(?:roles?|positions?|engineer|designer|developer|consultant|architect|analyst|manager)\b",
    re.IGNORECASE,
)


class OwnerProfile(Base):
    """Materialized owner profile for one workspace (or workspace/user pair)."""

    __tablename__ = "owner_profiles"
    __table_args__ = (
        UniqueConstraint("workspace_id", "owner_key", name="uq_owner_profile_workspace_owner"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(
        ForeignKey("workspaces.id"), index=True, default=DEFAULT_WORKSPACE_ID
    )
    owner_key: Mapped[str] = mapped_column(String(120), default=DEFAULT_OWNER_KEY)
    user_id: Mapped[str | None] = mapped_column(
        ForeignKey("users.id"), nullable=True, default=None, index=True
    )
    static_json: Mapped[str] = mapped_column(Text, default="[]")
    dynamic_json: Mapped[str] = mapped_column(Text, default="[]")
    generator: Mapped[str] = mapped_column(String(64), default="deterministic")
    knowledge_count: Mapped[int] = mapped_column(Integer, default=0)
    version: Mapped[int] = mapped_column(Integer, default=1)
    built_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=now_utc, onupdate=now_utc
    )


class OwnerProfileEntry(BaseModel):
    text: str
    knowledge_id: str
    source_id: str
    source_title: str = ""
    type: str
    sensitivity: str
    approved_at: datetime
    expires_at: datetime | None = None


class OwnerProfileRead(BaseModel):
    workspace_id: str
    owner_key: str = DEFAULT_OWNER_KEY
    user_id: str | None = None
    static: list[OwnerProfileEntry] = Field(default_factory=list)
    dynamic: list[OwnerProfileEntry] = Field(default_factory=list)
    total_items: int = 0
    version: int = 1
    generator: str = "deterministic"
    built_at: datetime


def resolve_owner_key(user_id: str | None = None) -> str:
    if user_id and user_id.strip():
        return f"user:{user_id.strip()}"
    return DEFAULT_OWNER_KEY


def is_active_canonical(item: Knowledge, now: datetime | None = None) -> bool:
    """True when an item is approved, unsuperseded, and currently valid/unexpired."""
    now = now or datetime.now(UTC)
    if item.status != "canonical":
        return False
    if item.superseded_by is not None:
        return False
    if is_expired(item, now):
        return False
    if item.valid_to is not None and aware_utc(item.valid_to) <= now:
        return False
    return True


def _has_invalid_profile_text(text: str) -> bool:
    prose = re.sub(r"`[^`\n]+`", "", text)
    return bool(
        _PROFILE_PROMPT_INSTRUCTION.match(readable_statement(text))
        or _TEMPLATE_SLOT.search(text)
        or has_url_cutoff(text, "", "")
        or _TRUNCATED_TEXT.search(text)
        or prose.count("(") > prose.count(")")
    )


def is_profile_eligible(item: Knowledge, source: Source) -> bool:
    """Exclude questions, templates, and low-value or broken fragments."""
    if (item.type or "").strip().lower() == "question":
        return False
    if source.kind == "prompt" or _TEMPLATE_SOURCE_TITLE.search(source.title or ""):
        return False
    statement = (item.statement or "").strip()
    return not is_low_value_fragment(statement) and not _has_invalid_profile_text(statement)


def _add_name_tokens(names: set[str], display_name: str) -> None:
    cleaned = re.sub(r"\s+", " ", display_name).strip().lower()
    if not cleaned:
        return
    if len(cleaned) >= 3:
        names.add(cleaned)
    first = cleaned.split(" ", 1)[0]
    if len(first) >= 3 and first.isalpha():
        names.add(first)


def _load_owner_names(db: Session, workspace_id: str, user_id: str | None = None) -> frozenset[str]:
    stmt = (
        select(User.display_name)
        .join(WorkspaceMember, WorkspaceMember.user_id == User.id)
        .where(
            WorkspaceMember.workspace_id == workspace_id,
            User.is_active.is_(True),
        )
    )
    if user_id:
        stmt = stmt.where(User.id == user_id)
    else:
        stmt = stmt.where(WorkspaceMember.role == "owner")
    names: set[str] = set()
    for display_name in db.scalars(stmt).all():
        if display_name:
            _add_name_tokens(names, display_name)
    return frozenset(names)


def is_owner_relevant(
    item: Knowledge,
    source: Source,
    owner_names: frozenset[str] = frozenset(),
) -> bool:
    """True when a canonical item describes the owner's identity, preferences, or focus."""
    statement = readable_statement(item.statement or "")
    statement = _YEAR_CONTEXT_PREFIX.sub("", statement, count=1)
    owner_subject = max(
        (
            match
            for name in owner_names
            if (match := re.match(rf"{re.escape(name)}(?:['’]s)?(?:\s+|(?=,))", statement, re.I))
        ),
        key=lambda match: match.end(),
        default=None,
    )
    if owner_subject:
        return not _SHARED_SUBJECT.match(statement[owner_subject.end() :])
    if _EXPLICIT_OWNER_SUBJECT.match(statement) or _IMPLIED_OWNER_SIGNAL.match(statement):
        return True
    if not owner_names and _NAMED_PERSON_SIGNAL.match(statement):
        return True
    if (item.type or "").strip().lower() in {"belief", "preference"} and re.match(
        r"^prefer\s+", statement, re.I
    ):
        if (
            _CAREER_CONTEXT.search(source.title or "")
            or _CAREER_CONTEXT.search(statement)
            or _WORK_LOCATION_AND_ROLE.match(statement)
        ):
            return True
    return bool(_OWNER_SOURCE_TITLE_SIGNAL.search(source.title or ""))


def _select_profile_rows(
    rows: list[tuple[Knowledge, Source]],
    owner_names: frozenset[str] = frozenset(),
) -> list[tuple[Knowledge, Source]]:
    """Select eligible items about the owner, even if the result is empty."""
    return [
        (item, source)
        for item, source in rows
        if is_profile_eligible(item, source) and is_owner_relevant(item, source, owner_names)
    ]


def classify_section(item: Knowledge) -> Literal["static", "dynamic"]:
    """Deterministically classify an approved knowledge item into static or dynamic."""
    kind = (item.type or "").strip().lower()
    statement = item.statement or ""

    if kind in _DYNAMIC_TYPES:
        return "dynamic"
    if item.expires_at is not None or item.review_by is not None:
        return "dynamic"
    if _STRONG_DYNAMIC_SIGNAL.search(statement):
        return "dynamic"
    if kind in _STATIC_TYPES or _STRONG_STATIC_SIGNAL.search(statement):
        return "static"
    if looks_time_sensitive(statement):
        return "dynamic"
    return "static"


def _entry_dict(item: Knowledge, source: Source, text: str | None = None) -> dict[str, Any]:
    return {
        "text": (text or item.statement).strip(),
        "knowledge_id": item.id,
        "source_id": item.source_id,
        "source_title": source.title,
        "type": item.type,
        "sensitivity": source.sensitivity,
        "approved_at": aware_utc(item.approved_at).isoformat(),
        "expires_at": aware_utc(item.expires_at).isoformat() if item.expires_at else None,
    }


def _build_deterministic(
    rows: list[tuple[Knowledge, Source]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], str]:
    static_rows: list[tuple[Knowledge, Source]] = []
    dynamic_rows: list[tuple[Knowledge, Source]] = []

    for item, source in rows:
        if classify_section(item) == "dynamic":
            dynamic_rows.append((item, source))
        else:
            static_rows.append((item, source))

    static_rows.sort(
        key=lambda pair: (
            _STATIC_TYPE_PRIORITY.get((pair[0].type or "").lower(), 99),
            -aware_utc(pair[0].approved_at).timestamp(),
            pair[0].id,
        )
    )
    dynamic_rows.sort(
        key=lambda pair: (
            -aware_utc(pair[0].approved_at).timestamp(),
            -pair[0].version,
            pair[0].id,
        )
    )

    static_entries = [
        _entry_dict(item, source) for item, source in static_rows[:MAX_STORED_PER_SECTION]
    ]
    dynamic_entries = [
        _entry_dict(item, source) for item, source in dynamic_rows[:MAX_STORED_PER_SECTION]
    ]
    return static_entries, dynamic_entries, "deterministic"


_PROFILE_SYSTEM_PROMPT = """You organize human-approved canonical knowledge into an owner profile with two sections:
- "static": stable facts about the owner's identity, roles, preferences, principles, rules, and evergreen decisions.
- "dynamic": the owner's current priorities, active focus, ongoing projects, temporary states, and time-sensitive plans.

Rules:
- Focus on facts about the owner (identity, priorities, preferences, roles, and active work). Omit isolated project notes, open questions, prompt instructions, and low-value fragments.
- Use ONLY the approved knowledge items provided. Never invent, infer, or combine uncited facts.
- Every line MUST include the exact "knowledge_id" from the input item it came from.
- Keep each line concise (one sentence, faithfully preserving the approved meaning).
- Return strictly JSON:
  {"static": [{"text": "...", "knowledge_id": "kn_..."}], "dynamic": [{"text": "...", "knowledge_id": "kn_..."}]}
"""


def _build_with_model(
    db: Session,
    workspace_id: str,
    rows: list[tuple[Knowledge, Source]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], str] | None:
    model = get_chat_model(db, workspace_id)
    if model is None or not rows:
        return None

    capped = sorted(
        rows,
        key=lambda pair: (-aware_utc(pair[0].approved_at).timestamp(), pair[0].id),
    )[: MAX_STORED_PER_SECTION * 2]
    by_id = {item.id: (item, source) for item, source in capped}
    payload = [
        {
            "knowledge_id": item.id,
            "type": item.type,
            "statement": item.statement,
            "approved_at": aware_utc(item.approved_at).isoformat(),
            "review_by": aware_utc(item.review_by).isoformat() if item.review_by else None,
            "expires_at": aware_utc(item.expires_at).isoformat() if item.expires_at else None,
        }
        for item, _ in capped
    ]
    raw = model.complete_json(_PROFILE_SYSTEM_PROMPT, json.dumps(payload, ensure_ascii=False))
    if not isinstance(raw, dict):
        return None

    seen: set[str] = set()

    def _clean(section_name: str) -> list[dict[str, Any]]:
        section_raw = raw.get(section_name)
        if not isinstance(section_raw, list):
            return []
        cleaned: list[dict[str, Any]] = []
        for entry in section_raw:
            if not isinstance(entry, dict):
                continue
            kid = entry.get("knowledge_id")
            text = entry.get("text")
            if not isinstance(kid, str) or kid not in by_id or kid in seen:
                continue
            if not isinstance(text, str) or not text.strip():
                continue
            cleaned_text = text.strip()
            if (
                len(cleaned_text) > 400
                or is_non_claim_fragment(cleaned_text)
                or _has_invalid_profile_text(cleaned_text)
            ):
                continue
            seen.add(kid)
            item, source = by_id[kid]
            cleaned.append(_entry_dict(item, source, text=cleaned_text))
            if len(cleaned) >= MAX_STORED_PER_SECTION:
                break
        return cleaned

    static_entries = _clean("static")
    dynamic_entries = _clean("dynamic")
    if not static_entries and not dynamic_entries:
        return None
    return static_entries, dynamic_entries, f"llm:{model.model}"[:64]


def _load_active_canonical(
    db: Session,
    workspace_id: str,
    now: datetime,
    *,
    user_id: str | None = None,
) -> list[tuple[Knowledge, Source]]:
    rows = db.execute(
        select(Knowledge, Source)
        .join(Source, Source.id == Knowledge.source_id)
        .where(
            Knowledge.workspace_id == workspace_id,
            Knowledge.status == "canonical",
            Knowledge.superseded_by.is_(None),
        )
    ).all()
    active = [(item, source) for item, source in rows if is_active_canonical(item, now)]
    owner_names = _load_owner_names(db, workspace_id, user_id=user_id)
    return _select_profile_rows(active, owner_names)


def rebuild_owner_profile(
    db: Session,
    workspace_id: str,
    *,
    owner_key: str = DEFAULT_OWNER_KEY,
    user_id: str | None = None,
    now: datetime | None = None,
    commit: bool = True,
) -> OwnerProfile:
    """Rebuild and persist the owner profile from active approved canonical knowledge."""
    now = now or datetime.now(UTC)
    active_rows = _load_active_canonical(db, workspace_id, now, user_id=user_id)

    built = _build_with_model(db, workspace_id, active_rows)
    if built is None:
        static_entries, dynamic_entries, generator = _build_deterministic(active_rows)
    else:
        static_entries, dynamic_entries, generator = built

    profile = db.scalar(
        select(OwnerProfile).where(
            OwnerProfile.workspace_id == workspace_id,
            OwnerProfile.owner_key == owner_key,
        )
    )
    if profile is None:
        profile = OwnerProfile(
            id=new_id("prof"),
            workspace_id=workspace_id,
            owner_key=owner_key,
            user_id=user_id,
            static_json=json.dumps(static_entries, ensure_ascii=False),
            dynamic_json=json.dumps(dynamic_entries, ensure_ascii=False),
            generator=generator,
            knowledge_count=len(active_rows),
            version=1,
            built_at=now,
            updated_at=now,
        )
        db.add(profile)
    else:
        profile.static_json = json.dumps(static_entries, ensure_ascii=False)
        profile.dynamic_json = json.dumps(dynamic_entries, ensure_ascii=False)
        profile.generator = generator
        profile.knowledge_count = len(active_rows)
        profile.version = (profile.version or 0) + 1
        profile.built_at = now
        profile.updated_at = now
        if user_id and not profile.user_id:
            profile.user_id = user_id

    if commit:
        db.commit()
        db.refresh(profile)
    else:
        db.flush()
    return profile


def rebuild_workspace_profiles(
    db: Session, workspace_id: str, *, now: datetime | None = None
) -> list[OwnerProfile]:
    """Rebuild every maintained profile row for a workspace (creating default if absent)."""
    existing = list(
        db.scalars(select(OwnerProfile).where(OwnerProfile.workspace_id == workspace_id)).all()
    )
    keys = [(row.owner_key, row.user_id) for row in existing]
    if not any(key == DEFAULT_OWNER_KEY for key, _ in keys):
        keys.insert(0, (DEFAULT_OWNER_KEY, None))
    rebuilt = [
        rebuild_owner_profile(db, workspace_id, owner_key=key, user_id=uid, now=now, commit=False)
        for key, uid in keys
    ]
    db.commit()
    for row in rebuilt:
        db.refresh(row)
    return rebuilt


def _parse_entries(raw: str | None) -> list[dict[str, Any]]:
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except ValueError:
        return []
    return (
        [entry for entry in parsed if isinstance(entry, dict)] if isinstance(parsed, list) else []
    )


def _filter_entries_for_scope(
    db: Session,
    scope: ReadScope,
    raw_static: list[dict[str, Any]],
    raw_dynamic: list[dict[str, Any]],
    limit: int,
    now: datetime,
    *,
    user_id: str | None,
) -> tuple[list[OwnerProfileEntry], list[OwnerProfileEntry]]:
    all_ids = {
        entry["knowledge_id"]
        for entry in (*raw_static, *raw_dynamic)
        if isinstance(entry.get("knowledge_id"), str)
    }
    if not all_ids:
        return [], []

    live_rows = db.execute(
        scope.apply(
            select(Knowledge, Source)
            .join(Source, Source.id == Knowledge.source_id)
            .where(Knowledge.id.in_(all_ids)),
            Knowledge,
        )
    ).all()
    owner_names = _load_owner_names(db, scope.workspace_id, user_id=user_id)
    live_map: dict[str, tuple[Knowledge, Source]] = {
        item.id: (item, source)
        for item, source in live_rows
        if is_active_canonical(item, now)
        and scope.may_read(source.sensitivity)
        and is_profile_eligible(item, source)
        and is_owner_relevant(item, source, owner_names)
    }

    def _hydrate(raw_entries: list[dict[str, Any]]) -> list[OwnerProfileEntry]:
        result: list[OwnerProfileEntry] = []
        seen: set[str] = set()
        for entry in raw_entries:
            kid = entry.get("knowledge_id")
            if not isinstance(kid, str) or kid in seen or kid not in live_map:
                continue
            item, source = live_map[kid]
            text = entry.get("text")
            if (
                not isinstance(text, str)
                or not text.strip()
                or is_non_claim_fragment(text)
                or _has_invalid_profile_text(text.strip())
            ):
                text = item.statement
            seen.add(kid)
            result.append(
                OwnerProfileEntry(
                    text=text.strip(),
                    knowledge_id=item.id,
                    source_id=item.source_id,
                    source_title=source.title,
                    type=item.type,
                    sensitivity=source.sensitivity,
                    approved_at=aware_utc(item.approved_at),
                    expires_at=aware_utc(item.expires_at) if item.expires_at else None,
                )
            )
            if len(result) >= limit:
                break
        return result

    return _hydrate(raw_static), _hydrate(raw_dynamic)


def get_owner_profile(
    db: Session,
    scope: ReadScope,
    *,
    user_id: str | None = None,
    limit: int = DEFAULT_SECTION_LIMIT,
    now: datetime | None = None,
) -> OwnerProfileRead:
    """Read the maintained owner profile narrowed to the caller's ReadScope."""
    now = now or datetime.now(UTC)
    owner_key = resolve_owner_key(user_id)
    profile = db.scalar(
        select(OwnerProfile).where(
            OwnerProfile.workspace_id == scope.workspace_id,
            OwnerProfile.owner_key == owner_key,
        )
    )
    if profile is None:
        profile = rebuild_owner_profile(
            db,
            scope.workspace_id,
            owner_key=owner_key,
            user_id=user_id,
            now=now,
            commit=True,
        )

    static_entries, dynamic_entries = _filter_entries_for_scope(
        db,
        scope,
        _parse_entries(profile.static_json),
        _parse_entries(profile.dynamic_json),
        limit=max(1, min(limit, MAX_STORED_PER_SECTION)),
        now=now,
        user_id=user_id,
    )
    return OwnerProfileRead(
        workspace_id=scope.workspace_id,
        owner_key=profile.owner_key,
        user_id=profile.user_id,
        static=static_entries,
        dynamic=dynamic_entries,
        total_items=len(static_entries) + len(dynamic_entries),
        version=profile.version,
        generator=profile.generator,
        built_at=aware_utc(profile.built_at),
    )


# ---------------------------------------------------------------------------
# Automatic rebuild hooks whenever canonical Knowledge changes.
# Uses SQLAlchemy session events so approval, revision, supersession, expiry
# updates, and workspace restores all keep owner_profiles in sync without
# coupling to the approval flow implementation.
# ---------------------------------------------------------------------------

_DIRTY_KEY = "_owner_profile_dirty_workspaces"
_REBUILDING_KEY = "_owner_profile_rebuilding"


def _on_after_flush(session: Session, flush_context: Any) -> None:
    if session.info.get(_REBUILDING_KEY):
        return
    dirty: set[str] | None = None
    for obj in (*session.new, *session.dirty, *session.deleted):
        if isinstance(obj, Knowledge) and obj.workspace_id:
            if dirty is None:
                dirty = session.info.setdefault(_DIRTY_KEY, set())
            dirty.add(obj.workspace_id)


def _on_after_commit(session: Session) -> None:
    if session.info.get(_REBUILDING_KEY):
        return
    dirty: set[str] | None = session.info.pop(_DIRTY_KEY, None)
    if not dirty:
        return
    bind = session.get_bind()
    for workspace_id in sorted(dirty):
        try:
            with Session(bind=bind, expire_on_commit=False) as rebuild_db:
                rebuild_db.info[_REBUILDING_KEY] = True
                rebuild_db.info["brain.workspace_id"] = workspace_id
                if rebuild_db.get(Workspace, workspace_id) is None:
                    continue
                rebuild_workspace_profiles(rebuild_db, workspace_id)
        except Exception as exc:  # noqa: BLE001 — never fail a knowledge commit
            log.warning("owner profile rebuild failed for %s: %s", workspace_id, exc)


def _on_after_rollback(session: Session) -> None:
    session.info.pop(_DIRTY_KEY, None)


event.listen(Session, "after_flush", _on_after_flush)
event.listen(Session, "after_commit", _on_after_commit)
event.listen(Session, "after_rollback", _on_after_rollback)
