"""Tests for hybrid query retrieval and score fusion (Task 6.3).

Covers ``app.services.retrieval``: the pure-Python fusion layer (:func:`fuse`)
and the :func:`retrieve` entry point driven through a fake
:class:`HybridSearchRepository` and a fake embedding provider.

Requirements under test:
- Kebutuhan 5.7 — combined score is a weighted sum of the dense and sparse arms;
  retrieval returns at most ``k`` (50) candidates ordered by combined score
  descending.
- Kebutuhan 5.8 — when fewer than ``k`` chunks match, all matching chunks are
  returned, still ordered by combined score descending.

Also verifies that a chunk matched by both arms is fused into a single candidate
(no duplicate) carrying both raw scores.

Environment note
----------------
These tests do not use PostgreSQL. The pgvector / ``ts_rank`` arms are abstracted
behind a fake :class:`HybridSearchRepository`, so the fusion / ranking / top-k
logic runs entirely offline.
"""

from __future__ import annotations

import uuid

from hypothesis import given, settings
from hypothesis import strategies as st

from app.models.enums import IndexSourceType
from app.services.retrieval import (
    DEFAULT_DENSE_WEIGHT,
    DEFAULT_K,
    ArmHit,
    Candidate,
    HybridSearchRepository,
    fuse,
    retrieve,
)

# ---------------------------------------------------------------------------
# Helpers / test doubles
# ---------------------------------------------------------------------------


def _hit(score: float, *, pasal: str = "Pasal 1", ayat: str | None = None,
         chunk_id: uuid.UUID | None = None) -> ArmHit:
    """Build an :class:`ArmHit` with a stable chunk id and source reference."""
    return ArmHit(
        chunk_id=chunk_id or uuid.uuid4(),
        source_type=IndexSourceType.REGULATION_DOCUMENT,
        source_id=uuid.uuid4(),
        pasal=pasal,
        ayat=ayat,
        text=f"{pasal} {ayat or ''} score={score}",
        score=score,
    )


class FakeHybridSearchRepository:
    """In-memory :class:`HybridSearchRepository` returning controlled arm hits.

    Records the ``limit`` each arm was asked for so tests can assert the per-arm
    fan-out. Returns the preconfigured hits truncated to ``limit`` (mirroring a
    real arm's ``LIMIT``).
    """

    def __init__(self, dense: list[ArmHit], sparse: list[ArmHit]) -> None:
        self._dense = dense
        self._sparse = sparse
        self.dense_limit: int | None = None
        self.sparse_limit: int | None = None

    def dense_search(self, embedding: list[float], limit: int) -> list[ArmHit]:
        self.dense_limit = limit
        return self._dense[:limit]

    def sparse_search(self, query: str, limit: int) -> list[ArmHit]:
        self.sparse_limit = limit
        return self._sparse[:limit]


class FakeEmbeddingProvider:
    """Trivial deterministic provider; retrieval only needs a query vector."""

    def __init__(self, dim: int = 4) -> None:
        self._dim = dim

    @property
    def dim(self) -> int:
        return self._dim

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [[float(len(t) % 5)] * self._dim for t in texts]


# ---------------------------------------------------------------------------
# fuse() — combined score is a weighted sum (Kebutuhan 5.7)
# ---------------------------------------------------------------------------


def test_combined_score_is_weighted_sum_of_normalised_arms() -> None:
    # Two dense-only chunks with raw scores 0.2 and 0.8 → min-max norm 0.0 / 1.0.
    # Two sparse-only chunks with raw scores 10 and 30 → min-max norm 0.0 / 1.0.
    d_lo = _hit(0.2)
    d_hi = _hit(0.8)
    s_lo = _hit(10.0)
    s_hi = _hit(30.0)

    alpha = 0.5
    result = fuse([d_lo, d_hi], [s_lo, s_hi], k=50, dense_weight=alpha)

    by_id = {c.chunk_id: c for c in result}
    # dense_hi: dense_norm=1.0, sparse absent=0.0 → 0.5*1 + 0.5*0 = 0.5
    assert by_id[d_hi.chunk_id].combined_score == 0.5
    # dense_lo: dense_norm=0.0 → combined 0.0
    assert by_id[d_lo.chunk_id].combined_score == 0.0
    # sparse_hi: sparse_norm=1.0 → 0.5
    assert by_id[s_hi.chunk_id].combined_score == 0.5
    # sparse_lo: 0.0
    assert by_id[s_lo.chunk_id].combined_score == 0.0

    # Raw per-arm scores are preserved; unmatched arm is 0.0.
    assert by_id[d_hi.chunk_id].dense_score == 0.8
    assert by_id[d_hi.chunk_id].sparse_score == 0.0
    assert by_id[s_hi.chunk_id].sparse_score == 30.0
    assert by_id[s_hi.chunk_id].dense_score == 0.0


