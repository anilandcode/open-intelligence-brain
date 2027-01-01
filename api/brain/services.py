import base64
import json
import logging
import math
import os
import re
from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from itertools import combinations
from typing import Protocol

from fastapi import HTTPException
from sqlalchemy import DateTime, and_, case, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .access import (
    SENSITIVITY_RANK,
    ReadScope,
    WorkspaceAccess,
    actor_ref,
    require_in_workspace,
    source_available,
    workspace_counts,
)
from .answers import write_answer
from .claims import CanonIndex, extract_claims
from .config import get_settings
from .critic import assess_proposal
from .embeddings import EmbeddingProvider, LocalSemanticEmbedder, get_embedder
from .engine import (
    ContainerTagRejected,
    container_tag_for,
    engine_status,
    get_engine,
    workspace_engine,
)
from .entities import (
    EntityIndex,
    EntityRef,
    clean_refs,
    link_entities,
    parse_aliases,
    refs_json,
    visible_entity_ids,
)
from .extraction import (
    EXTRACTED_RATIONALE as _EXTRACTED_RATIONALE,
)
from .extraction import (
    candidate_score,
    extract_tags,
    is_low_value_fragment,
    is_near_duplicate,
    looks_time_sensitive,
    normalize_tags,
    parse_tags,
    readable_statement,
    sentence_spans,
    statement_key,
    statement_terms,
    suggest_expiry,
    summarize,
)
from .llm import get_chat_model
from .models import (
    ApiCredential,
    AuditEvent,
    Entity,
    EpisodicEvent,
    EvalQuestion,
    Job,
    Knowledge,
    KnowledgeEdge,
    KnowledgeEntity,
    KnowledgeRevision,
    Proposal,
    ProposalEvidence,
    Source,
    SourceSpan,
    SourceVersion,
    WorkspacePolicy,
    new_id,
)
from .redaction import scrub_redacted_source
from .retrieval import (
    PARAPHRASE_GROUPS,
    _cosine,
    _parsed_embedding,
    hybrid_search_scored,
    search_fts_scored,
    search_terms,
    searchable_rationale,
    sync_fts_delete,
    sync_fts_update,
    sync_search_index,
)
from .schemas import (
    AnswerSentence,
    ChatResponse,
    Citation,
    SourceCreate,
    WorkspacePolicyUpdate,
)
from .transcripts import normalize_transcript, transcript_spans

log = logging.getLogger(__name__)

_MODEL_RATIONALE_PREFIX = "Claim extracted by "
_TEMPLATED_RATIONALES = (_EXTRACTED_RATIONALE, "Derived by the ", _MODEL_RATIONALE_PREFIX)
_AUTO_APPROVAL_READ_SENSITIVITIES = frozenset(SENSITIVITY_RANK)


@dataclass
class _Candidate:
    """One statement that may become a proposal, before de-duplication and the cap."""

    score: float
    order: int
    span: SourceSpan
    statement: str
    kind: str
    confidence: float | None
    rationale: str
    entities: tuple[EntityRef, ...] = ()
    time_sensitive: bool = False


class _HasWorkspace(Protocol):
    """A root record that carries a workspace_id column of its own."""

    workspace_id: str


def content_hash(content: str) -> str:
    return sha256(content.encode("utf-8")).hexdigest()


def extract_spans(content: str) -> list[tuple[int, int, str]]:
    """Exact sentence spans of a source: (start, end, text)."""
    return sentence_spans(content)


def audit(
    db: Session,
    workspace_id: str,
    action: str,
    resource_type: str,
    resource_id: str,
    detail: str = "",
    actor: "WorkspaceAccess | None" = None,
):
    """Append one domain event, attributed to whoever caused it.

    `actor` is the resolved caller. Passing None is correct and honest for work
    nobody asked for — engine derivation, startup backfill, a scheduled routine
    — and records `system` rather than inventing a human or crediting a token.
    """
    actor_kind, actor_id = actor_ref(actor)
    db.add(
        AuditEvent(
            id=new_id("evt"),
            workspace_id=workspace_id,
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            detail=detail,
            actor_kind=actor_kind,
            actor_id=actor_id,
        )
    )


# A label needs the sentence to state the thing, not merely mention the word:
# "local decision control" is not a decision and "no preferred length" is not
# a belief. Anything unclear is a plain fact, which a reviewer can relabel.
_STATEMENT_TYPES: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (kind, re.compile(pattern))
    for kind, pattern in (
        ("question", r"\?[\"'”’)]*$|^(?:how to|what is|why do|when should)\b"),
        ("thesis", r"\b(?:because|therefore|means that)\b"),
        (
            "decision",
            r"^(?:the |our )?(?:key |critical |final |main )?decision(?: is| was)?\s*(?::|to\b|that\b)"
            r"|\b(?:we|i|they|he|she|team|board|company)(?: have| has|'ve)?(?: all| finally)? "
            r"(?:decided|chose|agreed|settled on)\b"
            r"|\b(?:was|were|been|is) (?:decided|agreed) (?:to|that|on)\b",
        ),
        (
            "lesson",
            r"\b(?:we|i|they|he|she|team)(?: have| has|'ve)? (?:learned|learnt|realized|realised)\b"
            r"|^(?:the |our |key )?lessons?(?: learned)?(?: is| was)?\s*(?::|that\b)",
        ),
        ("belief", r"\b(?:believe|believes|should|prefer|prefers|matters)\b(?!-)"),
        ("framework", r"\b(?:framework|principles?|methodology)\b"),
        (
            "evidence",
            r"\b(?:(?:data|research|evidence) shows?|(?:study|survey) found|we measured)\b",
        ),
        ("story", r"\b(?:for example|an example of|case study|case of|the story of)\b"),
    )
)


def classify_statement(statement: str) -> str:
    lowered = statement.lower().strip()
    return next((kind for kind, rule in _STATEMENT_TYPES if rule.search(lowered)), "fact")


def extract_candidates(content: str) -> list[tuple[str, str]]:
    candidates = [
        readable_statement(text)
        for _, _, text in extract_spans(content)
        if 35 <= len(text) <= 600 and not is_low_value_fragment(text)
    ]
    unique = list(dict.fromkeys(candidates))
    typed = [(classify_statement(text), text) for text in unique]
    return [(kind, text) for kind, text in typed if kind != "question"][:8]


def _conflict_key(statement: str) -> tuple[set[str], bool, str]:
    """Extract conflict-relevant features from a statement.

    Returns (content_terms, has_negation, subject_ngram). The subject ngram
    is the first few significant words, used to detect same-topic contradictions.
    """
    lowered = statement.lower().replace("cannot", "can not")
    negative = bool(
        re.search(r"\b(?:not|never|no|cannot|shouldn't|won't|doesn't|isn't)\b", lowered)
    )
    ignored = {
        "a",
        "an",
        "and",
        "are",
        "be",
        "is",
        "not",
        "no",
        "never",
        "our",
        "should",
        "the",
        "to",
        "we",
        "it",
        "that",
        "this",
        "with",
        "from",
        "for",
        "but",
        "or",
        "so",
        "if",
        "when",
    }
    terms = {
        term for term in re.findall(r"[a-z0-9]+", lowered) if len(term) > 2 and term not in ignored
    }
    sig_words = [
        term for term in re.findall(r"[a-z0-9]+", lowered) if len(term) > 2 and term not in ignored
    ]
    subject = " ".join(sig_words[:3])
    return terms, negative, subject


def check_proposal_conflict(
    db: Session,
    workspace_id: str,
    statement: str,
    prop_type: str,
    scope: ReadScope | None = None,
    *,
    canonical_items: list[Knowledge] | None = None,
) -> tuple[str | None, str | None]:
    """Conflict Radar: detects potential contradictions with active canonical knowledge.

    Returns (conflicting_knowledge_id, conflict_note) or (None, None).
    """
    if canonical_items is None:
        query = select(Knowledge).where(
            Knowledge.workspace_id == workspace_id,
            Knowledge.status == "canonical",
            Knowledge.valid_to.is_(None),
        )
        active_knowledge = list(db.scalars(scope.apply(query, Knowledge) if scope else query).all())
    else:
        active_knowledge = canonical_items
    if not active_knowledge:
        return None, None

    prop_terms, prop_negative, prop_subject = _conflict_key(statement)
    if not prop_terms:
        return None, None

    for item in active_knowledge:
        item_terms, item_negative, item_subject = _conflict_key(item.statement)
        if not item_terms:
            continue
        overlap = len(prop_terms & item_terms) / max(len(prop_terms | item_terms), 1)

        # Opposite polarity with substantial topic overlap -> direct contradiction
        if prop_negative != item_negative and overlap >= 0.30:
            return (
                item.id,
                f"Contradicts approved knowledge ({item.id}): opposite polarity on overlapping topic ({overlap:.0%} overlap)",
            )

        # Same subject, same type, high overlap -> possible supersession or duplicate
        if prop_type == item.type and prop_subject == item_subject and overlap >= 0.70:
            return (
                item.id,
                f"Potentially supersedes approved knowledge ({item.id}): high topical overlap ({overlap:.0%})",
            )

    return None, None


class KnownStatements:
    """Statements a workspace has already seen, for intake de-duplication.

    Every proposal ever made (pending, approved or rejected) plus the current
    canonical wording. A statement you already approved, already rejected or
    already have waiting is not new information, so offering it again only
    lengthens the queue. Matching is exact after normalisation, or a
    near-duplicate by significant-term overlap.
    """

    def __init__(self, statements: list[str]) -> None:
        self.keys: set[str] = set()
        self.terms: list[frozenset[str]] = []
        for statement in statements:
            self.add(statement)

    @classmethod
    def load(
        cls, db: Session, workspace_id: str, scope: ReadScope | None = None
    ) -> "KnownStatements":
        proposal_query = select(Proposal.statement).where(Proposal.workspace_id == workspace_id)
        knowledge_query = select(Knowledge.statement).where(Knowledge.workspace_id == workspace_id)
        proposals = db.scalars(
            scope.apply(proposal_query, Proposal) if scope else proposal_query
        ).all()
        canonical = db.scalars(
            scope.apply(knowledge_query, Knowledge) if scope else knowledge_query
        ).all()
        return cls([*proposals, *canonical])

    def add(self, statement: str) -> None:
        key = statement_key(statement)
        if key in self.keys:
            return
        self.keys.add(key)
        terms = statement_terms(statement)
        if terms:
            self.terms.append(terms)

    def contains(self, statement: str) -> bool:
        if statement_key(statement) in self.keys:
            return True
        terms = statement_terms(statement)
        return any(is_near_duplicate(terms, other) for other in self.terms)


def add_source_version(
    db: Session,
    source: Source,
    content: str,
    change_note: str,
    *,
    create_proposals: bool = True,
    allow_auto_approval: bool = True,
    use_model: bool = True,
    actor: WorkspaceAccess | None = None,
) -> SourceVersion:
    if source.kind == "transcript":
        content = normalize_transcript(content)
    digest = content_hash(content)
    existing = db.scalar(
        select(SourceVersion).where(
            SourceVersion.source_id == source.id,
            SourceVersion.content_hash == digest,
        )
    )
    if existing is not None:
        raise ValueError("This exact source content already exists")
    latest_number = (
        db.scalar(
            select(func.max(SourceVersion.version)).where(SourceVersion.source_id == source.id)
        )
        or 0
    )
    version = SourceVersion(
        id=new_id("srcv"),
        source_id=source.id,
        version=latest_number + 1,
        content_hash=digest,
        content=content,
        change_note=change_note,
    )
    db.add(version)
    db.flush()
    # Spans the previous version already had. Their text is unchanged, so they
    # were already offered for review once and must not be offered again.
    previous_hashes: set[str] = set()
    if latest_number:
        previous = db.scalar(
            select(SourceVersion).where(
                SourceVersion.source_id == source.id,
                SourceVersion.version == latest_number,
            )
        )
        if previous is not None:
            previous_hashes = set(
                db.scalars(
                    select(SourceSpan.span_hash).where(SourceSpan.source_version_id == previous.id)
                ).all()
            )
    raw_spans = (
        transcript_spans(content)
        if source.kind == "transcript"
        else [(s, e, t, None) for s, e, t in extract_spans(content)]
    )
    sentence_spans: list[SourceSpan] = []
    for start, end, text, speaker in raw_spans:
        span = SourceSpan(
            id=new_id("span"),
            source_version_id=version.id,
            start_offset=start,
            end_offset=end,
            text=text,
            span_hash=content_hash(text),
            speaker=speaker,
        )
        db.add(span)
        sentence_spans.append(span)

    candidates: list[_Candidate] = []
    skipped_unchanged = 0
    model = get_chat_model(db, source.workspace_id) if create_proposals and use_model else None
    claims = extract_claims(content, model) if model is not None else None
    if claims is None:
        model = None
    if claims is not None:
        # Model path: self-contained claims, each pinned to a verbatim quote.
        by_offsets = {(span.start_offset, span.end_offset): span for span in sentence_spans}
        for claim in claims:
            quote = content[claim.start : claim.end]
            quote_hash = content_hash(quote)
            if quote_hash in previous_hashes:
                skipped_unchanged += 1
                continue
            span = by_offsets.get((claim.start, claim.end))
            if span is None:
                span = SourceSpan(
                    id=new_id("span"),
                    source_version_id=version.id,
                    start_offset=claim.start,
                    end_offset=claim.end,
                    text=quote,
                    span_hash=quote_hash,
                )
                db.add(span)
                by_offsets[(claim.start, claim.end)] = span
            confidence = claim.confidence if claim.confidence is not None else 0.5
            candidates.append(
                _Candidate(
                    score=confidence,
                    order=claim.start * 1000 + len(candidates),
                    span=span,
                    statement=claim.statement,
                    kind=claim.type,
                    confidence=claim.confidence,
                    rationale=(
                        f"{_MODEL_RATIONALE_PREFIX}{model.model if model else 'model'} from "
                        "an exact source quote. Review wording and evidence before approval."
                    ),
                    entities=claim.entities,
                    time_sensitive=claim.time_sensitive,
                )
            )
    elif create_proposals:
        for span in sentence_spans:
            text = span.text
            if not 35 <= len(text) <= 600 or is_low_value_fragment(text):
                continue
            if span.span_hash in previous_hashes:
                skipped_unchanged += 1
                continue
            statement = readable_statement(text)
            kind = classify_statement(statement)
            if kind == "question":
                continue
            said_suffix = f" Said by {span.speaker} in the transcript." if span.speaker else ""
            candidates.append(
                _Candidate(
                    score=candidate_score(statement, kind),
                    order=span.start_offset * 1000 + len(candidates),
                    span=span,
                    statement=statement,
                    kind=kind,
                    confidence=None,
                    rationale=f"{_EXTRACTED_RATIONALE}{said_suffix}",
                    time_sensitive=looks_time_sensitive(statement),
                )
            )
    db.flush()

    read_scope = ReadScope.of(actor) if actor else ReadScope(source.workspace_id, "owner")
    allow_auto_approval = allow_auto_approval and _AUTO_APPROVAL_READ_SENSITIVITIES.issubset(
        read_scope.permitted
    )
    known = KnownStatements.load(db, source.workspace_id, read_scope) if candidates else None
    selected: list[_Candidate] = []
    skipped_duplicate = 0
    for candidate in sorted(candidates, key=lambda row: (-row.score, row.order)):
        if known is not None and known.contains(candidate.statement):
            skipped_duplicate += 1
            continue
        if known is not None:
            known.add(candidate.statement)
        selected.append(candidate)
    settings = get_settings()
    cap = (
        settings.llm_max_claims_per_version
        if claims is not None
        else settings.max_proposals_per_version
    )
    skipped_over_cap = max(len(selected) - cap, 0) if cap > 0 else 0
    if skipped_over_cap:
        selected = selected[:cap]
    canon = CanonIndex.load(db, source.workspace_id, read_scope) if selected else None
    known_entities = EntityIndex.load(db, source.workspace_id, read_scope) if selected else None
    # Back into reading order, so the queue follows the source.
    for candidate in sorted(selected, key=lambda row: row.order):
        relation, target = canon.relate(candidate.statement) if canon else ("new", None)
        conflict_id, conflict_note = check_proposal_conflict(
            db, source.workspace_id, candidate.statement, candidate.kind, read_scope
        )
        suggested_expires_at, expiry_phrase = suggest_expiry(
            candidate.statement, source.created_at or version.created_at
        )
        proposal = Proposal(
            id=new_id("prop"),
            workspace_id=source.workspace_id,
            source_id=source.id,
            type=candidate.kind,
            statement=candidate.statement,
            rationale=candidate.rationale,
            source_excerpt=candidate.span.text,
            summary=summarize(candidate.statement),
            tags=json.dumps(extract_tags(candidate.statement), ensure_ascii=False),
            relation=relation,
            target_knowledge_id=target,
            confidence=candidate.confidence,
            conflict_with_id=conflict_id,
            conflict_note=conflict_note,
            entities=refs_json(
                known_entities.suggest(candidate.statement, list(candidate.entities))
                if known_entities
                else list(candidate.entities)
            ),
            time_sensitive=candidate.time_sensitive,
            suggested_expires_at=suggested_expires_at,
            expiry_phrase=expiry_phrase,
        )
        db.add(proposal)
        db.flush()
        # Run critic pass
        assessment = assess_proposal(
            proposal_id=proposal.id,
            statement=candidate.statement,
            declared_type=proposal.type,
            source_excerpt=candidate.span.text,
        )
        if assessment.has_notes:
            proposal.critic_notes = json.dumps(
                [
                    {"severity": n.severity, "category": n.category, "message": n.message}
                    for n in assessment.notes
                ],
                ensure_ascii=False,
            )
        db.add(
            ProposalEvidence(
                proposal_id=proposal.id,
                source_version_id=version.id,
                source_span_id=candidate.span.id,
            )
        )
        db.flush()
        if allow_auto_approval:
            evaluate_auto_approval(db, source.workspace_id, source, proposal, actor=actor)
    intake = f"{len(selected)} proposed" + (" by model" if claims is not None else "")
    for count, label in (
        (skipped_unchanged, "unchanged"),
        (skipped_duplicate, "already known"),
        (skipped_over_cap, "over the per-version cap"),
    ):
        if count:
            intake += f", {count} {label}"
    audit(
        db,
        source.workspace_id,
        "source.versioned",
        "source",
        source.id,
        f"Created source version {version.version}: {change_note} ({intake})",
        actor=actor,
    )
    from .dreaming import enqueue

    enqueue(db, source.workspace_id)
    return version


