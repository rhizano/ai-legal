"""Reranking_Engine — cross-encoder reranking of retrieval candidates (Task 15.1).

This module implements the Reranking_Engine component (design.md §7). Given a
:class:`~app.models.clause.Clause` and the candidate chunks returned by the
Hybrid_Search_Index retrieval arm (:class:`app.services.retrieval.Candidate`),
it **re-orders** those candidates by a cross-encoder relevance score of the
*(clause, candidate)* pair, supporting the retrieval recall ≥90% target
(retrieval + rerank) from Kebutuhan 5.9.

Scope (Task 15.1 only)
----------------------
This module is responsible for **reranking only**. It does not retrieve
candidates (that is :func:`app.services.retrieval.retrieve`) and it does not
evaluate the clause or call the LLM (that is the Analysis_Engine, Task 15.2).
``rerank`` takes an already-retrieved candidate list and returns a new list of
the same candidates, re-ordered descending by cross-encoder relevance.

Requirements covered
--------------------
- **Kebutuhan 12.2** — the Analysis_Engine retrieves 1–50 candidate chunks from
  the Hybrid_Search_Index and reorders them using the Reranking_Engine before
  evaluation. This module provides that reorder step: ``rerank(clause,
  candidates[]) -> rankedCandidates[]`` (design.md §7 internal interface).
- Supports **Kebutuhan 5.9** — retrieval recall ≥90% is measured over retrieval
  *followed by* reranking; the reorder here is that second stage.

Why a cross-encoder
-------------------
Retrieval fuses two *bi-encoder/lexical* arms (dense pgvector + BM25) that score
the query and each chunk independently. A **cross-encoder** instead scores the
clause and a candidate *jointly* (the pair is encoded together), which is more
accurate at judging relevance but too expensive to run over the whole index — so
it is applied only to the small retrieved candidate set (≤50) to reorder it.

Provider abstraction & testability
-----------------------------------
A real cross-encoder is a network-backed cloud model (see design.md Tech
Stack). To keep the ordering/truncation logic unit-testable without a live model
or network, the scoring step is hidden behind the :class:`CrossEncoderProvider`
protocol (``score_pairs``). The production implementation
(:class:`VertexAICrossEncoderProvider`) is not wired yet; tests and offline runs use
:class:`DeterministicCrossEncoderProvider`, which never touches the network and
returns a reproducible score per pair. All of the pairing, scoring-call, stable
descending ordering, and top-k truncation happens in pure Python in
:func:`rerank`, so it runs offline.

This mirrors the embedding-provider pattern in
:mod:`app.services.embeddings` and the repository abstraction in
:mod:`app.services.retrieval`.

Environment note
----------------
The Vertex AI cross-encoder raises until wired; the analysis engine then falls
back to the hybrid-retrieval order. The ordering layer is validated via the
deterministic provider in tests.
"""

from __future__ import annotations

import hashlib
import struct
from dataclasses import dataclass, replace
from typing import Protocol, runtime_checkable

from app.config import Settings, get_settings
from app.services.retrieval import Candidate

#: Default maximum number of reranked candidates returned. A reranker is applied
#: to the retrieved set (≤50, Kebutuhan 5.7); by default it keeps all of them,
#: only reordered. Callers (the Analysis_Engine) may pass a smaller ``top_k`` to
#: narrow to the most relevant evidence before evaluation.
DEFAULT_TOP_K = 50


class RerankingError(RuntimeError):
    """Raised when a cross-encoder provider fails to score a pair."""


@dataclass(frozen=True, slots=True)
class RankedCandidate:
    """A retrieval :class:`~app.services.retrieval.Candidate` after reranking.

    Wraps the original candidate unchanged and adds the cross-encoder relevance
    score used to reorder it. The embedded ``candidate`` preserves the retrieval
    arm scores (``dense_score`` / ``sparse_score`` / ``combined_score``) so a
    downstream consumer can inspect both the retrieval and rerank signals, while
    ``rerank_score`` is the value that determined the new ordering.
    """

    candidate: Candidate
    rerank_score: float


