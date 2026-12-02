"""Hybrid query retrieval over the Hybrid_Search_Index (Task 6.3).

This module implements the *query* slice of the Indexer & Hybrid_Search_Index
component (design.md §4). Given a free-text query it returns at most ``k`` (50
by default) candidate chunks ordered by a **combined score** that fuses a dense
(semantic) arm with a sparse (BM25/``tsvector``) arm (Kebutuhan 5.7, 5.8).

Scope (Task 6.3 only)
---------------------
This module is responsible for **retrieval and score fusion only**. Cross-encoder
reranking of these candidates is a separate component (Reranking_Engine, Task
15.1) and is deliberately **not** done here — ``retrieve`` returns the fused,
truncated, descending-ordered candidate list that the Reranking_Engine will
later reorder.

Requirements covered
--------------------
- **Kebutuhan 5.7** — a retrieval query returns at most 50 candidate chunks
  ordered by combined score descending, where the combined score is a *weighted
  sum* of the dense-embedding similarity and the BM25 relevance.
- **Kebutuhan 5.8** — when fewer than ``k`` chunks match, all matching chunks are
  returned, still ordered by combined score descending.

Score fusion
------------
The two arms produce scores on different, incomparable scales (a pgvector cosine
*similarity* in ``[-1, 1]`` versus an unbounded ``ts_rank`` relevance). To make a
weighted sum meaningful we **min-max normalise each arm independently over the
candidate set returned for this query** before combining:

    normalised = (raw - min) / (max - min)          # per arm, per query

so every arm is mapped to ``[0, 1]`` (a tie — all equal, or a single candidate —
normalises to ``1.0``). A candidate missing from an arm contributes ``0.0`` for
that arm (it was not matched there). The combined score is then

    combined = alpha * dense_norm + (1 - alpha) * sparse_norm

with ``alpha`` the dense weight (default :data:`DEFAULT_DENSE_WEIGHT` = 0.5, an
even blend). This per-query min-max approach keeps the weighted sum meaningful
regardless of the arms' native scales and needs no global statistics.

The ``dense_score`` / ``sparse_score`` on each returned :class:`Candidate` are
the **raw** per-arm scores (useful for debugging and for the Reranking_Engine);
``combined_score`` is the fused value used for ordering.

Repository abstraction & testability
-------------------------------------
The pgvector cosine operator and ``ts_rank`` are PostgreSQL-specific and need a
live database. To keep the fusion/ranking/top-k logic unit-testable without
PostgreSQL, the two search arms are hidden behind the
:class:`HybridSearchRepository` protocol (``dense_search`` / ``sparse_search``).
The production implementation (:class:`SqlAlchemyHybridSearchRepository`) runs
the real queries; tests pass a fake repository returning controlled per-arm
scores. All of the fusion, de-duplication by ``chunk_id``, normalisation, top-k
truncation, and descending ordering happens in pure Python in :func:`fuse` /
:func:`retrieve`, so it runs offline.

Environment note
----------------
PostgreSQL is not available in this environment, so the SQLAlchemy repository is
written but not exercised against a live DB; all tests drive the pure-Python
fusion layer through a fake repository.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Protocol

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.chunk import Chunk
from app.models.enums import IndexSourceType
from app.services.embeddings import EmbeddingProvider, get_embedding_provider
from app.services.indexer import DEFAULT_TS_CONFIG

#: Default dense-arm weight (``alpha``) in the weighted sum. The sparse arm gets
#: ``1 - alpha``. 0.5 is an even blend of semantic and keyword relevance, a
#: reasonable default for mixed Indonesian legal text; callers may override it.
DEFAULT_DENSE_WEIGHT = 0.5

#: Default maximum number of candidates returned (Kebutuhan 5.7).
DEFAULT_K = 50


@dataclass(frozen=True, slots=True)
class ArmHit:
    """One raw per-arm search hit for a chunk, before fusion.

    Returned by a :class:`HybridSearchRepository` arm. ``score`` is the raw,
    un-normalised relevance from that arm (a cosine similarity for the dense arm,
    a ``ts_rank`` value for the sparse arm). The accompanying fields carry enough
    of the chunk to build a :class:`Candidate` without a second lookup.
    """

    chunk_id: uuid.UUID
    source_type: IndexSourceType
    source_id: uuid.UUID
    pasal: str
    ayat: str | None
    text: str
    score: float


@dataclass(frozen=True, slots=True)
class Candidate:
    """A fused retrieval candidate (design.md §4 — ``retrieve`` output).

    - ``dense_score`` / ``sparse_score`` — the **raw** per-arm scores (``0.0``
      when the candidate was not matched by that arm).
    - ``combined_score`` — the fused, normalised weighted sum used for ordering
      (Kebutuhan 5.7).
    """

    chunk_id: uuid.UUID
    source_type: IndexSourceType
    source_id: uuid.UUID
    pasal: str
    ayat: str | None
    text: str
    dense_score: float
    sparse_score: float
    combined_score: float


class HybridSearchRepository(Protocol):
    """Read path for the Hybrid_Search_Index, split into its two arms.

    Abstracts the PostgreSQL-specific pgvector / ``ts_rank`` queries so the
    fusion and ranking logic can be exercised without a live database. Each arm
    returns raw per-chunk scores; fusion, normalisation, de-duplication, and
    top-k truncation are done by :func:`fuse` in pure Python.
    """

    def dense_search(self, embedding: list[float], limit: int) -> list[ArmHit]:
        """Return up to ``limit`` chunks most similar to ``embedding`` (dense arm)."""
        ...

    def sparse_search(self, query: str, limit: int) -> list[ArmHit]:
        """Return up to ``limit`` chunks most relevant to ``query`` (BM25/sparse arm)."""
        ...


class SqlAlchemyHybridSearchRepository:
    """Production :class:`HybridSearchRepository` backed by a SQLAlchemy ``Session``.

    Runs the two search arms against the Hybrid_Search_Index:

    - **dense_search** orders chunks by pgvector cosine *distance* ascending
      (``embedding <=> :query``) and reports the cosine *similarity*
      (``1 - distance``) so a larger score means more similar.
    - **sparse_search** ranks chunks by ``ts_rank`` of the stored ``text_search``
      ``tsvector`` against ``plainto_tsquery(:config, :query)`` descending, and
      filters to rows that actually match the query (``@@``) so the sparse arm
      only contributes genuinely-matched chunks (Kebutuhan 5.8).

    These queries are written to be correct but are not executed in this
    environment (no live PostgreSQL); the fusion layer is validated via a fake
    repository in tests.
    """

    def __init__(self, session: Session, ts_config: str = DEFAULT_TS_CONFIG) -> None:
        self._session = session
        self._ts_config = ts_config

    def dense_search(self, embedding: list[float], limit: int) -> list[ArmHit]:
        distance = Chunk.embedding.cosine_distance(embedding)
        stmt = (
            select(
                Chunk.id,
                Chunk.source_type,
                Chunk.source_id,
                Chunk.pasal,
                Chunk.ayat,
                Chunk.text,
                distance.label("distance"),
            )
            .order_by(distance.asc())
            .limit(limit)
        )
        rows = self._session.execute(stmt).all()
        return [
            ArmHit(
                chunk_id=row.id,
                source_type=IndexSourceType(row.source_type),
                source_id=row.source_id,
                pasal=row.pasal,
                ayat=row.ayat,
                text=row.text,
                # Cosine similarity: 1 - distance, so larger = more similar.
                score=1.0 - float(row.distance),
            )
            for row in rows
        ]

    def sparse_search(self, query: str, limit: int) -> list[ArmHit]:
        tsquery = func.plainto_tsquery(self._ts_config, query)
        rank = func.ts_rank(Chunk.text_search, tsquery)
        stmt = (
            select(
                Chunk.id,
                Chunk.source_type,
                Chunk.source_id,
                Chunk.pasal,
                Chunk.ayat,
                Chunk.text,
                rank.label("rank"),
            )
            # Only rows that actually match the query contribute to the sparse arm.
            .where(Chunk.text_search.op("@@")(tsquery))
            .order_by(rank.desc())
            .limit(limit)
        )
        rows = self._session.execute(stmt).all()
        return [
            ArmHit(
                chunk_id=row.id,
                source_type=IndexSourceType(row.source_type),
                source_id=row.source_id,
                pasal=row.pasal,
                ayat=row.ayat,
                text=row.text,
                score=float(row.rank),
            )
            for row in rows
        ]


def _min_max_normalise(scores: dict[uuid.UUID, float]) -> dict[uuid.UUID, float]:
    """Min-max normalise a map of ``chunk_id -> raw score`` onto ``[0, 1]``.

    An empty map returns an empty map. When every score is equal (including a
    single entry), there is no spread to normalise, so each maps to ``1.0`` —
    treating the arm's matches as uniformly maximal rather than dividing by zero.
    """
    if not scores:
        return {}
    lo = min(scores.values())
    hi = max(scores.values())
    spread = hi - lo
    if spread <= 0.0:
        return {chunk_id: 1.0 for chunk_id in scores}
    return {chunk_id: (score - lo) / spread for chunk_id, score in scores.items()}


def fuse(
    dense_hits: list[ArmHit],
    sparse_hits: list[ArmHit],
    *,
    k: int = DEFAULT_K,
    dense_weight: float = DEFAULT_DENSE_WEIGHT,
) -> list[Candidate]:
    """Fuse the two arms' hits into ranked candidates (pure Python; Kebutuhan 5.7, 5.8).

    Steps:

    1. **De-duplicate by ``chunk_id``** — a chunk matched by both arms yields a
       single candidate carrying its dense *and* sparse raw scores (no
       duplicate). A chunk matched by only one arm gets ``0.0`` for the other.
    2. **Normalise each arm independently** over this query's hits (min-max →
       ``[0, 1]``) so the weighted sum is meaningful across the arms' different
       native scales.
    3. **Combine**: ``combined = dense_weight * dense_norm + (1 - dense_weight)
       * sparse_norm``.
    4. **Order by combined score descending** and **truncate to ``k``**. Ties are
       broken deterministically by ``(pasal, ayat, chunk_id)`` so ordering is
       stable. Fewer than ``k`` matches returns all of them (Kebutuhan 5.8).

    ``dense_weight`` must be in ``[0, 1]``; ``k`` must be non-negative.
    """
    if not 0.0 <= dense_weight <= 1.0:
        raise ValueError("dense_weight must be within [0, 1]")
    if k < 0:
        raise ValueError("k must be non-negative")

    # 1. Collect raw per-arm scores and chunk payloads, de-duplicated by id.
    dense_raw: dict[uuid.UUID, float] = {}
    sparse_raw: dict[uuid.UUID, float] = {}
    payloads: dict[uuid.UUID, ArmHit] = {}
    for hit in dense_hits:
        dense_raw[hit.chunk_id] = hit.score
        payloads.setdefault(hit.chunk_id, hit)
    for hit in sparse_hits:
        sparse_raw[hit.chunk_id] = hit.score
        payloads.setdefault(hit.chunk_id, hit)

    # 2. Normalise each arm independently over this query's candidate set.
    dense_norm = _min_max_normalise(dense_raw)
    sparse_norm = _min_max_normalise(sparse_raw)

    # 3. Combine into candidates (raw scores preserved; 0.0 where unmatched).
    sparse_weight = 1.0 - dense_weight
    candidates: list[Candidate] = []
    for chunk_id, payload in payloads.items():
        combined = (
            dense_weight * dense_norm.get(chunk_id, 0.0)
            + sparse_weight * sparse_norm.get(chunk_id, 0.0)
        )
        candidates.append(
            Candidate(
                chunk_id=chunk_id,
                source_type=payload.source_type,
                source_id=payload.source_id,
                pasal=payload.pasal,
                ayat=payload.ayat,
                text=payload.text,
                dense_score=dense_raw.get(chunk_id, 0.0),
                sparse_score=sparse_raw.get(chunk_id, 0.0),
                combined_score=combined,
            )
        )

    # 4. Order by combined score descending (stable tie-break) and truncate to k.
    candidates.sort(
        key=lambda c: (
            -c.combined_score,
            c.pasal,
            c.ayat or "",
            str(c.chunk_id),
        )
    )
    return candidates[:k]


def retrieve(
    query: str,
    k: int = DEFAULT_K,
    *,
    session: Session | None = None,
    repository: HybridSearchRepository | None = None,
    embedding_provider: EmbeddingProvider | None = None,
    dense_weight: float = DEFAULT_DENSE_WEIGHT,
) -> list[Candidate]:
    """Retrieve up to ``k`` hybrid candidates for ``query`` (Kebutuhan 5.7, 5.8).

    Pipeline:

    1. Build the query's **dense** embedding via the :class:`EmbeddingProvider`
       and prepare the raw text for the **sparse** (BM25/``tsvector``) arm.
    2. Ask the repository for each arm's top-``k`` hits (dense via pgvector
       cosine, sparse via ``ts_rank``).
    3. :func:`fuse` the two arms: de-duplicate by ``chunk_id``, normalise each
       arm, weighted-sum into a combined score, order descending, truncate to
       ``k``.

    Returns at most ``k`` candidates ordered by combined score descending; when
    fewer than ``k`` chunks match across both arms, all of them are returned,
    still ordered descending (Kebutuhan 5.8).

    ``repository`` / ``embedding_provider`` default to a
    :class:`SqlAlchemyHybridSearchRepository` over ``session`` and the configured
    provider; tests override both so no network/database is required. A
    :class:`SqlAlchemyHybridSearchRepository` default requires ``session``.

    Note: cross-encoder reranking of the result is the separate Reranking_Engine
    (Task 15.1) and is intentionally not performed here.
    """
    if k < 0:
        raise ValueError("k must be non-negative")

    provider = (
        embedding_provider
        if embedding_provider is not None
        else get_embedding_provider()
    )
    if repository is None:
        if session is None:
            raise ValueError(
                "retrieve requires either a repository or a session to build the "
                "default SqlAlchemyHybridSearchRepository"
            )
        repository = SqlAlchemyHybridSearchRepository(session)

    if k == 0:
        return []

    # 1. Dense query embedding + sparse query text.
    query_embedding = provider.embed([query])[0]

    # 2. Each arm returns up to k hits; fusion truncates the union back to k.
    dense_hits = repository.dense_search(query_embedding, k)
    sparse_hits = repository.sparse_search(query, k)

    # 3. Pure-Python fusion / ranking / top-k.
    return fuse(dense_hits, sparse_hits, k=k, dense_weight=dense_weight)
