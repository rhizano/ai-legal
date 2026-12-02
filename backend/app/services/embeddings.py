"""Embedding provider abstraction for the Indexer (Task 6.2).

The Indexer needs to turn chunk text into a dense embedding vector before it can
write the chunk to the Hybrid_Search_Index (Kebutuhan 5.5). Which provider
produces those vectors depends on the deployment mode (design.md Tech Stack):

Embeddings always come from Vertex AI (``cloud_embedding_model``).

This module defines a small :class:`EmbeddingProvider` interface plus:

- :class:`VertexAIEmbeddingProvider` — on-cloud provider; delegates to the live
  :class:`app.services.vertex_connector.VertexAIClient` (ZDR-gated).
- :class:`DeterministicEmbeddingProvider` — a dependency-free, deterministic,
  hashing-based provider used by tests and offline runs. It never touches the
  network, always returns vectors of the configured dimension, and returns the
  *same* vector for the same input, so tests can assert on exact values.

Selection & override
---------------------
:func:`get_embedding_provider` returns the Vertex AI provider. It is the dependency getter the Indexer calls; tests (and
offline runs) override it by passing an explicit provider to the indexer, or by
monkeypatching this function, so **no real network call happens in tests**.

Failure contract
----------------
A provider raises :class:`EmbeddingError` (or any exception) when it cannot
produce an embedding for a given text. The Indexer catches per-chunk failures,
skips that chunk, and records the error (Kebutuhan 5.6); it does not abort the
whole document.
"""

from __future__ import annotations

import hashlib
import math
import struct
from typing import Protocol, runtime_checkable

from app.config import Settings, get_settings


class EmbeddingError(RuntimeError):
    """Raised when an embedding provider fails to embed a text."""


@runtime_checkable
class EmbeddingProvider(Protocol):
    """Produces dense embedding vectors for text.

    Implementations MUST return one vector per input text, in order, each of
    length :attr:`dim`. A provider raises (typically :class:`EmbeddingError`)
    when it cannot embed an input; callers decide how to handle the failure.
    """

    @property
    def dim(self) -> int:
        """The dimensionality of the vectors this provider returns."""
        ...

    def embed(self, texts: list[str]) -> list[list[float]]:
        """Return one ``dim``-length vector per input text, in input order."""
        ...


# ---------------------------------------------------------------------------
# Deterministic, offline provider (tests / no-network environments)
# ---------------------------------------------------------------------------


class DeterministicEmbeddingProvider:
    """A deterministic, hashing-based embedding provider.

    Produces a reproducible unit-norm vector of the configured dimension from
    the bytes of each input text, with **no** network access. The same text
    always maps to the same vector, so tests can assert exact equality, and
    distinct texts almost always map to distinct vectors.

    This is deliberately *not* a semantically meaningful embedding — it exists
    so the indexing pipeline (chunk → embed → write) can be exercised end to end
    offline and in tests without a live Vertex AI / Ollama endpoint.

    An empty input string raises :class:`EmbeddingError` so tests can drive the
    per-chunk failure path (Kebutuhan 5.6) deterministically.
    """

    def __init__(self, dim: int | None = None) -> None:
        self._dim = dim if dim is not None else get_settings().llm.embedding_dim
        if self._dim <= 0:
            raise ValueError("embedding dimension must be positive")

    @property
    def dim(self) -> int:
        return self._dim

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [self._embed_one(text) for text in texts]

    def _embed_one(self, text: str) -> list[float]:
        if not text or not text.strip():
            # An empty/whitespace-only chunk cannot be embedded; surface it as a
            # failure so the indexer exercises its skip-and-log path.
            raise EmbeddingError("cannot embed empty text")

        # Expand a SHA-256 digest into ``dim`` float components deterministically
        # by hashing (text || counter) until we have enough bytes.
        raw = bytearray()
        counter = 0
        needed = self._dim * 4  # 4 bytes per float32 component
        while len(raw) < needed:
            digest = hashlib.sha256(f"{text}\x00{counter}".encode()).digest()
            raw.extend(digest)
            counter += 1

        values = [
            struct.unpack_from(">I", raw, offset=i * 4)[0] / 0xFFFFFFFF
            for i in range(self._dim)
        ]
        # Center around zero so vectors are not all-positive, then L2-normalise.
        centered = [v - 0.5 for v in values]
        norm = math.sqrt(sum(c * c for c in centered))
        if norm == 0.0:
            # Degenerate (practically unreachable); return a valid unit vector.
            unit = [0.0] * self._dim
            unit[0] = 1.0
            return unit
        return [c / norm for c in centered]


# ---------------------------------------------------------------------------
# On-cloud / on-prem providers (network-backed; wired in a later task)
# ---------------------------------------------------------------------------


class VertexAIEmbeddingProvider:
    """On-cloud embedding provider backed by Vertex AI (Requirement 5.5).

    Delegates to :class:`app.services.vertex_connector.VertexAIClient`, which
    calls the ``cloud_embedding_model`` ``predict`` endpoint with
    ``outputDimensionality = embedding_dim``. Transmission is ZDR-gated inside
    the client (Kebutuhan 21).
    """

    def __init__(self, settings: Settings | None = None) -> None:
        self._settings = settings if settings is not None else get_settings()

    @property
    def dim(self) -> int:
        return self._settings.llm.embedding_dim

    def embed(self, texts: list[str]) -> list[list[float]]:
        # Imported lazily: vertex_connector imports EmbeddingError from here.
        from app.services.vertex_connector import VertexAIClient

        return VertexAIClient(self._settings).embed(texts)


def get_embedding_provider(settings: Settings | None = None) -> EmbeddingProvider:
    """Return the embedding provider (Vertex AI, the only embedding provider).

    Dependency getter used by the Indexer. Tests and offline runs pass an
    explicit provider to the indexer or monkeypatch this function, so a real
    network call never happens in tests.
    """
    settings = settings if settings is not None else get_settings()
    return VertexAIEmbeddingProvider(settings)