@runtime_checkable
class CrossEncoderProvider(Protocol):
    """Scores the joint relevance of a query against candidate passages.

    A cross-encoder encodes the ``(query, passage)`` pair *together* and returns
    a single relevance score per passage — a larger score means more relevant.
    Implementations MUST return one score per candidate passage, in input order.
    A provider raises (typically :class:`RerankingError`) when it cannot score a
    pair; :func:`rerank` lets that surface to the caller.
    """

    def score_pairs(self, query: str, passages: list[str]) -> list[float]:
        """Return one relevance score per passage for ``query``, in input order."""
        ...


# ---------------------------------------------------------------------------
# Deterministic, offline provider (tests / no-network environments)
# ---------------------------------------------------------------------------


class DeterministicCrossEncoderProvider:
    """A deterministic, hashing-based cross-encoder provider.

    Produces a reproducible relevance score in ``[0, 1]`` for each
    ``(query, passage)`` pair from the bytes of the pair, with **no** network
    access. The same pair always maps to the same score, so tests can assert on
    exact ordering, and distinct pairs almost always map to distinct scores.

    This is deliberately *not* a semantically meaningful cross-encoder — it
    exists so the rerank pipeline (pair → score → reorder → top-k) can be
    exercised end to end offline and in tests without a live Vertex AI / Ollama
    endpoint. It mirrors :class:`app.services.embeddings.DeterministicEmbeddingProvider`.

    An empty query raises :class:`RerankingError` so callers that somehow pass an
    empty clause surface it rather than silently scoring against nothing.
    """

    def score_pairs(self, query: str, passages: list[str]) -> list[float]:
        if not query or not query.strip():
            raise RerankingError("cannot rerank against an empty query")
        return [self._score_one(query, passage) for passage in passages]

    @staticmethod
    def _score_one(query: str, passage: str) -> float:
        # Hash the pair (query || NUL || passage) and map the leading 8 bytes to
        # a float in [0, 1]. Deterministic and collision-resistant enough that
        # distinct pairs get distinct scores for test ordering.
        digest = hashlib.sha256(f"{query}\x00{passage}".encode()).digest()
        (value,) = struct.unpack_from(">Q", digest, 0)
        return value / 0xFFFFFFFFFFFFFFFF


# ---------------------------------------------------------------------------
# On-cloud / on-prem providers (network-backed; wired in a later task)
# ---------------------------------------------------------------------------


class VertexAICrossEncoderProvider:
    """On-cloud cross-encoder provider backed by Vertex AI.

    The concrete Vertex AI reranker call is out of scope for the offline-only
    environment of Task 15.1: constructing the provider is cheap, but
    :meth:`score_pairs` raises :class:`RerankingError` until the real client is
    wired, so it can never be used *accidentally* without network access. The
    Reranking_Engine selects this provider only in ``on_cloud`` mode. Mirrors
    :class:`app.services.embeddings.VertexAIEmbeddingProvider`.
    """

    def __init__(self, settings: Settings | None = None) -> None:
        self._settings = settings if settings is not None else get_settings()

    def score_pairs(self, query: str, passages: list[str]) -> list[float]:  # pragma: no cover
        raise RerankingError(
            "VertexAICrossEncoderProvider.score_pairs is not yet wired to a live "
            "Vertex AI reranker; provide an explicit provider (e.g. "
            "DeterministicCrossEncoderProvider) in environments without network "
            "access."
        )


def get_cross_encoder_provider(settings: Settings | None = None) -> CrossEncoderProvider:
    """Return the cloud cross-encoder provider.

    Dependency getter used by the Reranking_Engine. The Vertex AI reranker is
    not wired yet; the analysis engine catches :class:`RerankingError` and falls
    back to the hybrid-retrieval order. Tests and offline runs override the
    choice by passing an explicit provider to :func:`rerank` or by
    monkeypatching this function, so a real network call never happens in tests.
    """
    settings = settings if settings is not None else get_settings()
    return VertexAICrossEncoderProvider(settings)