def create_source_with_proposals(
    db: Session,
    payload: SourceCreate,
    workspace_id: str,
    actor: WorkspaceAccess | None = None,
    *,
    allow_auto_approval: bool = True,
    index_externally: bool = True,
    expires_at: datetime | None = None,
    job: Job | None = None,
    client: str = "api",
    occurred_at: datetime | None = None,
) -> Source:
    data = payload.model_dump()
    if payload.kind == "transcript":
        data["content"] = normalize_transcript(payload.content)
    source = Source(id=new_id("src"), workspace_id=workspace_id, expires_at=expires_at, **data)
    db.add(source)
    db.flush()
    add_source_version(
        db,
        source,
        source.content,
        "Initial capture",
        allow_auto_approval=allow_auto_approval,
        use_model=index_externally,
        actor=actor,
    )
    audit(
        db,
        workspace_id,
        "source.ingested",
        "source",
        source.id,
        f"Imported {source.title}",
        actor=actor,
    )
    if job is not None and actor is not None:
        from .timeline import capture_event

        capture_event(
            db,
            job,
            actor,
            event_type="transcript" if source.kind == "transcript" else "source",
            client=client,
            summary=source.title,
            occurred_at=occurred_at,
            source=source,
        )
    db.commit()
    db.refresh(source)
    if index_externally:
        offer_to_engine(source)
    return source


def propose_knowledge_update(
    db: Session,
    target: Knowledge,
    statement: str,
    reason: str,
    evidence: str,
    actor: WorkspaceAccess | None = None,
) -> Proposal:
    """File a suggested correction to approved knowledge for human review.

    The evidence becomes its own immutable source (at the target's own
    sensitivity, so a correction is never more visible than what it corrects)
    and a single `update` or `contradiction` proposal points at the target.
    Nothing canonical changes until a person approves it, and approving it
    revises the target with this evidence.
    """
    target_source = db.get(Source, target.source_id)
    if target_source is None:
        raise ValueError("The knowledge to update has no source")
    source = Source(
        id=new_id("src"),
        workspace_id=target.workspace_id,
        title=f"Suggested correction: {statement[:80]}",
        kind="note",
        sensitivity=target_source.sensitivity,
        content=evidence,
    )
    db.add(source)
    db.flush()
    version = add_source_version(
        db,
        source,
        evidence,
        "Evidence for a suggested correction",
        create_proposals=False,
        actor=actor,
    )
    span = SourceSpan(
        id=new_id("span"),
        source_version_id=version.id,
        start_offset=0,
        end_offset=len(evidence),
        text=evidence,
        span_hash=content_hash(evidence),
    )
    db.add(span)
    opposite = ("<negated>" in statement_terms(statement)) != (
        "<negated>" in statement_terms(target.statement)
    )
    proposal = Proposal(
        id=new_id("prop"),
        workspace_id=target.workspace_id,
        source_id=source.id,
        type=target.type,
        statement=re.sub(r"\s+", " ", statement).strip(),
        rationale=f"Suggested by an agent: {reason}".strip(),
        source_excerpt=evidence[:600],
        summary=summarize(statement),
        tags=target.tags or "[]",
        relation="contradiction" if opposite else "update",
        target_knowledge_id=target.id,
    )
    db.add(proposal)
    db.flush()
    assessment = assess_proposal(
        proposal_id=proposal.id,
        statement=proposal.statement,
        declared_type=proposal.type,
        source_excerpt=evidence,
    )
    if assessment.has_notes:
        proposal.critic_notes = json.dumps(
            [
                {"severity": n.severity, "category": n.category, "message": n.message}
                for n in assessment.notes
            ],
            ensure_ascii=False,
        )
    db.add(
        ProposalEvidence(
            proposal_id=proposal.id, source_version_id=version.id, source_span_id=span.id
        )
    )
    audit(
        db,
        target.workspace_id,
        "proposal.correction_suggested",
        "proposal",
        proposal.id,
        f"Suggested {proposal.relation} of {target.id}",
        actor=actor,
    )
    db.commit()
    db.refresh(proposal)
    return proposal


def offer_to_engine(source: Source) -> str:
    """Hand captured content to the extraction engine, off the request path.

    Called after the commit, so a slow or unreachable engine delays nothing
    and can never roll back a capture that already succeeded. Returns the
    engine's document id, stored on the source, because that id is the only
    reliable link between the content we captured and the facts the engine
    later derives from it — the container-level `/inferred` list has been
    observed returning empty for documents that did produce inferences.

    A workspace id that cannot be expressed as a container tag is logged and
    skipped rather than raised: the content is already stored, and refusing the
    capture over an engine naming problem would lose the customer's data to
    make our indexing tidier. The capture is the system of record; the engine
    copy is a convenience.
    """
    engine = workspace_engine(get_engine(), Session.object_session(source), source.workspace_id)
    if engine.name == "deterministic":
        return ""
    try:
        tag = container_tag_for(source.workspace_id)
    except ContainerTagRejected as exc:
        log.warning("engine ingest skipped: %s", exc)
        return ""
    document_id = engine.ingest(
        content=source.content,
        container_tag=tag,
        metadata={
            "source_id": source.id,
            "title": source.title,
            "sensitivity": source.sensitivity,
            "kind": source.kind,
        },
    )
    if document_id:
        source.engine_document_id = document_id
        db = Session.object_session(source)
        if db is not None:
            db.commit()
    return document_id


def sync_derived_proposals(db: Session, scope: ReadScope, source_id: str, limit: int = 50) -> int:
    """Pull the engine's inferred facts for one source into the review queue.

    The engine derives facts from patterns across memories rather than being
    told them, so every row this writes is a proposal awaiting a human: it
    cannot reach canonical knowledge without the approval endpoint, which is
    the same status a locally extracted candidate gets.

    Facts are read from the source's own engine document, by the id stored at
    ingest. An unmatched source — captured before engine wiring, or one the
    engine never accepted — returns 0 rather than borrowing another source's
    facts; attaching a derived claim to the wrong source would corrupt the
    provenance chain the product exists to protect.

    Returns how many new proposals were created. An unreachable engine returns
    0 and changes nothing.
    """
    source = db.scalar(scope.apply(select(Source).where(Source.id == source_id), Source))
    if source is None:
        return 0
    engine = workspace_engine(get_engine(), db, source.workspace_id)
    if engine.name == "deterministic":
        return 0
    if not source.engine_document_id:
        return 0
    try:
        tag = container_tag_for(source.workspace_id)
    except ContainerTagRejected as exc:
        log.warning("engine derived sync skipped: %s", exc)
        return 0
    allow_auto_approval = _AUTO_APPROVAL_READ_SENSITIVITIES.issubset(scope.permitted)
    facts = engine.derived(source.engine_document_id, container_tag=tag, limit=limit)
    if not facts:
        return 0
    facts = [f for f in facts if f.memory_id and f.text]
    if not facts:
        return 0

    created = 0
    known = KnownStatements.load(db, source.workspace_id, scope)
    for fact in facts:
        # One engine fact, one proposal: re-syncing must not duplicate the
        # queue, and a fact the workspace already holds (from this source or
        # any other) is not worth a second review.
        if known.contains(fact.text[:5_000]):
            continue
        known.add(fact.text[:5_000])
        fact_type = (
            fact.fact_type
            if fact.fact_type
            in {
                "decision",
                "belief",
                "lesson",
                "thesis",
                "evidence",
                "framework",
                "story",
                "open_question",
            }
            else classify_statement(fact.text)
        )
        conflict_id, conflict_note = check_proposal_conflict(
            db, source.workspace_id, fact.text, fact_type, scope
        )
        proposal = Proposal(
            id=new_id("prop"),
            workspace_id=source.workspace_id,
            source_id=source.id,
            type=fact_type,
            statement=fact.text[:5_000],
            rationale=(
                f"Derived by the {engine.name} engine from "
                f"{fact.support_count} supporting memories. "
                "Review wording and evidence before approval."
            ),
            source_excerpt=fact.exact_quote if fact.exact_quote else "",
            engine_memory_id=fact.memory_id,
            conflict_with_id=conflict_id,
            conflict_note=conflict_note,
            inferred=True,
        )
        db.add(proposal)
        db.flush()

        # Critic pass for quality and grounding
        assessment = assess_proposal(
            proposal_id=proposal.id,
            statement=proposal.statement,
            declared_type=proposal.type,
            source_excerpt=proposal.source_excerpt,
        )
        if assessment.has_notes:
            proposal.critic_notes = json.dumps(
                [
                    {"severity": n.severity, "category": n.category, "message": n.message}
                    for n in assessment.notes
                ],
                ensure_ascii=False,
            )

        # Pin immutable source evidence
        version_id = db.scalar(
            select(func.max(SourceVersion.version)).where(SourceVersion.source_id == source.id)
        )
        latest = db.scalar(
            select(SourceVersion.id).where(
                SourceVersion.source_id == source.id,
                SourceVersion.version == version_id,
            )
        )
        if latest is not None:
            span_id = None
            if fact.exact_quote and fact.start_offset >= 0 and fact.end_offset > fact.start_offset:
                existing_span = db.scalar(
                    select(SourceSpan.id).where(
                        SourceSpan.source_version_id == latest,
                        SourceSpan.start_offset == fact.start_offset,
                        SourceSpan.end_offset == fact.end_offset,
                    )
                )
                if existing_span:
                    span_id = existing_span
                else:
                    new_span = SourceSpan(
                        id=new_id("span"),
                        source_version_id=latest,
                        start_offset=fact.start_offset,
                        end_offset=fact.end_offset,
                        text=fact.exact_quote,
                        span_hash=content_hash(fact.exact_quote),
                    )
                    db.add(new_span)
                    db.flush()
                    span_id = new_span.id

            db.add(
                ProposalEvidence(
                    proposal_id=proposal.id,
                    source_version_id=latest,
                    source_span_id=span_id,
                )
            )
            db.flush()
            if allow_auto_approval:
                evaluate_auto_approval(db, source.workspace_id, source, proposal)
        created += 1
    if created:
        audit(
            db,
            source.workspace_id,
            "proposals.derived",
            "source",
            source.id,
            f"{created} engine-derived proposals awaiting review",
        )
        db.commit()
    return created


def create_derived_proposal(
    db: Session,
    access: WorkspaceAccess,
    statement: str,
    rationale: str,
    premise_ids: list[str],
    fact_type: str | None = None,
) -> Proposal:
    premises: list[Knowledge] = []
    for premise_id in dict.fromkeys(premise_ids):
        premise = require_in_workspace(db, access, Knowledge, premise_id)
        if premise.status != "canonical" or premise.valid_to is not None:
            raise ValueError("Derived premises must be current canonical knowledge")
        premises.append(premise)
    if len(premises) < 2:
        raise ValueError("A derived proposal requires at least two distinct premises")
    anchor = max(
        premises,
        key=lambda item: SENSITIVITY_RANK.get(
            db.get(Source, item.source_id).sensitivity
            if db.get(Source, item.source_id)
            else "private",
            SENSITIVITY_RANK["private"],
        ),
    )
    source = db.get(Source, anchor.source_id)
    version = latest_source_version(db, source.id) if source else None
    if source is None or version is None:
        raise ValueError("The premise source has no immutable version")
    proposal = Proposal(
        id=new_id("prop"),
        workspace_id=access.workspace_id,
        source_id=source.id,
        type=fact_type or classify_statement(statement),
        statement=statement,
        rationale=rationale,
        source_excerpt="",
        relation="derives",
        inferred=True,
        derived_from=json.dumps([item.id for item in premises]),
        target_knowledge_id=None,
    )
    db.add(proposal)
    db.flush()
    assessment = assess_proposal(
        proposal_id=proposal.id,
        statement=proposal.statement,
        declared_type=proposal.type,
        source_excerpt="",
    )
    if assessment.has_notes:
        proposal.critic_notes = json.dumps(
            [
                {"severity": note.severity, "category": note.category, "message": note.message}
                for note in assessment.notes
            ],
            ensure_ascii=False,
        )
    db.add(
        ProposalEvidence(
            proposal_id=proposal.id,
            source_version_id=version.id,
            source_span_id=None,
        )
    )
    audit(
        db,
        access.workspace_id,
        "proposal.derived_created",
        "proposal",
        proposal.id,
        f"Derived from {len(premises)} approved items",
        actor=access,
    )
    db.commit()
    db.refresh(proposal)
    return proposal


def record_review_with_engine(proposal: Proposal, action: str, memory_id: str | None) -> bool:
    """Tell the engine how a review resolved, so its ranking matches ours.

    Our table decides; this only keeps the retrieval index in agreement. A
    failure here is logged, not raised: a disagreeing index must not undo a
    decision a human already made and we already stored.
    """
    if not memory_id:
        return False
    engine = workspace_engine(get_engine(), Session.object_session(proposal), proposal.workspace_id)
    if engine.name == "deterministic":
        return False
    return engine.review(container_tag_for(proposal.workspace_id), memory_id, action)


def _searchable_text(item: Knowledge) -> str:
    return f"{item.statement} {searchable_rationale(item.rationale)}".rstrip()


def _refresh_embedding(item: Knowledge) -> None:
    """A revision without a new vector must fall back to keyword retrieval."""
    embedder = get_embedder()
    vector = embedder.embed(_searchable_text(item)) if embedder else None
    item.embedding = json.dumps(vector) if vector else None
    item.embedding_model = embedder.model if embedder and vector else None
    item.embedding_version = item.version if vector else None


