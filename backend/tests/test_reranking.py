"""Tests for the Reranking_Engine cross-encoder reranking (Task 15.1).

Covers ``app.services.reranking``: the pure-Python reorder/truncate layer
(:func:`rerank`) driven through a controlled :class:`CrossEncoderProvider`, plus
the deterministic provider and the deployment-mode provider getter.

Requirement under test:
- Kebutuhan 12.2 — candidates retrieved from the Hybrid_Search_Index are
  reordered by the Reranking_Engine before evaluation: ``rerank(clause,
  candidates[]) -> rankedCandidates[]`` (design.md §7). Supports the retrieval
  recall ≥90% (retrieval + rerank) target of Kebutuhan 5.9.

Environment note
----------------
These tests do not use a live cross-encoder / network. The scoring step is
abstracted behind a fake / deterministic :class:`CrossEncoderProvider`, so the
pairing, ordering, and top-k logic runs entirely offline.
"""

from __future__ import annotations

import uuid

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from app.config import Settings
from app.models.enums import IndexSourceType
from app.services.reranking import (
    DEFAULT_TOP_K,
    CrossEncoderProvider,
    DeterministicCrossEncoderProvider,
    RankedCandidate,
    RerankingError,
    VertexAICrossEncoderProvider,
    get_cross_encoder_provider,
    rerank,
    rerank_candidates,
)
from app.services.retrieval import Candidate

# ---------------------------------------------------------------------------
# Helpers / test doubles
# ---------------------------------------------------------------------------


def _candidate(
    *,
    text: str,
    combined: float = 0.5,
    pasal: str = "Pasal 1",
    ayat: str | None = None,
    chunk_id: uuid.UUID | None = None,
) -> Candidate:
    """Build a retrieval :class:`Candidate` with a stable identity."""
    return Candidate(
        chunk_id=chunk_id or uuid.uuid4(),
        source_type=IndexSourceType.REGULATION_DOCUMENT,
        source_id=uuid.uuid4(),
        pasal=pasal,
        ayat=ayat,
        text=text,
        dense_score=0.0,
        sparse_score=0.0,
        combined_score=combined,
    )


class FakeClause:
    """Minimal stand-in exposing a ``text`` attribute like a Clause."""

    def __init__(self, text: str) -> None:
        self.text = text


class ScriptedCrossEncoder:
    """Cross-encoder returning preconfigured scores keyed by passage text.

    Records the query and passages it was called with so tests can assert the
    engine pairs the clause with every candidate's text exactly once.
    """

    def __init__(self, scores_by_text: dict[str, float]) -> None:
        self._scores = scores_by_text
        self.query: str | None = None
        self.passages: list[str] | None = None
        self.calls = 0

    def score_pairs(self, query: str, passages: list[str]) -> list[float]:
        self.calls += 1
        self.query = query
        self.passages = list(passages)
        return [self._scores[p] for p in passages]


class WrongLengthCrossEncoder:
    """Returns the wrong number of scores to exercise the mismatch guard."""

    def score_pairs(self, query: str, passages: list[str]) -> list[float]:
        return [0.5]  # always one, regardless of how many passages


# ---------------------------------------------------------------------------
# rerank() — reorders candidates by cross-encoder relevance (Kebutuhan 12.2)
# ---------------------------------------------------------------------------


def test_rerank_reorders_candidates_by_cross_encoder_score_descending() -> None:
    low = _candidate(text="least relevant", combined=0.9)
    mid = _candidate(text="somewhat relevant", combined=0.5)
    high = _candidate(text="most relevant", combined=0.1)
    # Retrieval order (by combined) would be low, mid, high; the cross-encoder
    # disagrees and should drive the final order high, mid, low.
    encoder = ScriptedCrossEncoder(
        {"least relevant": 0.1, "somewhat relevant": 0.5, "most relevant": 0.95}
    )

    result = rerank(FakeClause("confidentiality clause"), [low, mid, high], provider=encoder)

    assert [r.candidate.text for r in result] == [
        "most relevant",
        "somewhat relevant",
        "least relevant",
    ]
    assert [r.rerank_score for r in result] == [0.95, 0.5, 0.1]
    # Clause text was used as the query and every candidate paired exactly once.
    assert encoder.query == "confidentiality clause"
    assert set(encoder.passages or []) == {
        "least relevant",
        "somewhat relevant",
        "most relevant",
    }
    assert encoder.calls == 1