def _clause_query(clause: object) -> str:
    """Build the cross-encoder query text for ``clause``.

    Accepts a :class:`~app.models.clause.Clause` (uses its ``text``) or a plain
    string, so the engine can be driven both from the ORM and from tests/offline
    callers without importing the model here. Any object exposing a ``text``
    attribute works (duck-typed), keeping this module decoupled from the ORM.
    """
    if isinstance(clause, str):
        return clause
    text = getattr(clause, "text", None)
    if isinstance(text, str):
        return text
    raise TypeError(
        "clause must be a str or expose a string 'text' attribute (e.g. a Clause)"
    )


def rerank(
    clause: object,
    candidates: list[Candidate],
    *,
    top_k: int = DEFAULT_TOP_K,
    provider: CrossEncoderProvider | None = None,
) -> list[RankedCandidate]:
    """Re-order retrieval ``candidates`` by cross-encoder relevance to ``clause``.

    Implements the Reranking_Engine interface ``rerank(clause, candidates[]) ->
    rankedCandidates[]`` (design.md §7; Kebutuhan 12.2). Pipeline:

    1. Build the clause query text (clause ``text`` or a raw string).
    2. Score each candidate's chunk ``text`` *jointly* with the clause via the
       :class:`CrossEncoderProvider` (one batched ``score_pairs`` call).
    3. Order candidates by ``rerank_score`` **descending**, breaking ties
       deterministically by the retrieval ``combined_score`` (descending) and
       then ``(pasal, ayat, chunk_id)`` so the ordering is stable and
       reproducible.
    4. Truncate to ``top_k`` (keep all when ``top_k`` is larger than the input).

    Each returned :class:`RankedCandidate` wraps the original
    :class:`~app.services.retrieval.Candidate` unchanged (retrieval arm scores
    preserved) plus its ``rerank_score``.

    ``provider`` defaults to the deployment-mode provider from
    :func:`get_cross_encoder_provider`; tests override it with the deterministic
    provider so no network/model is required. ``top_k`` must be non-negative; an
    empty candidate list returns an empty list without calling the provider.
    """
    if top_k < 0:
        raise ValueError("top_k must be non-negative")
    if not candidates:
        return []
    if top_k == 0:
        return []

    query = _clause_query(clause)
    encoder = provider if provider is not None else get_cross_encoder_provider()

    passages = [candidate.text for candidate in candidates]
    scores = encoder.score_pairs(query, passages)
    if len(scores) != len(candidates):
        raise RerankingError(
            "cross-encoder returned "
            f"{len(scores)} scores for {len(candidates)} candidates"
        )

    ranked = [
        RankedCandidate(candidate=candidate, rerank_score=float(score))
        for candidate, score in zip(candidates, scores, strict=True)
    ]

    # Descending by rerank score; stable, deterministic tie-breaks so equal
    # cross-encoder scores fall back to retrieval order then identity.
    ranked.sort(
        key=lambda r: (
            -r.rerank_score,
            -r.candidate.combined_score,
            r.candidate.pasal,
            r.candidate.ayat or "",
            str(r.candidate.chunk_id),
        )
    )
    return ranked[:top_k]


def rerank_candidates(
    clause: object,
    candidates: list[Candidate],
    *,
    top_k: int = DEFAULT_TOP_K,
    provider: CrossEncoderProvider | None = None,
) -> list[Candidate]:
    """Convenience wrapper returning bare :class:`Candidate` objects, reordered.

    Same reranking as :func:`rerank` but drops the :class:`RankedCandidate`
    wrapper, yielding the reordered retrieval candidates directly — handy for the
    Analysis_Engine when it only needs the ordered evidence and not the rerank
    scores. The returned candidates are the originals, unchanged.
    """
    return [
        replace(r.candidate)
        for r in rerank(clause, candidates, top_k=top_k, provider=provider)
    ]