def test_dense_weight_shifts_combined_score() -> None:
    d_hi = _hit(0.9)
    d_lo = _hit(0.1)
    s_hi = _hit(5.0)
    s_lo = _hit(1.0)

    # alpha=1.0 → combined == dense_norm only.
    dense_only = fuse([d_lo, d_hi], [s_lo, s_hi], dense_weight=1.0)
    by_id = {c.chunk_id: c for c in dense_only}
    assert by_id[d_hi.chunk_id].combined_score == 1.0
    assert by_id[s_hi.chunk_id].combined_score == 0.0  # not in dense arm

    # alpha=0.0 → combined == sparse_norm only.
    sparse_only = fuse([d_lo, d_hi], [s_lo, s_hi], dense_weight=0.0)
    by_id = {c.chunk_id: c for c in sparse_only}
    assert by_id[s_hi.chunk_id].combined_score == 1.0
    assert by_id[d_hi.chunk_id].combined_score == 0.0


# ---------------------------------------------------------------------------
# fuse() — chunk in both arms is merged, not duplicated
# ---------------------------------------------------------------------------


def test_chunk_in_both_arms_is_merged_without_duplicate() -> None:
    shared = uuid.uuid4()
    dense = [_hit(0.9, chunk_id=shared, pasal="Pasal 7"), _hit(0.1)]
    sparse = [_hit(12.0, chunk_id=shared, pasal="Pasal 7"), _hit(3.0)]

    result = fuse(dense, sparse, dense_weight=0.5)

    # The shared chunk appears exactly once.
    appearances = [c for c in result if c.chunk_id == shared]
    assert len(appearances) == 1
    merged = appearances[0]
    # It carries both raw scores (not zero on either arm).
    assert merged.dense_score == 0.9
    assert merged.sparse_score == 12.0
    # Both its arms normalise to the max (1.0) → combined 1.0 with alpha 0.5.
    assert merged.combined_score == 1.0

    # Total distinct candidates = 3 (shared + 1 dense-only + 1 sparse-only).
    assert len({c.chunk_id for c in result}) == 3
    assert len(result) == 3


# ---------------------------------------------------------------------------
# fuse() — ordering is descending and truncated to k (Kebutuhan 5.7, 5.8)
# ---------------------------------------------------------------------------


def test_results_ordered_by_combined_score_descending() -> None:
    dense = [_hit(float(i) / 100.0) for i in range(10)]
    result = fuse(dense, [], dense_weight=1.0)
    scores = [c.combined_score for c in result]
    assert scores == sorted(scores, reverse=True)


def test_truncated_to_k_when_more_than_k_match() -> None:
    # 60 dense-only chunks, k=50 → exactly 50 returned, top by score.
    dense = [_hit(float(i)) for i in range(60)]
    result = fuse(dense, [], k=50, dense_weight=1.0)
    assert len(result) == 50
    # The 50 highest raw scores (50..59 plus 10..49) i.e. scores >= 10 survive;
    # more simply: the minimum surviving combined score is not below any dropped.
    surviving_raw = sorted((c.dense_score for c in result), reverse=True)
    assert surviving_raw == [float(i) for i in range(59, 9, -1)]


def test_returns_all_when_fewer_than_k_match() -> None:
    dense = [_hit(float(i)) for i in range(5)]
    sparse = [_hit(float(i)) for i in range(3)]
    result = fuse(dense, sparse, k=50, dense_weight=0.5)
    # 8 distinct chunks, all returned, descending order.
    assert len(result) == 8
    scores = [c.combined_score for c in result]
    assert scores == sorted(scores, reverse=True)


def test_empty_arms_yield_no_candidates() -> None:
    assert fuse([], [], k=50) == []


