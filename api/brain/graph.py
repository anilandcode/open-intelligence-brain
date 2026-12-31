"""Read-only graph of sources, canonical knowledge, and governed memory relations.

Typed updates, extends, and derives edges come from append-only stored history;
same-source siblings and semantic similarity remain explicitly heuristic.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from .access import ReadScope
from .entities import entities_for_items
from .models import Knowledge, KnowledgeEdge, Source
from .services import is_expired

log = logging.getLogger(__name__)

# Similarity heuristics use this minimum cosine similarity (0..1).
# 0.35 linked most pairs under typical sentence embeddings; 0.5 keeps the links
# that read as "about the same thing".
SIMILARITY_THRESHOLD = 0.5
# Guard the O(n²) pairwise pass on large brains.
MAX_NODES = 400


# --- similarity (ported from supermemory/packages/lib/similarity.ts) --------


def cosine_similarity(vector_a: list[float], vector_b: list[float]) -> float:
    """Dot product of two vectors. For L2-normalised embeddings this is cosine."""
    if len(vector_a) != len(vector_b):
        return 0.0
    return sum(a * b for a, b in zip(vector_a, vector_b, strict=True))


def calculate_semantic_similarity(
    emb_a: list[float] | None,
    emb_b: list[float] | None,
    relevance_score: float | None = None,
) -> float:
    """Similarity in [0, 1]; 1 is most similar. Ported from similarity.ts.

    Uses cosine when both embeddings exist, else falls back to a stored relevance
    score (0-100 → 0-1), else 0.
    """
    if emb_a and emb_b and len(emb_a) > 0 and len(emb_b) > 0:
        similarity = cosine_similarity(emb_a, emb_b)
        return similarity if similarity >= 0 else 0.0
    if relevance_score is not None:
        return max(0.0, min(1.0, relevance_score / 100.0))
    return 0.0


def _embedding(value: str | None) -> list[float] | None:
    if not value:
        return None
    try:
        parsed = json.loads(value)
    except Exception:  # noqa: BLE001 — a corrupt embedding must not 500 a read
        return None
    return parsed if isinstance(parsed, list) else None


def _memory_relations(items: list[Knowledge]) -> dict[str, dict[str, str]]:
    """Return same-source and embedding-similarity heuristic links."""
    by_source: dict[str, list[Knowledge]] = {}
    for item in items:
        by_source.setdefault(item.source_id, []).append(item)

    embeddings = {item.id: _embedding(item.current_embedding) for item in items}
    relations: dict[str, dict[str, str]] = {item.id: {} for item in items}

    # Same-source facts remain siblings; this heuristic is not a typed relation.
    # Linking every sibling to every other made a note with 30 approved facts
    # draw 870 edges, which buried the few relations that carry meaning.
    for siblings in by_source.values():
        ordered = sorted(siblings, key=lambda row: (row.approved_at, row.id))
        for left, right in zip(ordered, ordered[1:], strict=False):
            relations[left.id][right.id] = "sibling"

    # Similarity is heuristic, pairwise and capped. Only when both embedded.
    embedded = [item for item in items if embeddings[item.id]]
    if 1 < len(embedded) <= MAX_NODES:
        for i, a in enumerate(embedded):
            for b in embedded[i + 1 :]:
                if a.embedding_model != b.embedding_model:
                    continue
                sim = calculate_semantic_similarity(embeddings[a.id], embeddings[b.id])
                if sim >= SIMILARITY_THRESHOLD:
                    relations[a.id][b.id] = "similar"
                    relations[b.id][a.id] = "similar"

    return relations


def build_graph(
    db: Session,
    scope: ReadScope,
    limit: int = MAX_NODES,
    include_superseded: bool = False,
) -> dict[str, Any]:
    """Sources + approved knowledge as ``documents`` and their ``edges``.

    Read-only and scope-narrowed exactly like every other read. Returns the
    memory-graph shape: ``documents: GraphApiDocument[]`` and
    ``edges: GraphApiEdge[]``.
    """
    sources = {s.id: s for s in db.scalars(scope.apply(select(Source), Source)).all()}
    query = select(Knowledge)
    if include_superseded:
        query = query.where(Knowledge.status.in_(("canonical", "superseded")))
    else:
        query = query.where(Knowledge.status == "canonical", Knowledge.valid_to.is_(None))
    knowledge = list(db.scalars(scope.apply(query, Knowledge)).all())[:limit]

    heuristic_relations = _memory_relations(knowledge)
    known_ids = {item.id for item in knowledge}
    stored_edges = (
        list(
            db.scalars(
                select(KnowledgeEdge).where(
                    KnowledgeEdge.from_knowledge_id.in_(known_ids),
                    KnowledgeEdge.to_knowledge_id.in_(known_ids),
                )
            )
        )
        if known_ids
        else []
    )
    stored_edges.sort(key=lambda edge: (edge.created_at, edge.id))
    stored_by_directed_pair = {}
    stored_pairs: set[tuple[str, str]] = set()
    stored_relation_keys: set[tuple[str, str, str]] = set()
    for edge in stored_edges:
        directed_pair = (edge.from_knowledge_id, edge.to_knowledge_id)
        stored_by_directed_pair[directed_pair] = edge
        stored_pairs.add(tuple(sorted(directed_pair)))
        stored_relation_keys.add((*directed_pair, edge.relation))

    fallback_updates = {
        (item.superseded_by, item.id) for item in knowledge if item.superseded_by in known_ids
    }
    typed_pairs = stored_pairs | {tuple(sorted(pair)) for pair in fallback_updates}
    relations = {
        item.id: {
            target: relation
            for target, relation in heuristic_relations[item.id].items()
            if tuple(sorted((item.id, target))) not in typed_pairs
        }
        for item in knowledge
    }
    for from_id, to_id in fallback_updates:
        if (from_id, to_id) not in stored_by_directed_pair:
            relations[from_id][to_id] = "updates"
    for (from_id, to_id), edge in stored_by_directed_pair.items():
        relations[from_id][to_id] = edge.relation

    by_source: dict[str, list[Knowledge]] = {}
    for item in knowledge:
        by_source.setdefault(item.source_id, []).append(item)

    documents: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []
    for source_id, memories in by_source.items():
        source = sources.get(source_id)
        if source is None:
            continue
        graph_memories = []
        for item in memories:
            expired = is_expired(item)
            graph_memories.append(
                {
                    "id": item.id,
                    "memory": item.statement,
                    "content": item.rationale,
                    "isStatic": False,
                    "spaceId": item.workspace_id,
                    "isLatest": item.superseded_by is None,
                    "isForgotten": item.status == "superseded" or expired,
                    "forgetAfter": _iso(item.expires_at) if item.expires_at else None,
                    "forgetReason": (
                        f"Superseded by {item.superseded_by}"
                        if item.superseded_by
                        else "Expired"
                        if expired
                        else None
                    ),
                    "version": item.version,
                    "parentMemoryId": None,
                    "rootMemoryId": item.id,
                    "createdAt": _iso(item.approved_at),
                    "updatedAt": _iso(item.approved_at),
                    "validFrom": _iso(item.valid_from),
                    "validTo": _iso(item.valid_to),
                    "supersededBy": item.superseded_by,
                    "isInferred": item.inferred,
                    "memoryRelations": relations.get(item.id, {}),
                }
            )
            # document→memory edge (their computeEdges step 1)
            edges.append({"source": source.id, "target": item.id, "edgeType": "document"})
        documents.append(
            {
                "id": source.id,
                "title": source.title,
                "summary": (source.content or "")[:240],
                "documentType": source.kind,
                "createdAt": _iso(source.created_at),
                "updatedAt": _iso(source.created_at),
                "memories": graph_memories,
            }
        )

    # Stored relations and the supersession fallback are emitted before
    # heuristics, which cannot replace a typed relation for the same pair.
    for edge in stored_edges:
        edges.append(
            {
                "source": edge.from_knowledge_id,
                "target": edge.to_knowledge_id,
                "edgeType": edge.relation,
                "edgeId": edge.id,
                "createdAt": _iso(edge.created_at),
            }
        )
    for from_id, to_id in sorted(fallback_updates):
        if (from_id, to_id, "updates") not in stored_relation_keys:
            edges.append({"source": from_id, "target": to_id, "edgeType": "updates"})

    seen_pairs = set(typed_pairs)
    for item in knowledge:
        for target, relation in heuristic_relations.get(item.id, {}).items():
            pair = tuple(sorted((item.id, target)))
            if target not in known_ids or pair in seen_pairs:
                continue
            seen_pairs.add(pair)
            edges.append({"source": item.id, "target": target, "edgeType": relation})

    # entity→memory edges. Only entities visible to the caller are listed.
    entities: dict[str, dict[str, Any]] = {}
    for knowledge_id, linked in entities_for_items(db, scope, list(known_ids)).items():
        for entity in linked:
            node = entities.setdefault(
                entity.id,
                {"id": entity.id, "name": entity.name, "kind": entity.kind, "memoryCount": 0},
            )
            node["memoryCount"] += 1
            edges.append({"source": entity.id, "target": knowledge_id, "edgeType": "mentions"})

    return {"documents": documents, "edges": edges, "entities": list(entities.values())}


def _iso(value) -> str:
    return value.isoformat() if value is not None else ""