def approve_proposal(
    db: Session,
    proposal: Proposal,
    statement: str | None,
    rationale: str | None,
    actor: WorkspaceAccess | None = None,
    valid_from: datetime | None = None,
    supersedes_knowledge_id: str | None = None,
    tags: list[str] | None = None,
    update_target: Knowledge | None = None,
    entities: list[EntityRef] | None = None,
    timeframe: dict[str, datetime | None] | None = None,
    as_new: bool = False,
    confirmed: bool = False,
) -> Knowledge:
    """Make a proposal canonical.

    `confirmed` says a person read this one item, so it need not come up again
    in the checkup of approved knowledge. Bulk and automatic approval leave it
    unset.

    `timeframe` holds the reviewer's `as_of`, `review_by` and `expires_at`
    (only the keys present are applied). A time-sensitive proposal with no
    review-by date gets one `default_review_days` out.

    `entities` are the reviewer's choice of people, companies, projects and
    topics; None keeps the proposal's suggestions. Approval links them.

    With `update_target`, the proposal revises that approved item instead of
    creating a new one: a new revision carrying this proposal's wording and
    its evidence (source, version and span), so the history can say what
    changed and which source changed it. The caller resolves the target
    through the approver's own scope. Explicit supersession takes precedence
    over an in-place revision.
    """
    if proposal.status != "proposed":
        raise ValueError("Only proposed knowledge can be approved")
    premises: list[Knowledge] = []
    if proposal.relation == "derives":
        if as_new or supersedes_knowledge_id:
            raise ValueError("Derived proposals cannot be approved as new or superseded")
        try:
            for premise_id in dict.fromkeys(json.loads(proposal.derived_from or "[]")):
                if actor is None:
                    raise ValueError
                premise = require_in_workspace(db, actor, Knowledge, premise_id)
                if premise.status != "canonical" or premise.valid_to is not None:
                    raise ValueError
                premises.append(premise)
        except (HTTPException, TypeError, ValueError) as exc:
            raise ValueError("A premise of this derived fact is no longer current") from exc
        if len(premises) < 2:
            raise ValueError("A premise of this derived fact is no longer current")
    evidence = db.get(ProposalEvidence, proposal.id)
    if evidence is None:
        raise ValueError("Proposal has no immutable source evidence")
    # A proposal must be checkable against the exact bytes it came from, so
    # canonical wording is only ever created once a source version is pinned.
    # Resolved before the row is written: raising afterwards would leave an
    # approved proposal with no canonical item, which is worse than refusing.
    version = db.get(SourceVersion, evidence.source_version_id)
    if version is None or version.source_id != proposal.source_id:
        raise ValueError("Proposal evidence points at a source version that is gone")
    if evidence.source_span_id is not None:
        span = db.get(SourceSpan, evidence.source_span_id)
        if span is None or span.source_version_id != version.id:
            raise ValueError("Proposal evidence points at a source span that is gone")
    reasoning = rationale if rationale is not None else searchable_rationale(proposal.rationale)
    if (
        update_target is not None
        and proposal.relation in ("update", "contradiction")
        and supersedes_knowledge_id is None
    ):
        return _approve_as_update(
            db,
            proposal,
            update_target,
            evidence,
            statement,
            reasoning,
            tags,
            actor,
            entities,
            timeframe,
        )
    now = datetime.now(UTC)
    v_from = aware_utc(valid_from) or now
    old_item = None
    if supersedes_knowledge_id:
        old_item = (
            require_in_workspace(db, actor, Knowledge, supersedes_knowledge_id)
            if actor is not None
            else db.get(Knowledge, supersedes_knowledge_id)
        )
        if (
            old_item is None
            or old_item.workspace_id != proposal.workspace_id
            or old_item.status != "canonical"
            or old_item.valid_to is not None
        ):
            raise ValueError("The knowledge to supersede is not current")
    canonical = Knowledge(
        id=new_id("know"),
        version=1,
        workspace_id=proposal.workspace_id,
        proposal_id=proposal.id,
        source_id=proposal.source_id,
        type=proposal.type,
        statement=statement or proposal.statement,
        rationale=reasoning,
        source_excerpt=proposal.source_excerpt or version.content[:600],
        valid_from=v_from,
        approved_at=now,
        valid_to=None,
        superseded_by=None,
        inferred=proposal.inferred,
        summary=proposal.summary or "",
        tags=json.dumps(
            normalize_tags(tags) if tags is not None else parse_tags(proposal.tags),
            ensure_ascii=False,
        ),
    )
    apply_timeframe(canonical, timeframe, proposal.time_sensitive)
    if confirmed:
        canonical.last_reviewed_at = datetime.now(UTC)
    _refresh_embedding(canonical)
    proposal.status = "approved"
    db.add(canonical)
    db.flush()

    # If this proposal explicitly supersedes an existing canonical item
    if old_item is not None:
        old_item.superseded_by = canonical.id
        old_item.valid_to = v_from
        old_item.status = "superseded"
        db.add(
            KnowledgeEdge(
                id=new_id("edge"),
                workspace_id=canonical.workspace_id,
                from_knowledge_id=canonical.id,
                to_knowledge_id=old_item.id,
                relation="updates",
                proposal_id=proposal.id,
            )
        )
        audit(
            db,
            canonical.workspace_id,
            "knowledge.superseded",
            "knowledge",
            old_item.id,
            f"Superseded by {canonical.id} during approval of {proposal.id}",
            actor=actor,
        )
    if proposal.relation == "extends" and not as_new and update_target is not None:
        if update_target.status == "canonical" and update_target.valid_to is None:
            db.add(
                KnowledgeEdge(
                    id=new_id("edge"),
                    workspace_id=canonical.workspace_id,
                    from_knowledge_id=canonical.id,
                    to_knowledge_id=update_target.id,
                    relation="extends",
                    proposal_id=proposal.id,
                )
            )
    for premise in premises:
        db.add(
            KnowledgeEdge(
                id=new_id("edge"),
                workspace_id=canonical.workspace_id,
                from_knowledge_id=canonical.id,
                to_knowledge_id=premise.id,
                relation="derives",
                proposal_id=proposal.id,
            )
        )

    db.add(
        KnowledgeRevision(
            id=new_id("rev"),
            knowledge_id=canonical.id,
            revision=1,
            statement=canonical.statement,
            rationale=canonical.rationale,
            source_id=canonical.source_id,
            source_version_id=evidence.source_version_id,
            source_span_id=evidence.source_span_id,
            source_excerpt=canonical.source_excerpt,
            approved_at=now,
            change_note=(
                f"Initial approval (supersedes {supersedes_knowledge_id})"
                if supersedes_knowledge_id
                else "Initial approval"
            ),
        )
    )
    link_entities(
        db, canonical, entities if entities is not None else clean_refs(proposal.entities), actor
    )
    audit(
        db,
        canonical.workspace_id,
        "knowledge.approved",
        "knowledge",
        canonical.id,
        f"Approved {proposal.id}",
        actor=actor,
    )
    db.commit()
    db.refresh(canonical)
    return canonical


def get_or_create_workspace_policy(db: Session, workspace_id: str) -> WorkspacePolicy:
    policy = db.scalar(select(WorkspacePolicy).where(WorkspacePolicy.workspace_id == workspace_id))
    if policy is None:
        policy = WorkspacePolicy(
            id=new_id("wspol"),
            workspace_id=workspace_id,
            capture_approval_mode="always_review",
            auto_approve_enabled=False,
            auto_approve_types="note,lesson,evidence,fact",
            auto_approve_max_sensitivity="internal",
            require_clean_critic=True,
            require_zero_conflicts=True,
        )
        db.add(policy)
        db.commit()
        db.refresh(policy)
    return policy


def update_workspace_policy(
    db: Session, workspace_id: str, payload: WorkspacePolicyUpdate
) -> WorkspacePolicy:
    policy = get_or_create_workspace_policy(db, workspace_id)
    if payload.capture_approval_mode is not None:
        policy.capture_approval_mode = payload.capture_approval_mode
    elif payload.auto_approve_enabled is not None:
        policy.capture_approval_mode = (
            "auto_approve_all" if payload.auto_approve_enabled else "always_review"
        )
    policy.auto_approve_enabled = policy.capture_approval_mode != "always_review"
    if payload.auto_approve_types is not None:
        policy.auto_approve_types = payload.auto_approve_types
    if payload.auto_approve_max_sensitivity is not None:
        policy.auto_approve_max_sensitivity = payload.auto_approve_max_sensitivity
    if payload.require_clean_critic is not None:
        policy.require_clean_critic = payload.require_clean_critic
    if payload.require_zero_conflicts is not None:
        policy.require_zero_conflicts = payload.require_zero_conflicts
    db.commit()
    db.refresh(policy)
    return policy


def evaluate_auto_approval(
    db: Session,
    workspace_id: str,
    source: Source,
    proposal: Proposal,
    actor: WorkspaceAccess | None = None,
) -> bool:
    """Deterministically evaluate if a proposal qualifies for auto-approval.

    Governed strictly by deterministic WorkspacePolicy code. Never decided
    by prompt or model output.
    """
    if proposal.status != "proposed" or proposal.inferred:
        return False

    policy = db.scalar(select(WorkspacePolicy).where(WorkspacePolicy.workspace_id == workspace_id))
    if policy is None:
        return False
    mode = policy.capture_approval_mode or (
        "auto_approve_all" if policy.auto_approve_enabled else "always_review"
    )
    if mode == "always_review":
        return False
    if mode == "by_sensitivity":
        if source.sensitivity not in {"public", "internal"}:
            return False
    elif mode == "trusted_keys":
        if actor is None or actor.actor_kind != "token" or actor.credential_id is None:
            return False
        credential = db.get(ApiCredential, actor.credential_id)
        if credential is None or credential.workspace_id != workspace_id or not credential.trusted:
            return False
    elif mode == "auto_approve_all":
        src_rank = SENSITIVITY_RANK.get(source.sensitivity, 2)
        max_rank = SENSITIVITY_RANK.get(policy.auto_approve_max_sensitivity, 1)
        if src_rank > max_rank:
            return False
    else:
        return False

    # Check allowed types
    allowed_types = {t.strip().lower() for t in policy.auto_approve_types.split(",") if t.strip()}
    if proposal.type.lower() not in allowed_types:
        return False

    # Check conflicts
    if policy.require_zero_conflicts and proposal.conflict_with_id:
        return False

    # Check critic notes
    if policy.require_clean_critic and proposal.critic_notes:
        return False

    # All deterministic gates passed: mint canonical knowledge through standard approval gate
    try:
        approve_proposal(
            db,
            proposal,
            statement=None,
            rationale=None,
            actor=actor,
            timeframe=(
                {"expires_at": proposal.suggested_expires_at}
                if proposal.suggested_expires_at is not None
                else None
            ),
            as_new=False,
            confirmed=False,
        )
        audit(
            db,
            workspace_id,
            "proposal.auto_approved",
            "proposal",
            proposal.id,
            (
                f"Auto-approved via deterministic policy {policy.id} "
                f"(capture_approval_mode={mode}, type={proposal.type}, "
                f"sensitivity={source.sensitivity})"
                + (
                    f"; expires_at={proposal.suggested_expires_at.isoformat()} "
                    f"from “{proposal.expiry_phrase}”"
                    if proposal.suggested_expires_at is not None
                    else ""
                )
            ),
            actor=actor,
        )
        db.commit()
        return True
    except Exception as exc:
        log.warning("Auto-approval failed for proposal %s: %s", proposal.id, exc)
        return False


TIMEFRAME_FIELDS = ("as_of", "review_by", "expires_at")


def apply_timeframe(
    item: Knowledge, timeframe: dict[str, datetime | None] | None, time_sensitive: bool
) -> None:
    timeframe = timeframe or {}
    for key in TIMEFRAME_FIELDS:
        if key in timeframe:
            setattr(item, key, timeframe[key])
    if "review_by" not in timeframe and item.review_by is None and time_sensitive:
        item.review_by = datetime.now(UTC) + timedelta(days=get_settings().default_review_days)


def aware_utc(value: datetime | None) -> datetime | None:
    # SQLite hands back naive datetimes even for timezone-aware columns.
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC) if value is not None else None


def is_expired(item: Knowledge, now: datetime | None = None) -> bool:
    expires = aware_utc(item.expires_at)
    return expires is not None and expires <= (now or datetime.now(UTC))


def is_due_for_review(item: Knowledge, now: datetime | None = None) -> bool:
    due = aware_utc(item.review_by)
    return due is not None and due <= (now or datetime.now(UTC))


def set_timeframe(
    db: Session,
    item: Knowledge,
    changes: dict[str, datetime | None],
    actor: WorkspaceAccess | None,
) -> Knowledge:
    """Change an item's dates. Metadata only: the wording and revisions stay."""
    if item.status != "canonical":
        raise ValueError("Only approved knowledge has a time frame")
    applied = {key: value for key, value in changes.items() if key in TIMEFRAME_FIELDS}
    for key, value in applied.items():
        setattr(item, key, value)
    detail = ", ".join(
        f"{key}={value.date().isoformat() if value else 'cleared'}"
        for key, value in applied.items()
    )
    audit(db, item.workspace_id, "knowledge.timeframe", "knowledge", item.id, detail, actor=actor)
    db.commit()
    db.refresh(item)
    return item


def mark_reviewed(
    db: Session, item: Knowledge, next_review_days: int | None, actor: WorkspaceAccess | None
) -> Knowledge:
    """Record that a person checked the item and it still holds."""
    if item.status != "canonical":
        raise ValueError("Only approved knowledge can be reviewed")
    now = datetime.now(UTC)
    item.last_reviewed_at = now
    item.review_by = now + timedelta(days=next_review_days) if next_review_days else None
    audit(
        db,
        item.workspace_id,
        "knowledge.reviewed",
        "knowledge",
        item.id,
        f"Confirmed; next review {item.review_by.date().isoformat() if item.review_by else 'none'}",
        actor=actor,
    )
    db.commit()
    db.refresh(item)
    return item


def _approve_as_update(
    db: Session,
    proposal: Proposal,
    item: Knowledge,
    evidence: ProposalEvidence,
    statement: str | None,
    rationale: str,
    tags: list[str] | None,
    actor: WorkspaceAccess | None,
    entities: list[EntityRef] | None = None,
    timeframe: dict[str, datetime | None] | None = None,
) -> Knowledge:
    if item.workspace_id != proposal.workspace_id or item.status != "canonical":
        raise ValueError("The knowledge this proposal updates is not available")
    current = db.scalar(
        select(func.max(KnowledgeRevision.revision)).where(
            KnowledgeRevision.knowledge_id == item.id
        )
    )
    if current is None:
        raise ValueError("Knowledge item has no revision provenance")
    revision = current + 1
    wording = statement or proposal.statement
    excerpt = proposal.source_excerpt or ""
    db.add(
        KnowledgeRevision(
            id=new_id("rev"),
            knowledge_id=item.id,
            revision=revision,
            statement=wording,
            rationale=rationale,
            source_id=proposal.source_id,
            source_version_id=evidence.source_version_id,
            source_span_id=evidence.source_span_id,
            source_excerpt=excerpt,
            change_note=f"Updated by {proposal.id} ({proposal.relation}) with new evidence",
        )
    )
    merged = normalize_tags(
        [*parse_tags(item.tags), *(tags if tags is not None else parse_tags(proposal.tags))]
    )
    item.statement = wording
    item.rationale = rationale
    item.source_id = proposal.source_id
    item.source_excerpt = excerpt
    item.summary = proposal.summary or item.summary
    item.tags = json.dumps(merged, ensure_ascii=False)
    item.version = revision
    # New evidence restarts the clock: the old as-of date and review date
    # described the previous wording.
    item.as_of = None
    item.review_by = None
    apply_timeframe(item, timeframe, proposal.time_sensitive)
    item.last_reviewed_at = datetime.now(UTC)
    link_entities(
        db, item, entities if entities is not None else clean_refs(proposal.entities), actor
    )
    _refresh_embedding(item)
    proposal.status = "approved"
    audit(
        db,
        item.workspace_id,
        "knowledge.updated",
        "knowledge",
        item.id,
        f"Revision {revision} from {proposal.id} ({proposal.relation})",
        actor=actor,
    )
    db.commit()
    db.refresh(item)
    return item


def reject_proposal(
    db: Session,
    proposal: Proposal,
    reason: str,
    actor: WorkspaceAccess | None = None,
    *,
    commit: bool = True,
) -> Proposal:
    """Decline a pending proposal. The source and its spans are untouched."""
    if proposal.status != "proposed":
        raise ValueError("Only proposed knowledge can be rejected")
    proposal.status = "rejected"
    record_review_with_engine(proposal, "decline", proposal.engine_memory_id)
    audit(
        db,
        proposal.workspace_id,
        "proposal.rejected",
        "proposal",
        proposal.id,
        reason,
        actor=actor,
    )
    if commit:
        db.commit()
        db.refresh(proposal)
    return proposal


def supersede_knowledge(
    db: Session,
    item: Knowledge,
    statement: str,
    rationale: str,
    change_note: str,
    actor: WorkspaceAccess | None = None,
) -> Knowledge:
    if item.status == "retired":
        raise ValueError("Restore this item before changing its wording")
    current = db.scalar(
        select(KnowledgeRevision)
        .where(KnowledgeRevision.knowledge_id == item.id)
        .order_by(KnowledgeRevision.revision.desc())
    )
    if current is None:
        raise ValueError("Knowledge item has no revision provenance")
    revision = current.revision + 1
    db.add(
        KnowledgeRevision(
            id=new_id("rev"),
            knowledge_id=item.id,
            revision=revision,
            statement=statement,
            rationale=rationale,
            source_id=item.source_id,
            source_version_id=current.source_version_id,
            source_span_id=current.source_span_id,
            source_excerpt=current.source_excerpt,
            change_note=change_note,
        )
    )
    item.statement = statement
    item.rationale = rationale
    item.version = revision
    # Someone just wrote this wording, which is a check of it.
    item.last_reviewed_at = datetime.now(UTC)
    _refresh_embedding(item)
    audit(
        db,
        item.workspace_id,
        "knowledge.superseded",
        "knowledge",
        item.id,
        f"Created revision {revision}",
        actor=actor,
    )
    sync_fts_update(db, item)
    db.commit()
    db.refresh(item)
    return item


