"""Pluggable text embeddings for hybrid (vector + keyword) retrieval.

Two providers behind one interface:

- ``HashingEmbedder`` — a deterministic **local lexical** embedding (word +
  character-trigram feature hashing, signed, L2-normalised). Always available,
  zero cost, fully testable. It captures surface-form similarity (shared words,
  morphology, misspellings), **not** deep semantics. Used only in tests.
- ``OpenAICompatibleEmbedder`` — real neural embeddings via any OpenAI-compatible
  ``/v1/embeddings`` endpoint. Configure ``embedding_base_url`` (+ key + model)
  to get true semantic search (synonymy, paraphrase).

``get_embedder()`` returns the neural provider when configured and otherwise
disables vector retrieval. ``set_embedder`` lets tests inject a provider.
"""

from __future__ import annotations

import hashlib
import logging
import math
import re
from collections import OrderedDict
from threading import Lock
from typing import Protocol

import httpx

from .config import get_settings

log = logging.getLogger(__name__)

# Hashing embedder dimension. Neural providers use their own native dimension.
DIM = 384


class EmbeddingProvider(Protocol):
    model: str

    def embed(self, text: str) -> list[float] | None: ...


def _l2_normalize(vec: list[float]) -> list[float]:
    norm = math.sqrt(sum(x * x for x in vec))
    if norm == 0.0:
        return vec
    return [x / norm for x in vec]


class HashingEmbedder:
    """Deterministic lexical embedding via signed feature hashing.

    Word and character-trigram features hash into ``DIM`` buckets and are
    L2-normalised. Texts sharing words or morphology land close together, so the
    vector channel is robust to misspellings and partial overlap that exact-match
    keyword search misses. This is real (if shallow) similarity — deliberately
    NOT sold as neural semantics.
    """

    model = "hash-lexical-v1"

    def embed(self, text: str) -> list[float] | None:
        if not text or not text.strip():
            return None
        vec = [0.0] * DIM
        lowered = text.lower()
        for word in re.findall(r"[a-z0-9]+", lowered):
            self._add(vec, "w:" + word, 1.0)
            for i in range(len(word) - 2):
                self._add(vec, "t:" + word[i : i + 3], 0.5)
        return _l2_normalize(vec)

    @staticmethod
    def _add(vec: list[float], feature: str, weight: float) -> None:
        digest = hashlib.blake2b(feature.encode("utf-8"), digest_size=8).digest()
        h = int.from_bytes(digest, "big")
        sign = 1.0 if (h >> 63) == 0 else -1.0  # signed hashing cancels collisions
        vec[h % DIM] += sign * weight


class OpenAICompatibleEmbedder:
    """Neural embeddings via an OpenAI-compatible ``/v1/embeddings`` endpoint."""

    _cache_size = 256

    def __init__(self, base_url: str, api_key: str, model: str) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self._client = httpx.Client(headers=headers, timeout=15.0)
        self._cache: OrderedDict[tuple[str, str], tuple[float, ...]] = OrderedDict()
        self._lock = Lock()

    def embed(self, text: str) -> list[float] | None:
        if not text or not text.strip():
            return None
        key = (self.model, text)
        with self._lock:
            if (cached := self._cache.get(key)) is not None:
                self._cache.move_to_end(key)
                return list(cached)
        try:
            resp = self._client.post(
                f"{self.base_url}/v1/embeddings",
                json={"input": text, "model": key[0]},
            )
            resp.raise_for_status()
            vector = tuple(float(x) for x in resp.json()["data"][0]["embedding"])
        except Exception as exc:  # noqa: BLE001 — degrade to lexical, never fail a read
            log.warning(
                "neural embedding unavailable, skipping vector search: %s", type(exc).__name__
            )
            return None
        if not vector or not all(math.isfinite(x) for x in vector):
            return None
        with self._lock:
            self._cache[key] = vector
            self._cache.move_to_end(key)
            if len(self._cache) > self._cache_size:
                self._cache.popitem(last=False)
        return list(vector)


_UNSET = object()
_override: EmbeddingProvider | None | object = _UNSET
_cached: EmbeddingProvider | None = None
_provider_lock = Lock()


def set_embedder(provider: EmbeddingProvider | None) -> None:
    """Override the embedder (tests). ``None`` disables the vector channel."""
    global _override, _cached
    _override = provider
    _cached = provider


def reset_embedder() -> None:
    """Clear any override (tests) so the settings-based provider is rebuilt."""
    global _override, _cached
    _override = _UNSET
    _cached = None


def get_embedder() -> EmbeddingProvider | None:
    global _override, _cached
    if _override is not _UNSET:
        return _override  # type: ignore[return-value]
    if _cached is not None:
        return _cached
    with _provider_lock:
        settings = get_settings()
        if _cached is None and settings.embedding_base_url:
            _cached = OpenAICompatibleEmbedder(
                settings.embedding_base_url,
                settings.embedding_api_key,
                settings.embedding_model,
            )
    # No neural provider → return None so retrieval stays keyword-only. The
    # lexical HashingEmbedder is a TEST utility only: its hash collisions create
    # false matches between unrelated text, and a false match here would break
    # the abstention guarantee (a member could get a grounded answer to a
    # question whose only real evidence is private). Never the retrieval default.
    return _cached