def test_rerank_preserves_original_candidate_unchanged() -> None:
    original = _candidate(text="clause body", combined=0.42, pasal="Pasal 9")
    encoder = ScriptedCrossEncoder({"clause body": 0.7})

    [ranked] = rerank("some clause", [original], provider=encoder)

    assert isinstance(ranked, RankedCandidate)
    assert ranked.candidate is original  # wrapped, not copied/mutated
    assert ranked.candidate.combined_score == 0.42
    assert ranked.candidate.pasal == "Pasal 9"
    assert ranked.rerank_score == 0.7


def test_rerank_accepts_plain_string_clause() -> None:
    c = _candidate(text="passage")
    encoder = ScriptedCrossEncoder({"passage": 0.3})
    result = rerank("raw clause text", [c], provider=encoder)
    assert encoder.query == "raw clause text"
    assert result[0].rerank_score == 0.3


def test_rerank_ties_broken_by_combined_score_then_identity() -> None:
    # Equal cross-encoder scores → fall back to retrieval combined_score desc.
    a = _candidate(text="a", combined=0.2, pasal="Pasal 2")
    b = _candidate(text="b", combined=0.8, pasal="Pasal 1")
    encoder = ScriptedCrossEncoder({"a": 0.5, "b": 0.5})

    result = rerank("clause", [a, b], provider=encoder)

    # b has the higher combined_score so it wins the tie.
    assert [r.candidate.text for r in result] == ["b", "a"]


def test_rerank_truncates_to_top_k() -> None:
    cands = [_candidate(text=f"c{i}") for i in range(10)]
    encoder = ScriptedCrossEncoder({f"c{i}": float(i) / 10.0 for i in range(10)})

    result = rerank("clause", cands, top_k=3, provider=encoder)

    assert len(result) == 3
    # The three highest-scoring passages c9, c8, c7 survive, in that order.
    assert [r.candidate.text for r in result] == ["c9", "c8", "c7"]


def test_rerank_keeps_all_when_top_k_exceeds_input() -> None:
    cands = [_candidate(text=f"c{i}") for i in range(4)]
    encoder = ScriptedCrossEncoder({f"c{i}": float(i) for i in range(4)})
    result = rerank("clause", cands, top_k=50, provider=encoder)
    assert len(result) == 4


def test_rerank_empty_candidates_returns_empty_without_scoring() -> None:
    encoder = ScriptedCrossEncoder({})
    assert rerank("clause", [], provider=encoder) == []
    assert encoder.calls == 0


def test_rerank_top_k_zero_returns_empty_without_scoring() -> None:
    encoder = ScriptedCrossEncoder({"x": 1.0})
    assert rerank("clause", [_candidate(text="x")], top_k=0, provider=encoder) == []
    assert encoder.calls == 0


def test_rerank_negative_top_k_raises() -> None:
    with pytest.raises(ValueError, match="top_k must be non-negative"):
        rerank("clause", [_candidate(text="x")], top_k=-1, provider=ScriptedCrossEncoder({}))


def test_rerank_rejects_clause_without_text() -> None:
    with pytest.raises(TypeError, match="text"):
        rerank(object(), [_candidate(text="x")], provider=ScriptedCrossEncoder({"x": 1.0}))


def test_rerank_raises_on_score_count_mismatch() -> None:
    cands = [_candidate(text="a"), _candidate(text="b")]
    with pytest.raises(RerankingError, match="1 scores for 2 candidates"):
        rerank("clause", cands, provider=WrongLengthCrossEncoder())


# ---------------------------------------------------------------------------
# rerank_candidates() — convenience wrapper returning bare Candidates
# ---------------------------------------------------------------------------