def backfill_provenance(db: Session, workspace_id: str) -> None:
    changed = False
    for source in db.scalars(select(Source).where(Source.workspace_id == workspace_id)).all():
        version = db.scalar(
            select(SourceVersion)
            .where(SourceVersion.source_id == source.id)
            .order_by(SourceVersion.version.desc())
        )
        if version is None:
            version = add_source_version(
                db,
                source,
                source.content,
                "Backfilled from pre-M2 source",
                create_proposals=False,
            )
            changed = True
        spans = list(
            db.scalars(select(SourceSpan).where(SourceSpan.source_version_id == version.id)).all()
        )
        for proposal in source.proposals:
            if db.get(ProposalEvidence, proposal.id) is not None:
                continue
            span = next(
                (candidate for candidate in spans if candidate.text == proposal.source_excerpt),
                None,
            )
            if span is None:
                span = SourceSpan(
                    id=new_id("span"),
                    source_version_id=version.id,
                    start_offset=max(source.content.find(proposal.source_excerpt), 0),
                    end_offset=max(source.content.find(proposal.source_excerpt), 0)
                    + len(proposal.source_excerpt),
                    text=proposal.source_excerpt,
                    span_hash=content_hash(proposal.source_excerpt),
                )
                db.add(span)
                db.flush()
            db.add(
                ProposalEvidence(
                    proposal_id=proposal.id,
                    source_version_id=version.id,
                    source_span_id=span.id,
                )
            )
            changed = True
    for item in db.scalars(select(Knowledge).where(Knowledge.workspace_id == workspace_id)).all():
        exists = db.scalar(
            select(KnowledgeRevision.id).where(KnowledgeRevision.knowledge_id == item.id)
        )
        if exists is not None:
            continue
        evidence = db.get(ProposalEvidence, item.proposal_id)
        if evidence is None:
            continue
        db.add(
            KnowledgeRevision(
                id=new_id("rev"),
                knowledge_id=item.id,
                revision=item.version,
                statement=item.statement,
                rationale=item.rationale,
                source_id=item.source_id,
                source_version_id=evidence.source_version_id,
                source_span_id=evidence.source_span_id,
                source_excerpt=item.source_excerpt,
                change_note="Backfilled from pre-M2 knowledge",
                approved_at=item.approved_at,
            )
        )
        changed = True
    if changed:
        db.commit()


def _query_terms(query: str) -> list[str]:
    stop = {
        "what",
        "when",
        "where",
        "which",
        "that",
        "this",
        "with",
        "from",
        "your",
        "about",
        "does",
        "have",
        "into",
        "how",
        "the",
        "and",
        "are",
        "our",
    }
    return [
        token
        for token in re.findall(r"[a-z0-9]+", query.lower())
        if len(token) > 2 and token not in stop
    ]


def _stated_first(items: list[Knowledge]) -> list[Knowledge]:
    return [item for item in items if not item.inferred] + [item for item in items if item.inferred]


def _knowledge_filters(
    knowledge_type: str | None, tag: str | None, entity_id: str | None = None
) -> list:
    filters = []
    if entity_id:
        filters.append(
            Knowledge.id.in_(
                select(KnowledgeEntity.knowledge_id).where(KnowledgeEntity.entity_id == entity_id)
            )
        )
    if knowledge_type:
        filters.append(Knowledge.type == knowledge_type)
    cleaned = normalize_tags([tag]) if tag else []
    if cleaned:
        # Tags are stored as a JSON list, so match the quoted element. LIKE
        # wildcards in the tag itself are escaped so they match literally.
        escaped = cleaned[0].replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        filters.append(Knowledge.tags.like(f'%"{escaped}"%', escape="\\"))
    return filters


def search_knowledge(
    db: Session,
    scope: ReadScope,
    query: str,
    limit: int = 20,
    as_of: datetime | None = None,
    include_superseded: bool = False,
    *,
    known_at: datetime | None = None,
    knowledge_type: str | None = None,
    tag: str | None = None,
    entity_id: str | None = None,
    lexical_only: bool = False,
) -> list[Knowledge]:
    return [
        item
        for item, _ in search_knowledge_scored(
            db,
            scope,
            query,
            limit,
            as_of,
            include_superseded,
            known_at=known_at,
            knowledge_type=knowledge_type,
            tag=tag,
            entity_id=entity_id,
            lexical_only=lexical_only,
        )
    ]


def search_knowledge_scored(
    db: Session,
    scope: ReadScope,
    query: str,
    limit: int = 20,
    as_of: datetime | None = None,
    include_superseded: bool = False,
    *,
    known_at: datetime | None = None,
    knowledge_type: str | None = None,
    tag: str | None = None,
    entity_id: str | None = None,
    lexical_only: bool = False,
) -> list[tuple[Knowledge, float | None]]:
    """Search canonical knowledge, optionally narrowed by type, tag and entity.

    Uses FTS5 BM25 ranking when available, falls back to ILIKE. Both paths
    respect workspace and sensitivity scoping through the same ReadScope,
    with valid-time filtering via as_of and system-time reconstruction via known_at.
    """
    if limit <= 0:
        return []
    as_of = aware_utc(as_of)
    known_at = aware_utc(known_at)
    if known_at is not None:
        return [
            (item, None)
            for item in _search_known_knowledge(
                db, scope, query, limit, as_of, known_at, knowledge_type, tag, entity_id
            )
        ]
    valid_statuses = (
        ["canonical", "superseded"] if (as_of is not None or include_superseded) else ["canonical"]
    )
    filters = _knowledge_filters(knowledge_type, tag, entity_id)
    filters.append(
        or_(
            Knowledge.expires_at.is_(None),
            Knowledge.expires_at > datetime.now(UTC),
        )
    )
    base = scope.apply(
        select(Knowledge).where(Knowledge.status.in_(valid_statuses), *filters),
        Knowledge,
    )

    if as_of is not None:
        base = base.where(or_(Knowledge.valid_from.is_(None), Knowledge.valid_from <= as_of)).where(
            or_(Knowledge.valid_to.is_(None), Knowledge.valid_to > as_of)
        )
    elif not include_superseded:
        base = base.where(Knowledge.valid_to.is_(None))

    if not query.strip():
        items = list(db.scalars(base.order_by(Knowledge.approved_at.desc()).limit(limit)))
        return [(item, None) for item in _stated_first(items)]

    terms = search_terms(query)
    if not terms:
        return []

    # Try hybrid retrieval first for live canonical search: reciprocal-rank
    # fusion of the dialect's keyword index (FTS5/BM25 or ts_rank_cd) with the
    # vector channel. Because search_fts indexes only status='canonical',
    # historical/time-travel queries (as_of / include_superseded) use the
    # full-status scored query below so superseded items are never omitted.
    # Filters apply after ranking, so rank a wider pool when they are set.
    has_user_filters = bool(knowledge_type or tag or entity_id)
    pool = min(limit * 5, 200) if has_user_filters else limit
    if as_of is None and not include_superseded:
        ranked = (
            search_fts_scored(db, query, limit=pool, scope=scope)
            if lexical_only
            else hybrid_search_scored(db, scope, query, limit=pool)
        )
        if ranked:
            items_stmt = scope.apply(
                select(Knowledge).where(
                    Knowledge.id.in_([kid for kid, _ in ranked]),
                    Knowledge.status.in_(valid_statuses),
                    Knowledge.valid_to.is_(None),
                    *filters,
                ),
                Knowledge,
            )
            by_id = {item.id: item for item in db.scalars(items_stmt)}
            if by_id:
                return sorted(
                    ((by_id[kid], score) for kid, score in ranked if kid in by_id),
                    key=lambda hit: hit[0].inferred,
                )[:limit]

    # ILIKE fallback (and historical / include_superseded path)
    rationale = func.nullif(Knowledge.rationale, _EXTRACTED_RATIONALE)
    stmt = base.where(
        or_(
            *(
                field.ilike(f"%{term}%")
                for term in terms
                for field in (Knowledge.search_text, Knowledge.statement, rationale)
            )
        )
    )
    candidates = list(db.scalars(stmt.limit(max(limit * 3, 20))).all())
    scored = []
    for item in candidates:
        words = Counter(
            re.findall(r"[^\W_]+", (item.search_text or _searchable_text(item)).lower())
        )
        if score := sum(words[term] for term in terms):
            scored.append((item, score))
    best = max((score for _, score in scored), default=1)
    top = sorted(scored, key=lambda hit: (hit[1], hit[0].approved_at), reverse=True)[:limit]
    return sorted(((item, score / best) for item, score in top), key=lambda hit: hit[0].inferred)


def _search_known_knowledge(
    db: Session,
    scope: ReadScope,
    query: str,
    limit: int,
    as_of: datetime | None,
    known_at: datetime,
    knowledge_type: str | None,
    tag: str | None,
    entity_id: str | None,
) -> list[Knowledge]:
    revision = KnowledgeRevision
    source = Source.__table__.alias("revision_source")
    latest = (
        select(revision.knowledge_id, func.max(revision.revision).label("version"))
        .join(Knowledge, Knowledge.id == revision.knowledge_id)
        .where(Knowledge.workspace_id == scope.workspace_id, revision.approved_at <= known_at)
        .group_by(revision.knowledge_id)
        .subquery()
    )
    replacement = Knowledge.__table__.alias("replacement")
    replaced = and_(replacement.c.approved_at <= known_at, Knowledge.valid_to.is_not(None))
    retired = (
        select(AuditEvent.action)
        .where(
            AuditEvent.workspace_id == scope.workspace_id,
            AuditEvent.resource_type == "knowledge",
            AuditEvent.resource_id == Knowledge.id,
            AuditEvent.action.in_(("knowledge.retired", "knowledge.restored")),
            AuditEvent.created_at <= known_at,
        )
        .order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc())
        .limit(1)
        .correlate(Knowledge)
        .scalar_subquery()
    )
    stmt = scope.apply(
        select(Knowledge, revision, replaced.label("replaced"), source.c.title)
        .join(latest, latest.c.knowledge_id == Knowledge.id)
        .join(
            revision,
            and_(revision.knowledge_id == Knowledge.id, revision.revision == latest.c.version),
        )
        .join(source, source.c.id == revision.source_id)
        .outerjoin(replacement, replacement.c.id == Knowledge.superseded_by)
        .where(
            revision.source_id.in_(scope.source_ids()),
            Knowledge.approved_at <= known_at,
            func.coalesce(retired, "") != "knowledge.retired",
            *_knowledge_filters(knowledge_type, tag, entity_id),
        ),
        Knowledge,
    )
    if as_of is None:
        stmt = stmt.where(or_(replacement.c.id.is_(None), ~replaced))
    else:
        stmt = stmt.where(
            or_(Knowledge.valid_from.is_(None), Knowledge.valid_from <= as_of),
            or_(replacement.c.id.is_(None), ~replaced, Knowledge.valid_to > as_of),
        )
    terms = search_terms(query)
    if not terms and query.strip():
        return []
    if terms:
        rationale = func.nullif(revision.rationale, _EXTRACTED_RATIONALE)
        stmt = stmt.where(
            or_(
                *(
                    field.ilike(f"%{term}%")
                    for term in terms
                    for field in (
                        revision.statement,
                        rationale,
                        revision.source_excerpt,
                        source.c.title,
                    )
                )
            )
        )
    scored = []
    for item, wording, was_replaced, title in db.execute(stmt):
        snapshot = Knowledge(
            id=item.id,
            workspace_id=item.workspace_id,
            proposal_id=item.proposal_id,
            type=item.type,
            inferred=item.inferred,
            version=wording.revision,
            approved_at=wording.approved_at,
            source_id=wording.source_id,
            source_excerpt=wording.source_excerpt,
            statement=wording.statement,
            rationale=wording.rationale,
            status="superseded" if was_replaced else "canonical",
            valid_from=item.valid_from,
            valid_to=item.valid_to if was_replaced else None,
            superseded_by=item.superseded_by if was_replaced else None,
            summary="",
            tags="[]",
        )
        searchable = f"{_searchable_text(snapshot)} {wording.source_excerpt} {title}"
        words = Counter(re.findall(r"[^\W_]+", searchable.lower()))
        score = sum(words[t] for t in terms)
        if terms and not score:
            continue
        scored.append(
            (
                not item.inferred,
                score,
                wording.approved_at,
                item.id,
                snapshot,
            )
        )
    scored.sort(key=lambda row: row[:4], reverse=True)
    return [row[4] for row in scored[:limit]]


def search_provenance(db: Session, scope: ReadScope, items: list[Knowledge]) -> dict[str, dict]:
    """Resolve exact source versions and spans for the wording actually returned."""
    versions = {item.id: item.version for item in items}
    result = {}
    for ids in _chunks(versions, size=400):
        # SQLite can probe the composite revision index for each OR arm, unlike tuple IN.
        exact_revisions = or_(
            *(
                and_(
                    KnowledgeRevision.knowledge_id == knowledge_id,
                    KnowledgeRevision.revision == versions[knowledge_id],
                )
                for knowledge_id in ids
            )
        )
        rows = db.execute(
            scope.apply(
                select(KnowledgeRevision, SourceSpan)
                .join(Source, Source.id == KnowledgeRevision.source_id)
                .outerjoin(SourceSpan, SourceSpan.id == KnowledgeRevision.source_span_id)
                .where(exact_revisions),
                Source,
            )
        )
        for revision, span in rows:
            result[revision.knowledge_id] = {
                "revision_id": revision.id,
                "source_version_id": revision.source_version_id,
                "source_span_id": revision.source_span_id,
                "span_start": span.start_offset if span else None,
                "span_end": span.end_offset if span else None,
                "source_excerpt": span.text if span else revision.source_excerpt,
            }
    return result


def latest_source_version(db: Session, source_id: str) -> SourceVersion | None:
    return db.scalar(
        select(SourceVersion)
        .where(SourceVersion.source_id == source_id)
        .order_by(SourceVersion.version.desc())
    )


def current_knowledge_filter():
    """Use the same validity window when selecting and verifying research evidence."""
    now = datetime.now(UTC)
    return and_(
        Knowledge.status == "canonical",
        Knowledge.valid_to.is_(None),
        or_(Knowledge.valid_from.is_(None), Knowledge.valid_from <= now),
        or_(Knowledge.expires_at.is_(None), Knowledge.expires_at > now),
    )


def _chunks(ids: Iterable[str], size: int = 500) -> Iterator[list[str]]:
    """Bounded IN lists: databases cap the number of bound parameters."""
    unique = list(dict.fromkeys(ids))
    for start in range(0, len(unique), size):
        yield unique[start : start + size]


def latest_source_versions(db: Session, source_ids: Iterable[str]) -> dict[str, SourceVersion]:
    """The newest version of each source, in one query per 500 sources."""
    found: dict[str, SourceVersion] = {}
    for ids in _chunks(source_ids):
        newest = (
            select(SourceVersion.source_id, func.max(SourceVersion.version).label("version"))
            .where(SourceVersion.source_id.in_(ids))
            .group_by(SourceVersion.source_id)
            .subquery()
        )
        rows = db.scalars(
            select(SourceVersion).join(
                newest,
                and_(
                    SourceVersion.source_id == newest.c.source_id,
                    SourceVersion.version == newest.c.version,
                ),
            )
        )
        found.update((row.source_id, row) for row in rows)
    return found