# ---------------------------------------------------------------------------
# retrieve() — end-to-end through fake repository + provider
# ---------------------------------------------------------------------------


def test_retrieve_defaults_and_fuses_through_repository() -> None:
    shared = uuid.uuid4()
    dense = [_hit(0.9, chunk_id=shared), _hit(0.2)]
    sparse = [_hit(8.0, chunk_id=shared), _hit(1.0)]
    repo = FakeHybridSearchRepository(dense, sparse)

    result = retrieve(
        "klausul kerahasiaan",
        repository=repo,
        embedding_provider=FakeEmbeddingProvider(),
    )

    assert all(isinstance(c, Candidate) for c in result)
    # Each arm was asked for the default k.
    assert repo.dense_limit == DEFAULT_K
    assert repo.sparse_limit == DEFAULT_K
    # Shared chunk merged → 3 distinct candidates, descending order.
    assert len({c.chunk_id for c in result}) == 3
    scores = [c.combined_score for c in result]
    assert scores == sorted(scores, reverse=True)


def test_retrieve_honours_k_and_passes_it_to_arms() -> None:
    dense = [_hit(float(i)) for i in range(30)]
    repo = FakeHybridSearchRepository(dense, [])
    result = retrieve(
        "query",
        k=10,
        repository=repo,
        embedding_provider=FakeEmbeddingProvider(),
    )
    assert repo.dense_limit == 10
    assert repo.sparse_limit == 10
    assert len(result) == 10


def test_retrieve_k_zero_returns_empty_without_querying() -> None:
    repo = FakeHybridSearchRepository([_hit(1.0)], [_hit(1.0)])
    result = retrieve(
        "query",
        k=0,
        repository=repo,
        embedding_provider=FakeEmbeddingProvider(),
    )
    assert result == []
    # Short-circuited before touching the arms.
    assert repo.dense_limit is None
    assert repo.sparse_limit is None


def test_retrieve_requires_repository_or_session() -> None:
    import pytest

    with pytest.raises(ValueError, match="repository or a session"):
        retrieve("query", embedding_provider=FakeEmbeddingProvider())


# ---------------------------------------------------------------------------
# Property-based sanity (light): fusion invariants hold over random arms.
# This is a lightweight supporting test; the numbered Property 10 PBT is the
# optional Task 6.4.
# ---------------------------------------------------------------------------


_score_strategy = st.floats(
    min_value=-1.0, max_value=1000.0, allow_nan=False, allow_infinity=False
)


@settings(max_examples=100)
@given(
    dense_scores=st.lists(_score_strategy, max_size=40),
    sparse_scores=st.lists(_score_strategy, max_size=40),
    k=st.integers(min_value=0, max_value=50),
    alpha=st.floats(min_value=0.0, max_value=1.0, allow_nan=False),
)
def test_fuse_invariants_hold_over_random_arms(
    dense_scores: list[float],
    sparse_scores: list[float],
    k: int,
    alpha: float,
) -> None:
    dense = [_hit(s) for s in dense_scores]
    sparse = [_hit(s) for s in sparse_scores]
    distinct = len({h.chunk_id for h in dense} | {h.chunk_id for h in sparse})

    result = fuse(dense, sparse, k=k, dense_weight=alpha)

    # Bounded by k (Kebutuhan 5.7) and by the number of distinct chunks.
    assert len(result) <= k
    assert len(result) <= distinct
    # When fewer than k distinct chunks exist, all are returned (Kebutuhan 5.8).
    if distinct <= k:
        assert len(result) == distinct
    # No duplicate chunk_id in the output.
    assert len({c.chunk_id for c in result}) == len(result)
    # Ordered by combined score descending (Kebutuhan 5.7).
    scores = [c.combined_score for c in result]
    assert scores == sorted(scores, reverse=True)
    # Combined score stays within the convex bound of normalised arms [0, 1].
    for c in result:
        assert 0.0 <= c.combined_score <= 1.0 + 1e-9


def test_default_dense_weight_is_even_blend() -> None:
    assert DEFAULT_DENSE_WEIGHT == 0.5
    assert DEFAULT_K == 50
    # HybridSearchRepository protocol is runtime-usable as a type.
    assert HybridSearchRepository is not None