def test_rerank_candidates_returns_bare_candidates_in_order() -> None:
    low = _candidate(text="low")
    high = _candidate(text="high")
    encoder = ScriptedCrossEncoder({"low": 0.1, "high": 0.9})

    result = rerank_candidates("clause", [low, high], provider=encoder)

    assert all(isinstance(c, Candidate) for c in result)
    assert [c.text for c in result] == ["high", "low"]


# ---------------------------------------------------------------------------
# DeterministicCrossEncoderProvider — offline, reproducible
# ---------------------------------------------------------------------------


def test_deterministic_provider_is_reproducible_and_bounded() -> None:
    provider = DeterministicCrossEncoderProvider()
    first = provider.score_pairs("clause", ["a", "b", "c"])
    second = provider.score_pairs("clause", ["a", "b", "c"])
    assert first == second  # reproducible
    assert all(0.0 <= s <= 1.0 for s in first)  # bounded to [0, 1]
    assert len(first) == 3  # one score per passage


def test_deterministic_provider_rejects_empty_query() -> None:
    provider = DeterministicCrossEncoderProvider()
    with pytest.raises(RerankingError, match="empty query"):
        provider.score_pairs("   ", ["a"])


def test_rerank_with_deterministic_provider_is_stable_order() -> None:
    cands = [_candidate(text=f"passage {i}") for i in range(5)]
    provider = DeterministicCrossEncoderProvider()
    r1 = rerank("clause text", cands, provider=provider)
    r2 = rerank("clause text", cands, provider=provider)
    assert [r.candidate.chunk_id for r in r1] == [r.candidate.chunk_id for r in r2]
    scores = [r.rerank_score for r in r1]
    assert scores == sorted(scores, reverse=True)


# ---------------------------------------------------------------------------
# get_cross_encoder_provider() — deployment-mode selection
# ---------------------------------------------------------------------------


def test_provider_getter_selects_vertex() -> None:
    assert isinstance(get_cross_encoder_provider(Settings()), VertexAICrossEncoderProvider)


def test_network_provider_raises_until_wired() -> None:
    with pytest.raises(RerankingError):
        VertexAICrossEncoderProvider().score_pairs("clause", ["passage"])


def test_defaults_exposed() -> None:
    assert DEFAULT_TOP_K == 50
    assert CrossEncoderProvider is not None


# ---------------------------------------------------------------------------
# Property-based sanity (light): rerank invariants over random scores.
# ---------------------------------------------------------------------------


class _IndexedScorer:
    """Scores passages by a prebuilt list, aligned to input order."""

    def __init__(self, scores: list[float]) -> None:
        self._scores = scores

    def score_pairs(self, query: str, passages: list[str]) -> list[float]:
        # Passages are unique per-call (we build them that way), so map by order.
        return list(self._scores[: len(passages)])


@settings(max_examples=100)
@given(
    scores=st.lists(
        st.floats(min_value=-1000.0, max_value=1000.0, allow_nan=False, allow_infinity=False),
        min_size=0,
        max_size=50,
    ),
    top_k=st.integers(min_value=0, max_value=50),
)
def test_rerank_invariants_hold_over_random_scores(scores: list[float], top_k: int) -> None:
    cands = [_candidate(text=f"passage-{i}", chunk_id=uuid.uuid4()) for i in range(len(scores))]
    provider: CrossEncoderProvider = _IndexedScorer(scores)

    result = rerank("clause", cands, top_k=top_k, provider=provider)

    # Bounded by top_k and by the number of candidates.
    assert len(result) <= top_k
    assert len(result) <= len(cands)
    if len(cands) <= top_k:
        assert len(result) == len(cands)
    # No candidate appears twice.
    assert len({r.candidate.chunk_id for r in result}) == len(result)
    # Ordered by rerank score descending.
    out_scores = [r.rerank_score for r in result]
    assert out_scores == sorted(out_scores, reverse=True)
    # True top-k by score: the surviving scores are exactly the top-k slice of
    # all scores sorted descending (equal scores compare equal, so this holds
    # even with duplicate float values).
    expected_top = sorted((float(s) for s in scores), reverse=True)[: len(result)]
    assert out_scores == expected_top