def knowledge_revision_counts(db: Session, knowledge_ids: Iterable[str]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for ids in _chunks(knowledge_ids):
        rows = db.execute(
            select(KnowledgeRevision.knowledge_id, func.count(KnowledgeRevision.id))
            .where(KnowledgeRevision.knowledge_id.in_(ids))
            .group_by(KnowledgeRevision.knowledge_id)
        )
        counts.update((knowledge_id, count) for knowledge_id, count in rows)
    return counts


def stale_knowledge_ids(db: Session, items: Iterable[Knowledge]) -> set[str]:
    """Which items rest on a sentence that is gone from the newest source version.

    A newer version alone is not enough: fixing a typo elsewhere in a note must
    not flag every fact the note ever produced. A derived fact has no single
    span, so any new version still asks for a re-check.
    """
    items = list(items)
    latest: dict[str, str] = {}
    for ids in _chunks(item.source_id for item in items):
        ranked = (
            select(
                SourceVersion.id,
                SourceVersion.source_id,
                func.row_number()
                .over(partition_by=SourceVersion.source_id, order_by=SourceVersion.version.desc())
                .label("position"),
            )
            .where(SourceVersion.source_id.in_(ids))
            .subquery()
        )
        rows = db.execute(select(ranked.c.source_id, ranked.c.id).where(ranked.c.position == 1))
        latest.update((source_id, version_id) for source_id, version_id in rows)

    evidence: dict[str, tuple[str, str | None]] = {}
    for ids in _chunks(item.id for item in items):
        ranked = (
            select(
                KnowledgeRevision.knowledge_id,
                KnowledgeRevision.source_version_id,
                KnowledgeRevision.source_span_id,
                func.row_number()
                .over(
                    partition_by=KnowledgeRevision.knowledge_id,
                    order_by=KnowledgeRevision.revision.desc(),
                )
                .label("position"),
            )
            .where(KnowledgeRevision.knowledge_id.in_(ids))
            .subquery()
        )
        rows = db.execute(
            select(ranked.c.knowledge_id, ranked.c.source_version_id, SourceSpan.span_hash)
            .outerjoin(SourceSpan, SourceSpan.id == ranked.c.source_span_id)
            .where(ranked.c.position == 1)
        )
        evidence.update((row[0], (row[1], row[2])) for row in rows)

    moved: list[tuple[str, str, str | None]] = []
    for item in items:
        newest, current = latest.get(item.source_id), evidence.get(item.id)
        if newest and current and current[0] != newest:
            moved.append((item.id, newest, current[1]))
    present: set[tuple[str, str]] = set()
    for ids in _chunks(version_id for _, version_id, span_hash in moved if span_hash):
        rows = db.execute(
            select(SourceSpan.source_version_id, SourceSpan.span_hash)
            .where(SourceSpan.source_version_id.in_(ids))
            .distinct()
        )
        present.update((version_id, span_hash) for version_id, span_hash in rows)
    return {
        knowledge_id
        for knowledge_id, version_id, span_hash in moved
        if not span_hash or (version_id, span_hash) not in present
    }


def knowledge_is_stale(db: Session, item: Knowledge) -> bool:
    return item.id in stale_knowledge_ids(db, [item])


def conflict_map(items: list[Knowledge]) -> dict[str, list[str]]:
    """Detect possible conflicts between canonical knowledge items.

    Two items conflict when they share significant terms but express opposite
    polarity (one affirms, the other denies). Also flags same-topic items of
    the same type with very high overlap as potential contradictions.
    """
    conflicts: dict[str, list[str]] = {item.id: [] for item in items}
    keyed = {item.id: _conflict_key(item.statement) for item in items}
    for index, left in enumerate(items):
        left_terms, left_negative, left_subject = keyed[left.id]
        for right in items[index + 1 :]:
            right_terms, right_negative, right_subject = keyed[right.id]
            if not left_terms or not right_terms:
                continue
            overlap = len(left_terms & right_terms) / max(len(left_terms | right_terms), 1)
            # Case 1: opposite polarity with high term overlap
            if left_negative != right_negative and overlap >= 0.50:
                conflicts[left.id].append(right.id)
                conflicts[right.id].append(left.id)
                continue
            # Case 2: same topic, same type, very high overlap — possible duplicate/contradiction
            if (
                left.type == right.type
                and left_subject == right_subject
                and overlap >= 0.70
                and left.id not in conflicts[right.id]
            ):
                conflicts[left.id].append(right.id)
                conflicts[right.id].append(left.id)
    return conflicts


def integrity_snapshot(db: Session, scope: ReadScope) -> dict:
    items = list(
        db.scalars(
            scope.apply(
                select(Knowledge).where(Knowledge.status == "canonical"),
                Knowledge,
            ).order_by(Knowledge.approved_at)
        ).all()
    )
    conflicts = conflict_map(items)
    stale = stale_knowledge_ids(db, items)
    issues = []
    for item in items:
        if item.id in stale:
            issues.append(
                {
                    "kind": "stale_source",
                    "knowledge_id": item.id,
                    "related_id": item.source_id,
                    "detail": "The source has a newer immutable version; review this knowledge again.",
                }
            )
        for related_id in conflicts[item.id]:
            if item.id < related_id:
                issues.append(
                    {
                        "kind": "possible_conflict",
                        "knowledge_id": item.id,
                        "related_id": related_id,
                        "detail": "These approved statements use highly similar terms with opposite polarity.",
                    }
                )
    return {
        "stale_count": sum(issue["kind"] == "stale_source" for issue in issues),
        "conflict_count": sum(issue["kind"] == "possible_conflict" for issue in issues),
        "issues": issues,
    }


# Words in a question that name no topic. Kept separate from `_query_terms`'s
# list so search recall is unchanged; this only decides what an answer must cover.
_QUESTION_WORDS = frozenset(
    "who why whom whose did was were can could should would will tell know "
    "explain describe give list show any some there their they them its for not "
    "you get gets has had his her all out per one use used many much long often "
    "than then under been being let may must want need itself instead versus".split()
)
_SUFFIXES = ("ations", "ation", "ings", "ing", "ed", "es", "s", "ly", "e", "y")

# An answer must cover at least half of what the question is about, counting
# rare words for more than common ones. Chosen on eval_sets/baseline.json and
# checked on the held-out eval_sets/studio.json.
ANSWER_COVERAGE = 0.5
# Most items `_combined_support` may stitch into one answer.
COMBINED_ITEMS = 3
_QUESTION_SPLIT = re.compile(
    r"(?:[?;]|\s\+)\s+|,?\s+and\s+(?=(?:what|who|when|where|which|how|why|is|are|"
    r"does|do|did|can|could|should|would|will)\b)",
    re.IGNORECASE,
)
_SUBJECT_PRONOUN = re.compile(r"\b(?:it|its|itself|they|their|them)\b", re.IGNORECASE)
_REMAIN_QUESTION = re.compile(r"^(why\s+should\s+.+?)\s+remain\b", re.IGNORECASE)
_COMPARISON = re.compile(
    r"\b(?:rather than|instead of)\s+(?:(?:a|an|the)\s+)?(?:generic\s+)?", re.IGNORECASE
)


def _stem(word: str) -> str:
    """Strip one ending, so 'pricing' meets 'price' but 'agentic' never meets 'agent'."""
    if word.endswith("ies"):
        word = f"{word[:-3]}y"
    for suffix in _SUFFIXES:
        if word.endswith(suffix) and len(word) - len(suffix) >= 3:
            word = word[: -len(suffix)]
            break
    return word[:-1] if len(word) > 4 and word[-1] == word[-2] else word


def _answer_terms(question: str) -> list[str]:
    """Distinct stems of the question's topic words."""
    return list(
        dict.fromkeys(_stem(term) for term in _query_terms(question) if term not in _QUESTION_WORDS)
    )


_ANSWER_EQUIVALENTS = {
    _stem(word): stems
    for group in map(str.split, PARAPHRASE_GROUPS)
    for stems in [frozenset(map(_stem, group))]
    for word in group
}
_ANSWER_EQUIVALENTS.update(
    {
        _stem("database"): frozenset(map(_stem, ("postgres", "postgresql", "sqlite"))),
        _stem("customer"): frozenset({_stem("tenant")}),
    }
)
_API_TERMS = frozenset(map(_stem, ("call", "request")))
_NO_EQUIVALENTS: frozenset[str] = frozenset()
_ANSWER_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
_NUMBER_WORD = (
    r"(?:one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|"
    r"fifteen|sixteen|seventeen|eighteen|nineteen|twenty|thirty|forty|fifty|sixty|seventy|"
    r"eighty|ninety|hundred|thousand)"
)
_NUMBER_WORD_RE = re.compile(rf"\b{_NUMBER_WORD}\b")
_DURATION_WINDOW = re.compile(
    rf"\b(?:within|for|up to)\s+(?:\d+(?:[.,]\d+)*|{_NUMBER_WORD}(?:[ -]{_NUMBER_WORD})*)"
    r"\s+(?:seconds?|minutes?|hours?|days?|weeks?|months?|years?)\b",
    re.IGNORECASE,
)
_LOCATION_PREDICATES = frozenset(map(_stem, ("base", "host", "locate", "store")))
_LOCATION_COMPLEMENT = re.compile(
    r"\b(?i:based|hosted|located|stored)\s+(?i:in|at|inside|outside|near)\s+"
    r"(?:(?i:the)\s+)?[A-Z][\w-]*\b"
)


def _term_weights(db: Session, scope: ReadScope, terms: list[str]) -> dict[str, float]:
    """How much each term says about the topic: rarer among readable facts is more.

    A word no approved fact contains weighs most, so a question about something
    the Brain has never heard of is not answered on the strength of its common
    words. Counted inside the caller's scope, so it reveals nothing private.
    """
    if not terms:
        return {}
    statement = func.lower(Knowledge.statement)
    row = db.execute(
        scope.apply(
            select(
                func.count(Knowledge.id),
                *(func.sum(case((statement.contains(term), 1), else_=0)) for term in terms),
            ).where(Knowledge.status == "canonical"),
            Knowledge,
        )
    ).one()
    total = row[0] or 0
    return {
        term: math.log(1 + total / (0.5 + (found or 0)))
        for term, found in zip(terms, row[1:], strict=True)
    }


def _answer_evidence(item: Knowledge) -> tuple[set[str], set[str]]:
    # A templated rationale ("Candidate extracted from an immutable source
    # span…") is on almost every item. Counting it let any question containing
    # "evidence", "source" or "review" match every fact in the brain.
    rationale = "" if item.rationale.startswith(_TEMPLATED_RATIONALES) else item.rationale
    statement = {_stem(word) for word in re.findall(r"[a-z0-9]+", item.statement.lower())}
    rationale_terms = {_stem(word) for word in re.findall(r"[a-z0-9]+", rationale.lower())}
    return statement, statement | rationale_terms


def _coverage(weights: dict[str, float], words: set[str]) -> float:
    total = sum(weights.values())
    return (
        sum(weight for term, weight in weights.items() if term in words) / total if total else 0.0
    )


def _paraphrase_coverage(weights: dict[str, float], statement: set[str]) -> float:
    exact = weights.keys() & statement
    matched: set[str] = set()
    used = set(exact)
    for term in weights:
        if term in exact:
            continue
        equivalents = _ANSWER_EQUIVALENTS.get(term, _NO_EQUIVALENTS)
        if "api" in exact and term in _API_TERMS:
            equivalents = _API_TERMS
        available = equivalents & statement - used
        if available:
            matched.add(term)
            used.update(available)
    if not matched or (not exact and len(matched) < 3):
        return 0.0
    return _coverage(weights, exact | matched)


def _typed_answer(
    question: str, candidates: list[Knowledge], weights: dict[str, float]
) -> list[Knowledge]:
    """Require a unique fact with both a topic anchor and the requested kind of value."""
    terms = set(weights)
    if not terms or _ANSWER_NUMBER.search(question):
        return []
    lower = question.lower().strip()
    if _NUMBER_WORD_RE.search(lower):
        return []
    if lower.startswith("how long "):
        if len(terms) < 2:
            return []

        def supports(item: Knowledge, words: set[str]) -> bool:
            matched = terms & words
            return (
                len(matched) >= 2
                and len(matched) * 2 >= len(terms)
                and bool(_DURATION_WINDOW.search(item.statement))
            )
    elif lower.rstrip("?").endswith(" window"):
        topic = terms - {"window"}
        if not topic:
            return []

        def supports(item: Knowledge, words: set[str]) -> bool:
            return topic <= words and bool(_DURATION_WINDOW.search(item.statement))
    elif lower.startswith("where ") and terms & _LOCATION_PREDICATES:
        topic = terms - _LOCATION_PREDICATES - {"geographical"}
        if len(topic) < 2:
            return []

        def supports(item: Knowledge, words: set[str]) -> bool:
            return topic <= words and bool(_LOCATION_COMPLEMENT.search(item.statement))
    else:
        return []

    supported = [item for item in candidates if supports(item, set(_answer_terms(item.statement)))]
    return supported if len(supported) == 1 else []


def _semantic_support(question: str, items: list[Knowledge]) -> set[str]:
    """Ids whose stored embedding is close to the question, when embeddings exist.

    Lets a paraphrase count as an answer when the words differ. Without an
    embedding provider this is empty and the term check alone decides.
    """
    embedder = get_embedder()
    if embedder is None or not items:
        return set()
    query_vec = embedder.embed(question)
    if not query_vec:
        return set()
    local = isinstance(embedder, LocalSemanticEmbedder)
    settings = get_settings()
    floor = settings.local_answer_min_similarity if local else settings.answer_min_similarity
    # A nearby embedding cannot establish an unmentioned named subject.
    names = set(
        _answer_terms(
            " ".join(word for word in re.findall(r"[^\W_]+", question)[1:] if word[0].isupper())
        )
    )
    terms = set(_answer_terms(question))
    supported: set[str] = set()
    for item in items:
        embedding = item.current_embedding
        if not embedding or item.embedding_model != embedder.model:
            continue
        vector = _parsed_embedding(item.id, item.version, embedding)
        if local:
            statement_terms, _ = _answer_evidence(item)
            # Lexical near misses may ask for a different fact about the same subject.
            # Keep the existing checks for those; this fallback is for paraphrases.
            if terms & statement_terms or names:
                continue
            if item.statement != _searchable_text(item):
                vector = tuple(embedder.embed(item.statement) or ())
        if vector and len(vector) == len(query_vec) and _cosine(query_vec, vector) >= floor:
            supported.add(item.id)
    return supported


def grounded_candidates(
    db: Session, scope: ReadScope, question: str, *, allow_local_semantic: bool = False
) -> tuple[list[Knowledge], list[Knowledge]]:
    """Return the search pool and all ranked answers before any display limits."""
    candidates = search_knowledge(db, scope, question, limit=12)
    candidates = [item for item in candidates if not is_expired(item)]
    weights = _term_weights(db, scope, _answer_terms(question))
    local = isinstance(get_embedder(), LocalSemanticEmbedder)
    semantic = (
        _semantic_support(question, candidates) if not local or allow_local_semantic else set()
    )
    numbers = set(_ANSWER_NUMBER.findall(question))
    eligible = [
        item for item in candidates if numbers <= set(_ANSWER_NUMBER.findall(item.statement))
    ]
    evidence = {item.id: _answer_evidence(item) for item in eligible}
    scores = {kid: _coverage(weights, wording) for kid, (_, wording) in evidence.items()}
    answering = [
        item
        for item in eligible
        if (not local and item.id in semantic) or scores[item.id] >= ANSWER_COVERAGE - 1e-9
    ]
    if not answering:
        scores = {
            kid: _paraphrase_coverage(weights, statement)
            for kid, (statement, _) in evidence.items()
        }
        answering = [item for item in eligible if scores[item.id] >= ANSWER_COVERAGE - 1e-9]
    # Lead with coverage of the question, using search order to break ties.
    answering.sort(key=lambda item: (-scores[item.id], item.id not in semantic))
    if not answering:
        answering = _typed_answer(question, candidates, weights)
    if not answering and local:
        semantic_answers = [item for item in eligible if item.id in semantic]
        if len(semantic_answers) == 1:
            answering = semantic_answers
    answering = _stated_first(answering)
    return candidates, answering


def _combined_support(
    db: Session,
    scope: ReadScope,
    question: str,
    candidates: list[Knowledge],
    *,
    max_items: int = COMBINED_ITEMS,
    required_names: frozenset[str] = frozenset(),
) -> list[Knowledge]:
    """The fewest candidates that together cover every topic term of the question.

    Stricter than the single-item floor, because stitching facts together is how
    a false premise gets answered: no term or number may be left over, every
    item must be about one same named subject, and each must add a term of its
    own besides names. A name (capitalised in the question, or a known person,
    company or project) may come from the item's source title or entities;
    every other term must come from its wording.
    """
    terms = set(_answer_terms(question))
    if not terms or not candidates:
        return []
    ids = [item.id for item in candidates]
    titles = dict(
        db.execute(
            scope.apply(
                select(Source.id, Source.title).where(
                    Source.id.in_({item.source_id for item in candidates})
                ),
                Source,
            )
        ).all()
    )
    subjects: dict[str, set[str]] = {item.id: set() for item in candidates}
    known: set[str] = set()
    for knowledge_id, kind, name, aliases in db.execute(
        select(KnowledgeEntity.knowledge_id, Entity.kind, Entity.name, Entity.aliases)
        .join(Entity, Entity.id == KnowledgeEntity.entity_id)
        .where(Entity.workspace_id == scope.workspace_id, KnowledgeEntity.knowledge_id.in_(ids))
    ):
        words = set(_answer_terms(" ".join([name, *parse_aliases(aliases)])))
        subjects[knowledge_id] |= words
        if kind != "topic":
            known |= words
    # The first word is capitalised whether or not it is a name.
    capitalised = [word for word in re.findall(r"[^\W_]+", question)[1:] if word[0].isupper()]
    names = (terms & (known | set(_answer_terms(" ".join(capitalised))))) | required_names
    needed = terms | required_names

    covers: list[tuple[Knowledge, set[str], set[str]]] = []
    for item in candidates:
        wording = needed & _answer_evidence(item)[1]
        subject = subjects[item.id] | set(_answer_terms(titles.get(item.source_id, "")))
        named = names & (wording | subject)
        if named and required_names <= named and wording - names:
            covers.append((item, wording | named, named))

    numbers = set(_ANSWER_NUMBER.findall(question))
    for size in range(1, max_items + 1):
        for group in combinations(covers, size):
            if set().union(*(words for _, words, _ in group)) != needed:
                continue
            if not set.intersection(*(named for _, _, named in group)):
                continue
            stated = " ".join(item.statement for item, _, _ in group)
            if not numbers <= set(_ANSWER_NUMBER.findall(stated)):
                continue
            if all(
                words - names - set().union(*(other for o, other, _ in group if o is not item))
                for item, words, _ in group
            ):
                return [item for item, _, _ in group]
    return []


def _compound_support(
    db: Session, scope: ReadScope, parts: list[str], candidates: list[Knowledge]
) -> list[Knowledge]:
    if len(parts) > COMBINED_ITEMS:
        return []
    supported: dict[str, Knowledge] = {}
    previous_names: set[str] = set()
    seen = {item.id for item in candidates}
    for part in parts:
        pool, answers = grounded_candidates(db, scope, part)
        candidates.extend(item for item in pool if item.id not in seen)
        seen.update(item.id for item in pool)
        words = re.findall(r"[^\W_]+", part)
        names = set(_answer_terms(" ".join(word for word in words[1:] if word[0].isupper())))
        if not names and _SUBJECT_PRONOUN.search(part):
            names = previous_names
            if not names:
                return []
        topics = set(_answer_terms(part)) - names
        for item in answers:
            _, wording = _answer_evidence(item)
            if names <= wording and (not names or topics & wording):
                break
        else:
            focus = _REMAIN_QUESTION.sub(r"\1", part)
            focus = _COMPARISON.sub(" ", focus)
            fallback = _combined_support(
                db, scope, focus, pool, max_items=1, required_names=frozenset(names)
            )
            if not fallback:
                return []
            item = fallback[0]
        supported[item.id] = item
        previous_names = names
    return list(supported.values())


def answer_question(
    db: Session, scope: ReadScope, question: str, *, write: bool = True
) -> ChatResponse:
    """Answer only from approved knowledge that actually addresses the question.

    Search ORs its terms for recall, so a single shared word is enough to come
    back as a match. That is right for browsing and wrong for answering:
    abstention is this product's safety signal, and a confident, cited
    non-answer is the failure it exists to prevent. An item therefore has to
    cover most of the question's topic terms (or, with embeddings configured,
    be semantically close) before it is cited as an answer. If neither check
    admits an item, conservative equivalents can supplement exact statement
    matches at the same coverage floor, or a unique fact may supply the
    requested kind of value with a matching topic. A few items that only
    together cover the whole question are cited too (`_combined_support`).
    When the question has separate clauses, every clause needs support.
    Matches that fall short are returned as `near_matches`, never as citations.

    With a chat model configured (and `write`), the answer is written in the
    model's words from the matching items and checked sentence by sentence
    (`answers.py`); otherwise it quotes the approved statements, one per line,
    so separate facts are never run together as if they were one answer.
    """
    parts = [part.strip() for part in _QUESTION_SPLIT.split(question) if part.strip()]
    candidates, answering = grounded_candidates(
        db, scope, question, allow_local_semantic=len(parts) == 1
    )
    if len(parts) > 1:
        matches = _stated_first(_compound_support(db, scope, parts, candidates))
        required = {item.id for item in matches}
    else:
        combined = _combined_support(db, scope, question, candidates)
        extra = [item for item in combined if item not in answering]
        matches = _stated_first(answering[: 5 - len(extra)] + extra)
        required = {item.id for item in combined} if len(combined) > 1 else set()
    near = [item for item in candidates if item not in matches][:3]
    source_ids = {item.source_id for item in [*matches, *near]}
    # Scoped by the same permission as the matches, so a citation can never
    # name a source the caller was not allowed to read.
    sources = {
        item.id: item
        for item in db.scalars(
            scope.apply(
                select(Source).where(Source.id.in_(source_ids)),
                Source,
            )
        ).all()
    }

    def cite(items: list[Knowledge]) -> list[Citation]:
        return [
            Citation(
                knowledge_id=item.id,
                source_id=item.source_id,
                source_title=sources[item.source_id].title,
                excerpt=item.source_excerpt,
                as_of=item.as_of,
                due_for_review=is_due_for_review(item),
                expired=is_expired(item),
            )
            for item in items
            if item.source_id in sources
        ]

    if not matches:
        if near:
            answer = (
                "I could not find approved knowledge that answers this. The closest approved "
                "items are listed as near matches, but they do not answer the question as asked."
            )
        else:
            answer = (
                "I could not find enough approved knowledge to answer that. Import a source "
                "or review the pending proposals first."
            )
        return ChatResponse(answer=answer, citations=[], grounded=False, near_matches=cite(near))
    written = write_answer(question, matches) if write else None
    if written is not None and written.sentences:
        cited_ids = list(
            dict.fromkeys(i for sentence in written.sentences for i in sentence.knowledge_ids)
        )
        by_id = {item.id: item for item in matches}
        cited = [by_id[i] for i in cited_ids]
        citations = cite(cited)
        readable = {citation.knowledge_id for citation in citations}
        sentences = [
            AnswerSentence(text=sentence.text, knowledge_ids=list(sentence.knowledge_ids))
            for sentence in written.sentences
            if all(i in readable for i in sentence.knowledge_ids)
        ]
        if sentences and required <= readable:
            return ChatResponse(
                answer=" ".join(sentence.text for sentence in sentences),
                citations=citations,
                grounded=True,
                written=True,
                sentences=sentences,
                dropped_sentences=written.dropped + len(written.sentences) - len(sentences),
            )
    quoted = sorted(matches, key=lambda item: item.id not in required)[:3]
    statements = "\n".join(item.statement.strip() for item in quoted)
    return ChatResponse(
        answer=statements,
        citations=cite(quoted),
        grounded=True,
        dropped_sentences=written.dropped if written is not None else 0,
    )


def seed_demo(db: Session, workspace_id: str) -> None:
    existing = db.scalar(select(func.count(Source.id)).where(Source.workspace_id == workspace_id))
    if (existing or 0) > 0:
        return
    samples = [
        SourceCreate(
            title="Founder interview — proprietary context",
            kind="interview",
            sensitivity="internal",
            content=(
                "We believe AI output becomes valuable when it is grounded in ideas the company has actually earned through experience. "
                "The Brain should preserve evidence and disagreement rather than flatten every comment into a single truth.\n\n"
                "I learned that asking for more content is usually the wrong starting point. The stronger question is what the company knows that its competitors cannot copy from the public internet."
            ),
        ),
        SourceCreate(
            title="Architecture decision — approval boundary",
            kind="decision",
            sensitivity="public",
            content=(
                "We decided that extracted statements remain proposals until a person approves the exact wording. "
                "Model confidence cannot grant authority because a valid data shape can still contain a wrong judgment.\n\n"
                "Every canonical item must link back to its original source excerpt so a reviewer can inspect why the system believes it."
            ),
        ),
        SourceCreate(
            title="Personal workflow notes",
            kind="note",
            sensitivity="private",
            content=(
                "A useful weekly workflow captures one project lesson, reviews unresolved proposals, and reuses one approved idea in two different outputs. "
                "The system should reduce the time spent reconstructing past reasoning without publishing anything automatically."
            ),
        ),
    ]
    for payload in samples:
        create_source_with_proposals(db, payload, workspace_id)

    proposals = list(
        db.scalars(
            select(Proposal)
            .where(Proposal.workspace_id == workspace_id)
            .order_by(Proposal.created_at)
            .limit(5)
        ).all()
    )
    for proposal in proposals:
        approve_proposal(db, proposal, None, None, as_new=False, confirmed=False)


def overview(db: Session, scope: ReadScope) -> dict:
    events = list(
        db.scalars(_audit_events_query(scope).order_by(AuditEvent.created_at.desc()).limit(6)).all()
    )
    status = engine_status(scope.workspace_id, db)
    return {
        **workspace_counts(db, scope),
        "recent_activity": [
            {
                "id": event.id,
                "action": event.action,
                "detail": event.detail,
                "created_at": event.created_at.astimezone(UTC).isoformat(),
            }
            for event in events
        ],
        "engine": {
            "name": status.name,
            "available": status.available,
            "detail": status.detail,
            "container_tag": status.container_tag,
            "degraded": status.degraded,
        },
    }


def _audit_events_query(scope: ReadScope):
    stmt = select(AuditEvent).where(AuditEvent.workspace_id == scope.workspace_id)
    if {"public", "internal", "private"} <= scope.permitted:
        return stmt
    readable_proposals = scope.apply(select(Proposal.id), Proposal)
    readable_knowledge = scope.apply(select(Knowledge.id), Knowledge)
    return stmt.where(
        or_(
            and_(
                AuditEvent.resource_type == "source",
                AuditEvent.resource_id.in_(scope.source_ids()),
            ),
            and_(
                AuditEvent.resource_type == "proposal",
                AuditEvent.resource_id.in_(readable_proposals),
            ),
            and_(
                AuditEvent.resource_type == "knowledge",
                AuditEvent.resource_id.in_(readable_knowledge),
            ),
        )
    )


def export_workspace_data(db: Session, scope: ReadScope) -> dict:
    # An export is a read, so it carries the caller's ReadScope like every
    # other collection read: a member's export omits private material the
    # list endpoints already hide from them. Root tables are filtered by
    # workspace AND sensitivity ceiling; child tables do not carry either —
    # they are reached through the ids of roots that are already in scope, so
    # a child can never be exported without its readable parent.
    workspace_id = scope.workspace_id
    sources = sorted(
        db.scalars(scope.apply(select(Source).order_by(Source.created_at), Source)).all(),
        key=lambda row: row.created_at,
    )
    source_ids = {row.id for row in sources}
    versions = sorted(
        db.scalars(
            select(SourceVersion)
            .where(SourceVersion.source_id.in_(source_ids))
            .order_by(SourceVersion.source_id, SourceVersion.version)
        ).all(),
        key=lambda row: (row.source_id, row.version),
    )
    version_ids = {row.id for row in versions}
    spans = sorted(
        db.scalars(select(SourceSpan).where(SourceSpan.source_version_id.in_(version_ids))).all(),
        key=lambda row: (row.source_version_id, row.start_offset),
    )
    proposals = sorted(
        db.scalars(scope.apply(select(Proposal).order_by(Proposal.created_at), Proposal)).all(),
        key=lambda row: row.created_at,
    )
    proposal_ids = {row.id for row in proposals}
    evidence = sorted(
        db.scalars(
            select(ProposalEvidence).where(ProposalEvidence.proposal_id.in_(proposal_ids))
        ).all(),
        key=lambda row: row.proposal_id,
    )
    knowledge = sorted(
        db.scalars(scope.apply(select(Knowledge).order_by(Knowledge.approved_at), Knowledge)).all(),
        key=lambda row: row.approved_at,
    )
    knowledge_ids = {row.id for row in knowledge}
    knowledge_edges = (
        list(
            db.scalars(
                select(KnowledgeEdge).where(
                    KnowledgeEdge.workspace_id == workspace_id,
                    KnowledgeEdge.from_knowledge_id.in_(knowledge_ids),
                    KnowledgeEdge.to_knowledge_id.in_(knowledge_ids),
                )
            )
        )
        if knowledge_ids
        else []
    )
    revisions = sorted(
        db.scalars(
            select(KnowledgeRevision)
            .join(Source, Source.id == KnowledgeRevision.source_id)
            .where(
                KnowledgeRevision.knowledge_id.in_(knowledge_ids),
                Source.id.in_(scope.source_ids()),
            )
        ).all(),
        key=lambda row: (row.knowledge_id, row.revision),
    )
    # Entity links travel with the knowledge they belong to; an entity is
    # exported only when it is linked to an exported item or visible on its own.
    entity_links = sorted(
        db.scalars(
            select(KnowledgeEntity).where(KnowledgeEntity.knowledge_id.in_(knowledge_ids))
        ).all(),
        key=lambda row: (row.knowledge_id, row.entity_id),
    )
    entity_ids = {row.entity_id for row in entity_links}
    entity_rows = sorted(
        db.scalars(
            select(Entity).where(
                Entity.workspace_id == workspace_id,
                or_(Entity.id.in_(entity_ids), Entity.id.in_(visible_entity_ids(scope))),
            )
        ).all(),
        key=lambda row: row.created_at,
    )
    # The question set travels only with an export that can read everything
    # it may cite; a member's export leaves it out.
    eval_questions = (
        list(
            db.scalars(
                select(EvalQuestion)
                .where(EvalQuestion.workspace_id == workspace_id)
                .order_by(EvalQuestion.created_at)
            )
        )
        if {"public", "internal", "private"} <= scope.permitted
        else []
    )
    events = sorted(
        db.scalars(_audit_events_query(scope).order_by(AuditEvent.created_at)).all(),
        key=lambda row: row.created_at,
    )

    def timestamp(value: datetime) -> str:
        return value.isoformat()

    return {
        "schema_version": 4,
        "exported_from": "open-intelligence-brain",
        "workspace": {"id": workspace_id},
        "sources": [
            {
                "id": row.id,
                "workspace_id": row.workspace_id,
                "title": row.title,
                "kind": row.kind,
                "sensitivity": row.sensitivity,
                "content": row.content,
                "created_at": timestamp(row.created_at),
                **({"expires_at": timestamp(row.expires_at)} if row.expires_at else {}),
            }
            for row in sources
        ],
        "source_versions": [
            {
                "id": row.id,
                "source_id": row.source_id,
                "version": row.version,
                "content_hash": row.content_hash,
                "content": row.content,
                "parser_version": row.parser_version,
                "change_note": row.change_note,
                "created_at": timestamp(row.created_at),
            }
            for row in versions
        ],
        "source_spans": [
            {
                "id": row.id,
                "source_version_id": row.source_version_id,
                "start_offset": row.start_offset,
                "end_offset": row.end_offset,
                "text": row.text,
                "span_hash": row.span_hash,
                "speaker": row.speaker,
            }
            for row in spans
        ],
        "proposals": [
            {
                "id": row.id,
                "source_id": row.source_id,
                "type": row.type,
                "statement": row.statement,
                "rationale": row.rationale,
                "source_excerpt": row.source_excerpt,
                "status": row.status,
                "critic_notes": row.critic_notes or "",
                "summary": row.summary or "",
                "tags": row.tags or "[]",
                "conflict_with_id": (
                    row.conflict_with_id if row.conflict_with_id in knowledge_ids else None
                ),
                "conflict_note": (
                    row.conflict_note if row.conflict_with_id in knowledge_ids else None
                ),
                "relation": (
                    "new"
                    if row.target_knowledge_id and row.target_knowledge_id not in knowledge_ids
                    else row.relation or "new"
                ),
                "inferred": bool(row.inferred),
                "derived_from": json.dumps(
                    [
                        premise
                        for premise in json.loads(row.derived_from or "[]")
                        if premise in knowledge_ids
                    ]
                ),
                "target_knowledge_id": (
                    row.target_knowledge_id if row.target_knowledge_id in knowledge_ids else None
                ),
                "confidence": row.confidence,
                "entities": row.entities or "[]",
                "time_sensitive": bool(row.time_sensitive),
                "suggested_expires_at": (
                    timestamp(row.suggested_expires_at) if row.suggested_expires_at else None
                ),
                "expiry_phrase": row.expiry_phrase or "",
                "created_at": timestamp(row.created_at),
            }
            for row in proposals
        ],
        "proposal_evidence": [
            {
                "proposal_id": row.proposal_id,
                "source_version_id": row.source_version_id,
                "source_span_id": row.source_span_id,
            }
            for row in evidence
        ],
        "knowledge": [
            {
                "id": row.id,
                "proposal_id": row.proposal_id,
                "source_id": row.source_id,
                "type": row.type,
                "statement": row.statement,
                "rationale": row.rationale,
                "source_excerpt": row.source_excerpt,
                "status": row.status,
                "version": row.version,
                "valid_from": timestamp(row.valid_from) if row.valid_from else None,
                "valid_to": timestamp(row.valid_to) if row.valid_to else None,
                "superseded_by": row.superseded_by,
                "inferred": bool(row.inferred),
                "summary": row.summary or "",
                "tags": row.tags or "[]",
                "approved_at": timestamp(row.approved_at),
                **{
                    key: timestamp(getattr(row, key)) if getattr(row, key) else None
                    for key in (*TIMEFRAME_FIELDS, "last_reviewed_at")
                },
            }
            for row in knowledge
        ],
        "knowledge_edges": [
            {
                "id": row.id,
                "workspace_id": row.workspace_id,
                "from_knowledge_id": row.from_knowledge_id,
                "to_knowledge_id": row.to_knowledge_id,
                "relation": row.relation,
                "proposal_id": row.proposal_id,
                "created_at": timestamp(row.created_at),
            }
            for row in knowledge_edges
        ],
        "knowledge_revisions": [
            {
                "id": row.id,
                "knowledge_id": row.knowledge_id,
                "revision": row.revision,
                "statement": row.statement,
                "rationale": row.rationale,
                "source_id": row.source_id,
                "source_version_id": row.source_version_id,
                "source_span_id": row.source_span_id,
                "source_excerpt": row.source_excerpt,
                "change_note": row.change_note,
                "approved_at": timestamp(row.approved_at),
            }
            for row in revisions
        ],
        "entities": [
            {
                "id": row.id,
                "kind": row.kind,
                "name": row.name,
                "key": row.key,
                "aliases": row.aliases or "[]",
                "created_at": timestamp(row.created_at),
            }
            for row in entity_rows
        ],
        "knowledge_entities": [
            {"knowledge_id": row.knowledge_id, "entity_id": row.entity_id} for row in entity_links
        ],
        "eval_questions": [
            {
                "id": row.id,
                "question": row.question,
                "expected_ids": row.expected_ids or "[]",
                "expect_abstain": row.expect_abstain,
                "note": row.note or "",
                "created_at": timestamp(row.created_at),
            }
            for row in eval_questions
        ],
        "audit_events": [
            {
                "id": row.id,
                "action": row.action,
                "resource_type": row.resource_type,
                "resource_id": row.resource_id,
                "detail": row.detail,
                "created_at": timestamp(row.created_at),
            }
            for row in events
        ],
    }


def _has_non_token_audit_event(db: Session, workspace_id: str) -> bool:
    return (
        db.scalar(
            select(AuditEvent.id)
            .where(
                AuditEvent.workspace_id == workspace_id,
                func.substr(AuditEvent.action, 1, 6) != "token.",
            )
            .limit(1)
        )
        is not None
    )


def _restore_reference_blockers(db: Session, backup: dict) -> list[str]:
    """Restore keeps every id, so each row must name parents inside the backup.

    A child row that names a parent outside the backup would attach to
    whatever record already has that id, possibly in another workspace, and an
    id that already exists on this deployment must never be written again.
    """

    def collection(name: str) -> list:
        value = backup.get(name)
        return value if isinstance(value, list) else []

    blockers = []
    malformed = sorted(
        name
        for name in _TRANSFER_COLLECTIONS
        if name in backup
        and (
            not isinstance(backup[name], list)
            or any(not isinstance(row, dict) for row in backup[name])
        )
    )
    if malformed:
        blockers.append(f"Invalid collections: {', '.join(malformed)}")
    keyed = [
        name
        for name in _TRANSFER_COLLECTIONS
        if name not in ("proposal_evidence", "knowledge_entities")
    ]
    ids: dict[str, set[str]] = {}
    bad_ids = Counter()
    for name in keyed:
        seen: set[str] = set()
        for row in collection(name):
            row_id = row.get("id") if isinstance(row, dict) else None
            if not isinstance(row_id, str) or not row_id or row_id in seen:
                bad_ids[name] += 1
                continue
            seen.add(row_id)
        ids[name] = seen
    if bad_ids:
        blockers.append(
            "Backup rows with a missing or duplicate id: "
            + ", ".join(f"{key}={count}" for key, count in sorted(bad_ids.items()))
        )
    dangling = Counter()
    for name, field, target, needed in _TRANSFER_REFERENCES:
        for row in collection(name):
            if not isinstance(row, dict):
                continue
            value = row.get(field)
            if (value is None and needed) or (value is not None and value not in ids[target]):
                dangling[f"{name}.{field}"] += 1
    if dangling:
        blockers.append(
            "Backup references rows it does not contain: "
            + ", ".join(f"{key}={count}" for key, count in sorted(dangling.items()))
        )
    existing = Counter()
    for name in keyed:
        model = _TRANSFER_MODELS[name]
        values = sorted(ids[name])
        for start in range(0, len(values), 500):
            existing[name] += (
                db.scalar(
                    select(func.count(model.id)).where(model.id.in_(values[start : start + 500]))
                )
                or 0
            )
    taken = {name: count for name, count in existing.items() if count}
    if taken:
        blockers.append(
            "Backup ids already exist on this deployment: "
            + ", ".join(f"{name}={count}" for name, count in sorted(taken.items()))
        )
    return blockers


def restore_preview(db: Session, backup: dict, workspace_id: str) -> dict:
    required = {
        "sources",
        "source_versions",
        "source_spans",
        "proposals",
        "proposal_evidence",
        "knowledge",
        "knowledge_revisions",
        "audit_events",
    }
    schema_version = backup.get("schema_version", 0)
    blockers = []
    if schema_version not in (3, 4):
        blockers.append("Only schema version 3 or 4 backups can be restored")
    missing = sorted(required - backup.keys())
    if missing:
        blockers.append(f"Missing collections: {', '.join(missing)}")
    knowledge_rows = backup.get("knowledge", [])
    proposal_rows = backup.get("proposals", [])
    if not isinstance(knowledge_rows, list):
        blockers.append("Invalid knowledge collection")
        knowledge_rows = []
    if not isinstance(proposal_rows, list):
        blockers.append("Invalid proposals collection")
        proposal_rows = []
    knowledge_ids = {
        row["id"]
        for row in knowledge_rows
        if isinstance(row, dict) and isinstance(row.get("id"), str) and row["id"]
    }
    proposal_ids = {
        row["id"]
        for row in proposal_rows
        if isinstance(row, dict) and isinstance(row.get("id"), str) and row["id"]
    }
    invalid_premises = 0
    for row in proposal_rows:
        if not isinstance(row, dict):
            invalid_premises += 1
            continue
        raw_premises = row.get("derived_from", "[]")
        try:
            premise_ids = (
                json.loads(raw_premises) if isinstance(raw_premises, str) else raw_premises
            )
        except (TypeError, ValueError):
            premise_ids = None
        if not isinstance(premise_ids, list) or any(
            not isinstance(premise_id, str) or premise_id not in knowledge_ids
            for premise_id in premise_ids
        ):
            invalid_premises += 1
    if invalid_premises:
        blockers.append(f"Invalid proposal derived_from references: {invalid_premises}")

    edge_rows = backup.get("knowledge_edges", [])
    if "knowledge_edges" in backup and not isinstance(edge_rows, list):
        blockers.append("Invalid knowledge_edges collection")
        edge_rows = []
    valid_relations = {"updates", "extends", "derives"}
    seen_edge_ids: set[str] = set()
    seen_edge_triples: set[tuple[str, str, str]] = set()
    duplicate_edge_ids = 0
    duplicate_edge_triples = 0
    invalid_edges = 0
    for row in edge_rows:
        if not isinstance(row, dict):
            invalid_edges += 1
            continue
        edge_id = row.get("id")
        from_id = row.get("from_knowledge_id")
        to_id = row.get("to_knowledge_id")
        relation = row.get("relation")
        proposal_id = row.get("proposal_id")
        if not all(
            (
                isinstance(edge_id, str) and bool(edge_id),
                isinstance(from_id, str) and bool(from_id),
                isinstance(to_id, str) and bool(to_id),
                isinstance(relation, str) and bool(relation),
                "created_at" in row,
                "proposal_id" in row,
            )
        ):
            invalid_edges += 1
            continue
        row_invalid = (
            relation not in valid_relations
            or from_id not in knowledge_ids
            or to_id not in knowledge_ids
            or (
                proposal_id is not None
                and (not isinstance(proposal_id, str) or proposal_id not in proposal_ids)
            )
        )
        try:
            _parse_timestamp(row["created_at"])
        except (TypeError, ValueError):
            row_invalid = True
        if row_invalid:
            invalid_edges += 1
        if edge_id in seen_edge_ids:
            duplicate_edge_ids += 1
        seen_edge_ids.add(edge_id)
        triple = (from_id, to_id, relation)
        if triple in seen_edge_triples:
            duplicate_edge_triples += 1
        seen_edge_triples.add(triple)
    if invalid_edges:
        blockers.append(f"Invalid knowledge_edges rows: {invalid_edges}")
    if duplicate_edge_ids:
        blockers.append(f"Duplicate knowledge_edges ids: {duplicate_edge_ids}")
    if duplicate_edge_triples:
        blockers.append(f"Duplicate knowledge_edges relation triples: {duplicate_edge_triples}")
    # A restore writes into the caller's workspace. A backup belonging to another
    # workspace is refused rather than silently re-homed into this one.
    backup_workspace = (backup.get("workspace") or {}).get("id")
    if backup_workspace and backup_workspace != workspace_id:
        blockers.append("This backup belongs to a different workspace")
    foreign = {
        "sources": sum(
            1
            for row in backup.get("sources", [])
            if row.get("workspace_id", workspace_id) != workspace_id
        ),
        "knowledge": sum(
            1 for row in knowledge_rows if row.get("workspace_id", workspace_id) != workspace_id
        ),
    }
    leaked = {name: count for name, count in foreign.items() if count}
    if leaked:
        blockers.append(
            "Backup rows belong to another workspace: "
            + ", ".join(f"{name}={count}" for name, count in sorted(leaked.items()))
        )
    blockers.extend(_restore_reference_blockers(db, backup))
    empty_workspace = all(
        (db.scalar(select(func.count(model.id)).where(model.workspace_id == workspace_id)) or 0)
        == 0
        for model in (Source, Proposal, Knowledge)
    ) and not _has_non_token_audit_event(db, workspace_id)
    if not empty_workspace:
        blockers.append("Restore requires an empty workspace; existing data is never overwritten")
    counts = {
        key: len(backup.get(key, []))
        for key in sorted(required)
        if isinstance(backup.get(key, []), list)
    }
    return {
        "schema_version": schema_version,
        "valid": not blockers,
        "empty_workspace": empty_workspace,
        "counts": counts,
        "blockers": blockers,
    }


def _parse_timestamp(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def restore_workspace(db: Session, backup: dict, workspace_id: str) -> dict:
    preview = restore_preview(db, backup, workspace_id)
    if not preview["valid"]:
        raise ValueError("; ".join(preview["blockers"]))
    try:
        _write_restore(db, backup, workspace_id)
    except IntegrityError as exc:
        # Row-level security can hide another workspace's ids from the preview;
        # the primary key still refuses them here.
        db.rollback()
        raise ValueError("Backup ids already exist on this deployment") from exc
    return preview


def _write_restore(db: Session, backup: dict, workspace_id: str) -> None:
    for row in backup["sources"]:
        db.add(
            Source(
                id=row["id"],
                workspace_id=workspace_id,
                title=row["title"],
                kind=row["kind"],
                sensitivity=row["sensitivity"],
                content=row["content"],
                created_at=_parse_timestamp(row["created_at"]),
                expires_at=_parse_timestamp(row["expires_at"]) if row.get("expires_at") else None,
            )
        )
    db.flush()
    for row in backup["source_versions"]:
        db.add(
            SourceVersion(
                id=row["id"],
                source_id=row["source_id"],
                version=row["version"],
                content_hash=row["content_hash"],
                content=row["content"],
                parser_version=row["parser_version"],
                change_note=row["change_note"],
                created_at=_parse_timestamp(row["created_at"]),
            )
        )
    db.flush()
    for row in backup["source_spans"]:
        db.add(SourceSpan(**row))
    db.flush()
    for row in backup["proposals"]:
        proposal_data = {
            key: value for key, value in row.items() if key not in ("created_at", "workspace_id")
        }
        if proposal_data.get("suggested_expires_at"):
            proposal_data["suggested_expires_at"] = _parse_timestamp(
                proposal_data["suggested_expires_at"]
            )
        db.add(
            Proposal(
                **proposal_data,
                workspace_id=workspace_id,
                created_at=_parse_timestamp(row["created_at"]),
            )
        )
    db.flush()
    for row in backup["proposal_evidence"]:
        db.add(ProposalEvidence(**row))
    db.flush()
    dated = (*TIMEFRAME_FIELDS, "last_reviewed_at")
    for row in backup["knowledge"]:
        k_data = {
            key: value
            for key, value in row.items()
            if key
            not in ("approved_at", "workspace_id", "valid_from", "valid_to", "search_text", *dated)
        }
        if "valid_from" in row and row["valid_from"]:
            k_data["valid_from"] = _parse_timestamp(row["valid_from"])
        if "valid_to" in row and row["valid_to"]:
            k_data["valid_to"] = _parse_timestamp(row["valid_to"])
        for key in dated:
            if row.get(key):
                k_data[key] = _parse_timestamp(row[key])
        db.add(
            Knowledge(
                **k_data,
                workspace_id=workspace_id,
                approved_at=_parse_timestamp(row["approved_at"]),
            )
        )
    db.flush()
    for row in backup.get("knowledge_edges", []):
        db.add(
            KnowledgeEdge(
                id=row["id"],
                workspace_id=workspace_id,
                from_knowledge_id=row["from_knowledge_id"],
                to_knowledge_id=row["to_knowledge_id"],
                relation=row["relation"],
                proposal_id=row["proposal_id"],
                created_at=_parse_timestamp(row["created_at"]),
            )
        )
    db.flush()
    for row in backup["knowledge_revisions"]:
        db.add(
            KnowledgeRevision(
                **{key: value for key, value in row.items() if key != "approved_at"},
                approved_at=_parse_timestamp(row["approved_at"]),
            )
        )
    db.flush()
    # Optional collections: backups written before entities existed lack them.
    for row in backup.get("entities", []):
        db.add(
            Entity(
                **{
                    key: value
                    for key, value in row.items()
                    if key not in ("created_at", "workspace_id")
                },
                workspace_id=workspace_id,
                created_at=_parse_timestamp(row["created_at"]),
            )
        )
    db.flush()
    for row in backup.get("knowledge_entities", []):
        db.add(KnowledgeEntity(knowledge_id=row["knowledge_id"], entity_id=row["entity_id"]))
    db.flush()
    for row in backup.get("eval_questions", []):
        db.add(
            EvalQuestion(
                **{
                    key: value
                    for key, value in row.items()
                    if key not in ("created_at", "workspace_id")
                },
                workspace_id=workspace_id,
                created_at=_parse_timestamp(row["created_at"]),
            )
        )
    db.flush()
    for row in backup["audit_events"]:
        db.add(
            AuditEvent(
                **{
                    key: value
                    for key, value in row.items()
                    if key not in ("created_at", "workspace_id")
                },
                workspace_id=workspace_id,
                created_at=_parse_timestamp(row["created_at"]),
            )
        )
    sync_search_index(
        db, list(db.scalars(select(Knowledge).where(Knowledge.workspace_id == workspace_id)))
    )
    db.commit()


# Transfer: an admin-confirmed import of another workspace's backup into a new,
# empty workspace. Unlike restore, every row gets a fresh id so the source
# workspace can live on the same deployment, and every reference is rewritten
# so citations, evidence and revision history stay linked. Only the
# collections below travel; anything else in the archive (grants, API keys,
# members, sessions, connections) is dropped, and no credential is created.
_TRANSFER_COLLECTIONS = (
    "sources",
    "source_versions",
    "source_spans",
    "proposals",
    "proposal_evidence",
    "knowledge",
    "knowledge_edges",
    "knowledge_revisions",
    "entities",
    "knowledge_entities",
    "eval_questions",
    "audit_events",
)
# Row fields that name the source deployment's principals or services. They
# mean nothing (or too much) in the receiving workspace.
_TRANSFER_DROPPED_FIELDS = frozenset(
    {"workspace_id", "actor_kind", "actor_id", "engine_memory_id", "search_text"}
)
_CREDENTIAL_MARKERS = ("token", "secret", "password", "credential", "api_key", "grant", "session")
# (collection, field, target collection, required)
_TRANSFER_REFERENCES = (
    ("source_versions", "source_id", "sources", True),
    ("source_spans", "source_version_id", "source_versions", True),
    ("proposals", "source_id", "sources", True),
    ("proposals", "conflict_with_id", "knowledge", False),
    ("proposals", "target_knowledge_id", "knowledge", False),
    ("proposal_evidence", "proposal_id", "proposals", True),
    ("proposal_evidence", "source_version_id", "source_versions", True),
    ("proposal_evidence", "source_span_id", "source_spans", False),
    ("knowledge", "proposal_id", "proposals", True),
    ("knowledge", "source_id", "sources", True),
    ("knowledge", "superseded_by", "knowledge", False),
    ("knowledge_edges", "from_knowledge_id", "knowledge", True),
    ("knowledge_edges", "to_knowledge_id", "knowledge", True),
    ("knowledge_edges", "proposal_id", "proposals", False),
    ("knowledge_revisions", "knowledge_id", "knowledge", True),
    ("knowledge_revisions", "source_id", "sources", True),
    ("knowledge_revisions", "source_version_id", "source_versions", True),
    ("knowledge_revisions", "source_span_id", "source_spans", False),
    ("knowledge_entities", "knowledge_id", "knowledge", True),
    ("knowledge_entities", "entity_id", "entities", True),
)
_TRANSFER_MODELS = {
    "sources": Source,
    "source_versions": SourceVersion,
    "source_spans": SourceSpan,
    "proposals": Proposal,
    "proposal_evidence": ProposalEvidence,
    "knowledge": Knowledge,
    "knowledge_edges": KnowledgeEdge,
    "knowledge_revisions": KnowledgeRevision,
    "entities": Entity,
    "knowledge_entities": KnowledgeEntity,
    "eval_questions": EvalQuestion,
    "audit_events": AuditEvent,
}


def _looks_like_credential(name: str) -> bool:
    lowered = name.lower()
    return any(marker in lowered for marker in _CREDENTIAL_MARKERS)


def _transfer_dropped(backup: dict) -> list[str]:
    """Name everything in the archive that a transfer will not carry."""
    dropped = [
        key
        for key, value in backup.items()
        if key not in _TRANSFER_COLLECTIONS
        and isinstance(value, list | dict)
        and key != "workspace"
    ]
    fields: set[str] = set()
    for name in _TRANSFER_COLLECTIONS:
        columns = _TRANSFER_MODELS[name].__table__.columns
        for row in backup.get(name) or []:
            if isinstance(row, dict):
                fields.update(
                    f"{name}.{key}"
                    for key in row
                    if key != "workspace_id"
                    and (
                        key in _TRANSFER_DROPPED_FIELDS
                        or key not in columns
                        or _looks_like_credential(key)
                    )
                )
    return sorted(dropped) + sorted(fields)


def _row_ids(backup: dict, name: str) -> set[str]:
    return {row["id"] for row in backup.get(name) or [] if isinstance(row, dict) and row.get("id")}


def transfer_preview(db: Session, backup: dict, workspace_id: str) -> dict:
    required = {
        "sources",
        "source_versions",
        "source_spans",
        "proposals",
        "proposal_evidence",
        "knowledge",
        "knowledge_revisions",
        "audit_events",
    }
    schema_version = backup.get("schema_version", 0)
    blockers = []
    if schema_version not in (3, 4):
        blockers.append("Only schema version 3 or 4 backups can be transferred")
    missing = sorted(required - backup.keys())
    if missing:
        blockers.append(f"Missing collections: {', '.join(missing)}")
    source_workspace = (backup.get("workspace") or {}).get("id")
    if not source_workspace:
        blockers.append("This backup does not name the workspace it came from")
    elif source_workspace == workspace_id:
        blockers.append("This backup belongs to this workspace; use restore instead")
    foreign = {
        name: sum(
            1
            for row in backup.get(name) or []
            if row.get("workspace_id", source_workspace) != source_workspace
        )
        for name in ("sources", "proposals", "knowledge", "entities", "eval_questions")
    }
    leaked = {name: count for name, count in foreign.items() if count}
    if leaked:
        blockers.append(
            "Backup rows belong to a third workspace: "
            + ", ".join(f"{name}={count}" for name, count in sorted(leaked.items()))
        )
    if not missing:
        dangling = Counter()
        for name, field, target, needed in _TRANSFER_REFERENCES:
            known = _row_ids(backup, target)
            for row in backup.get(name) or []:
                value = row.get(field)
                if (value is None and needed) or (
                    value is not None and needed and value not in known
                ):
                    dangling[f"{name}.{field}"] += 1
        if dangling:
            blockers.append(
                "Backup references rows it does not contain: "
                + ", ".join(f"{key}={count}" for key, count in sorted(dangling.items()))
            )
    empty_workspace = all(
        (db.scalar(select(func.count(model.id)).where(model.workspace_id == workspace_id)) or 0)
        == 0
        for model in (Source, Proposal, Knowledge, Entity, EvalQuestion)
    ) and not _has_non_token_audit_event(db, workspace_id)
    if not empty_workspace:
        blockers.append("Transfer requires an empty workspace; existing data is never overwritten")
    counts = {
        key: len(backup.get(key, []))
        for key in _TRANSFER_COLLECTIONS
        if isinstance(backup.get(key, []), list)
    }
    return {
        "schema_version": schema_version,
        "valid": not blockers,
        "empty_workspace": empty_workspace,
        "counts": counts,
        "blockers": blockers,
        "source_workspace_id": source_workspace,
        "dropped": _transfer_dropped(backup),
    }


def _transfer_row(model, row: dict, **overrides):
    columns = model.__table__.columns
    data = {}
    for key, value in row.items():
        if key not in columns or key in _TRANSFER_DROPPED_FIELDS or _looks_like_credential(key):
            continue
        if isinstance(value, str) and isinstance(columns[key].type, DateTime):
            value = _parse_timestamp(value)
        data[key] = value
    data.update(overrides)
    return model(**data)


def transfer_workspace(
    db: Session,
    backup: dict,
    workspace_id: str,
    actor: WorkspaceAccess | None = None,
) -> dict:
    """Import another workspace's backup into this empty one under fresh ids."""
    preview = transfer_preview(db, backup, workspace_id)
    if not preview["valid"]:
        raise ValueError("; ".join(preview["blockers"]))

    id_map: dict[str, str] = {}
    for name in _TRANSFER_COLLECTIONS:
        for old in sorted(_row_ids(backup, name)):
            prefix = old.split("_", 1)[0] if "_" in old else "id"
            id_map[old] = new_id(prefix[:12])

    def ref(value: str | None) -> str | None:
        return id_map.get(value) if value is not None else None

    def rows(name: str) -> list[dict]:
        return [row for row in backup.get(name) or [] if isinstance(row, dict)]

    owned = {"workspace_id": workspace_id}
    for row in rows("sources"):
        db.add(_transfer_row(Source, row, id=id_map[row["id"]], **owned))
    db.flush()
    for row in rows("source_versions"):
        db.add(
            _transfer_row(
                SourceVersion, row, id=id_map[row["id"]], source_id=id_map[row["source_id"]]
            )
        )
    db.flush()
    for row in rows("source_spans"):
        db.add(
            _transfer_row(
                SourceSpan,
                row,
                id=id_map[row["id"]],
                source_version_id=id_map[row["source_version_id"]],
            )
        )
    db.flush()
    # Links between proposals and knowledge point both ways, so they are set
    # once both sides exist.
    for row in rows("proposals"):
        db.add(
            _transfer_row(
                Proposal,
                row,
                id=id_map[row["id"]],
                source_id=id_map[row["source_id"]],
                conflict_with_id=None,
                target_knowledge_id=None,
                derived_from=json.dumps(
                    [
                        id_map[premise]
                        for premise in json.loads(row.get("derived_from") or "[]")
                        if premise in id_map
                    ]
                ),
                **owned,
            )
        )
    db.flush()
    for row in rows("proposal_evidence"):
        db.add(
            _transfer_row(
                ProposalEvidence,
                row,
                proposal_id=id_map[row["proposal_id"]],
                source_version_id=id_map[row["source_version_id"]],
                source_span_id=ref(row.get("source_span_id")),
            )
        )
    db.flush()
    imported: list[Knowledge] = []
    for row in rows("knowledge"):
        item = _transfer_row(
            Knowledge,
            row,
            id=id_map[row["id"]],
            proposal_id=id_map[row["proposal_id"]],
            source_id=id_map[row["source_id"]],
            superseded_by=None,
            **owned,
        )
        db.add(item)
        imported.append(item)
    db.flush()
    for row in rows("proposals"):
        proposal = db.get(Proposal, id_map[row["id"]])
        proposal.conflict_with_id = ref(row.get("conflict_with_id"))
        proposal.target_knowledge_id = ref(row.get("target_knowledge_id"))
    for row in rows("knowledge"):
        db.get(Knowledge, id_map[row["id"]]).superseded_by = ref(row.get("superseded_by"))
    db.flush()
    for row in rows("knowledge_edges"):
        db.add(
            _transfer_row(
                KnowledgeEdge,
                row,
                id=id_map[row["id"]],
                from_knowledge_id=id_map[row["from_knowledge_id"]],
                to_knowledge_id=id_map[row["to_knowledge_id"]],
                proposal_id=ref(row.get("proposal_id")),
                **owned,
            )
        )
    db.flush()
    for row in rows("knowledge_revisions"):
        db.add(
            _transfer_row(
                KnowledgeRevision,
                row,
                id=id_map[row["id"]],
                knowledge_id=id_map[row["knowledge_id"]],
                source_id=id_map[row["source_id"]],
                source_version_id=id_map[row["source_version_id"]],
                source_span_id=ref(row.get("source_span_id")),
            )
        )
    db.flush()
    for row in rows("entities"):
        db.add(_transfer_row(Entity, row, id=id_map[row["id"]], **owned))
    db.flush()
    for row in rows("knowledge_entities"):
        db.add(
            KnowledgeEntity(
                knowledge_id=id_map[row["knowledge_id"]], entity_id=id_map[row["entity_id"]]
            )
        )
    db.flush()
    for row in rows("eval_questions"):
        try:
            expected = json.loads(row.get("expected_ids") or "[]")
        except (TypeError, ValueError):
            expected = []
        db.add(
            _transfer_row(
                EvalQuestion,
                row,
                id=id_map[row["id"]],
                expected_ids=json.dumps([id_map[k] for k in expected if k in id_map]),
                **owned,
            )
        )
    db.flush()
    for row in rows("audit_events"):
        resource_id = row.get("resource_id")
        db.add(
            _transfer_row(
                AuditEvent,
                row,
                id=id_map[row["id"]],
                resource_id=id_map.get(resource_id, resource_id),
                **owned,
            )
        )
    audit(
        db,
        workspace_id,
        "workspace.transferred",
        "workspace",
        workspace_id,
        f"Imported a backup of workspace {preview['source_workspace_id']}",
        actor=actor,
    )
    sync_search_index(db, imported)
    db.commit()
    return {**preview, "remapped_ids": len(id_map)}


def _write_embeddings(
    db: Session,
    embedder: EmbeddingProvider,
    pending: list[tuple[str, int, str]],
    eligible,
) -> int:
    # Release the read transaction before model calls; only hold write locks for updates.
    db.commit()
    vectors = [(item_id, version, embedder.embed(text)) for item_id, version, text in pending]
    count = 0
    for item_id, version, vec in vectors:
        if not vec:
            continue
        result = db.execute(
            update(Knowledge)
            .where(Knowledge.id == item_id, Knowledge.version == version, *eligible)
            .values(
                embedding=json.dumps(vec),
                embedding_model=embedder.model,
                embedding_version=version,
            )
        )
        count += result.rowcount
    db.commit()
    return count


def _needs_embedding(model: str):
    return or_(
        Knowledge.embedding.is_(None),
        Knowledge.embedding_model.is_distinct_from(model),
        Knowledge.embedding_version.is_distinct_from(Knowledge.version),
    )


def backfill_knowledge_embeddings(db: Session, embedder: EmbeddingProvider) -> int:
    """Fill missing, stale and incompatible vectors without changing canonical wording."""
    eligible_source = (
        select(Source.id)
        .where(
            Source.id == Knowledge.source_id,
            Source.workspace_id == Knowledge.workspace_id,
            *source_available(),
        )
        .exists()
    )
    eligible = (
        Knowledge.status == "canonical",
        Knowledge.valid_to.is_(None),
        or_(Knowledge.expires_at.is_(None), Knowledge.expires_at > datetime.now(UTC)),
        eligible_source,
        _needs_embedding(embedder.model),
    )
    if isinstance(embedder, LocalSemanticEmbedder):
        pending_id = db.scalar(select(Knowledge.id).where(*eligible).limit(1))
        db.commit()
        if pending_id is None or embedder.prepare() is None:
            return 0
    last_id = ""
    count = 0
    while items := db.scalars(
        select(Knowledge).where(*eligible, Knowledge.id > last_id).order_by(Knowledge.id).limit(32)
    ).all():
        last_id = items[-1].id
        pending = [(item.id, item.version, _searchable_text(item)) for item in items]
        count += _write_embeddings(db, embedder, pending, eligible)
    return count


def reindex_knowledge_embeddings(
    db: Session, workspace_id: str, force: bool = False
) -> dict[str, int]:
    """Recompute embeddings for canonical knowledge in a workspace.

    Can fill in missing embeddings or re-embed everything if force=True.
    Also rebuilds full-text search index to keep hybrid search in parity.
    """
    embedder = get_embedder()
    eligible = select(Source.id).where(Source.workspace_id == workspace_id, *source_available())
    items = db.scalars(
        select(Knowledge).where(
            Knowledge.workspace_id == workspace_id,
            Knowledge.status.in_(("canonical", "superseded")),
            Knowledge.source_id.in_(eligible),
        )
    ).all()

    embedded_count = 0
    skipped_count = 0
    if embedder is not None:
        pending = []
        for item in items:
            if (
                not force
                and item.embedding
                and item.embedding_version == item.version
                and item.embedding_model == embedder.model
            ):
                skipped_count += 1
                continue
            pending.append((item.id, item.version, _searchable_text(item)))
        embedded_count = _write_embeddings(
            db, embedder, pending, (Knowledge.source_id.in_(eligible),)
        )

    fts_rebuilt = 0
    try:
        from .retrieval import rebuild_fts

        fts_rebuilt = rebuild_fts(db)
    except Exception as exc:
        log.warning("FTS rebuild during reindex failed: %s", exc)

    return {
        "total": len(items),
        "embedded": embedded_count,
        "skipped": skipped_count,
        "fts_rebuilt": fts_rebuilt,
    }


MAGIC_ENCRYPTED_HEADER = b"OIB_ENC_V1:"


def _derive_fernet_key(passphrase: str, salt: bytes) -> bytes:
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        iterations=100_000,
    )
    return base64.urlsafe_b64encode(kdf.derive(passphrase.encode("utf-8")))


def encrypt_backup_data(backup_data: dict, passphrase: str) -> bytes:
    """Encrypt backup JSON using Fernet with a passphrase-derived key."""
    from cryptography.fernet import Fernet

    raw_json = json.dumps(backup_data, ensure_ascii=False).encode("utf-8")
    salt = os.urandom(16)
    key = _derive_fernet_key(passphrase, salt)
    f = Fernet(key)
    ciphertext = f.encrypt(raw_json)
    return MAGIC_ENCRYPTED_HEADER + salt + ciphertext


def decrypt_backup_data(encrypted_bytes: bytes, passphrase: str) -> dict:
    """Decrypt backup data using passphrase."""
    from cryptography.fernet import Fernet

    if not encrypted_bytes.startswith(MAGIC_ENCRYPTED_HEADER):
        raise ValueError("Invalid encrypted backup format: missing magic header")
    offset = len(MAGIC_ENCRYPTED_HEADER)
    salt = encrypted_bytes[offset : offset + 16]
    ciphertext = encrypted_bytes[offset + 16 :]
    key = _derive_fernet_key(passphrase, salt)
    f = Fernet(key)
    try:
        decrypted = f.decrypt(ciphertext)
    except Exception as exc:
        raise ValueError("Decryption failed: incorrect passphrase or corrupted data") from exc
    return json.loads(decrypted.decode("utf-8"))


def redact_source(db: Session, source: Source, actor: WorkspaceAccess) -> None:
    """Hide immutable evidence without destroying a canonical revision's references."""
    if source.redacted_at is not None:
        # Redacting again cleans up copies stored since, or before scrubbing existed.
        scrub_redacted_source(db, source)
        db.commit()
        return
    source.redacted_at = datetime.now(UTC)
    db.execute(
        update(EpisodicEvent)
        .where(EpisodicEvent.source_id == source.id)
        .values(redacted_at=source.redacted_at)
    )
    for item in db.scalars(select(Knowledge).where(Knowledge.source_id == source.id)):
        item.embedding = None
        item.embedding_version = None
        item.embedding_model = None
        item.search_text = ""
        sync_fts_delete(db, item.id)
    scrub_redacted_source(db, source)
    audit(db, source.workspace_id, "source.redacted", "source", source.id, actor=actor)
    db.commit()


def execute_source_deletion(
    db: Session,
    source: Source,
    actor: WorkspaceAccess | None = None,
) -> dict[str, object]:
    """Execute reviewed deletion of a source and its unapproved children.

    Fails closed (raises ValueError) if any canonical knowledge item or
    knowledge revision depends on this source or its versions/spans.
    """
    from .studio import InterviewSession

    canonical_count = (
        db.scalar(select(func.count(Knowledge.id)).where(Knowledge.source_id == source.id)) or 0
    )
    revision_count = (
        db.scalar(
            select(func.count(KnowledgeRevision.id)).where(KnowledgeRevision.source_id == source.id)
        )
        or 0
    )
    if canonical_count > 0 or revision_count > 0:
        raise ValueError("Deletion is blocked while approved knowledge depends on this source.")

    version_ids = list(
        db.scalars(select(SourceVersion.id).where(SourceVersion.source_id == source.id)).all()
    )
    span_ids = (
        list(
            db.scalars(
                select(SourceSpan.id).where(SourceSpan.source_version_id.in_(version_ids))
            ).all()
        )
        if version_ids
        else []
    )
    proposal_ids = list(
        db.scalars(select(Proposal.id).where(Proposal.source_id == source.id)).all()
    )

    # Clear InterviewSession references if any point to this source
    for session_row in db.scalars(
        select(InterviewSession).where(InterviewSession.source_id == source.id)
    ).all():
        session_row.source_id = None

    if proposal_ids:
        db.execute(
            ProposalEvidence.__table__.delete().where(
                ProposalEvidence.proposal_id.in_(proposal_ids)
            )
        )
        db.execute(Proposal.__table__.delete().where(Proposal.id.in_(proposal_ids)))

    if span_ids:
        db.execute(SourceSpan.__table__.delete().where(SourceSpan.id.in_(span_ids)))

    if version_ids:
        db.execute(SourceVersion.__table__.delete().where(SourceVersion.id.in_(version_ids)))

    source_id = source.id
    source_title = source.title
    workspace_id = source.workspace_id

    db.execute(EpisodicEvent.__table__.delete().where(EpisodicEvent.source_id == source_id))
    db.delete(source)
    audit(
        db,
        workspace_id,
        "source.deleted",
        "source",
        source_id,
        f"Deleted source '{source_title}' ({len(version_ids)} versions, {len(span_ids)} spans, {len(proposal_ids)} proposals)",
        actor=actor,
    )
    db.commit()

    return {
        "source_id": source_id,
        "deleted": True,
        "versions_deleted": len(version_ids),
        "spans_deleted": len(span_ids),
        "proposals_deleted": len(proposal_ids),
        "detail": f"Deleted source {source_id} and {len(proposal_ids)} unapproved proposals.",
    }
