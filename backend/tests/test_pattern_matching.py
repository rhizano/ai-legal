"""Tests for Approved_Document pattern matching & Precedent association (Task 9.3).

Covers ``app.services.pattern_matching`` — the two pure helpers the
Analysis_Engine (Task 15.2) will call per Clause:

- :func:`match_approved_pattern` → :class:`ApprovedPatternMatch`
- :func:`find_precedents` → :class:`PrecedentAssociation`

Requirements under test (Task 9.3 → Kebutuhan 4.5–4.9, 7.4, 7.5)
----------------------------------------------------------------
- **4.5 / 4.6** — a Clause matching an approved pattern is tagged "konsisten
  dengan dokumen final sebelumnya" and carries the matched Approved_Document
  reference.
- **4.6 / 4.8** — matching returns *only* supporting information: it takes no
  Risk_Classification and returns none, so a match cannot change risk or review
  priority (enforced structurally, asserted here via the result's shape).
- **4.7** — an Approved_Document is a *supporting reference*, a type distinct
  from a Citation; matching never yields a Citation.
- **4.9** — no relevant pattern → ``matched=False`` with no error.
- **7.4** — relevant Precedents come back as traceable references (Judul + id).
- **7.5** — no relevant Precedent → empty + explicit "tidak ditemukan preseden
  terkait" signal, never fabricated.

Environment note
----------------
These tests need no live PostgreSQL and no network. The Hybrid_Search_Index
queries are hidden behind injectable searcher seams; fakes return controlled,
relevance-ordered hits so the full contract runs offline.
"""

from __future__ import annotations

import uuid

import pytest

from app.models.citation import Citation
from app.models.enums import IndexSourceType
from app.services.pattern_matching import (
    APPROVED_PATTERN_MATCH_NOTE,
    APPROVED_PATTERN_NO_MATCH_NOTE,
    NO_PRECEDENT_FOUND_NOTE,
    ApprovedPatternMatch,
    PrecedentAssociation,
    find_precedents,
    match_approved_pattern,
)
from app.services.precedent import PrecedentHit
from app.services.retrieval import Candidate

# ---------------------------------------------------------------------------
# Test doubles
# ---------------------------------------------------------------------------


def _candidate(
    *,
    source_id: uuid.UUID | None = None,
    combined_score: float,
    source_type: IndexSourceType = IndexSourceType.APPROVED_DOCUMENT,
    pasal: str = "1",
) -> Candidate:
    """Build a retrieval Candidate with the fields pattern matching reads."""
    return Candidate(
        chunk_id=uuid.uuid4(),
        source_type=source_type,
        source_id=source_id or uuid.uuid4(),
        pasal=pasal,
        ayat=None,
        text="pattern text",
        dense_score=combined_score,
        sparse_score=combined_score,
        combined_score=combined_score,
    )


class _FakeApprovedSearcher:
    """Returns a controlled, relevance-ordered list of Candidates; records calls."""

    def __init__(self, candidates: list[Candidate]) -> None:
        self._candidates = candidates
        self.calls: list[dict] = []

    def search(self, query: str, k: int) -> list[Candidate]:
        self.calls.append({"query": query, "k": k})
        return list(self._candidates[:k])


class _FakePrecedentSearcher:
    """Returns a controlled, ordered list of PrecedentHit; records calls."""

    def __init__(self, hits: list[PrecedentHit]) -> None:
        self._hits = hits
        self.calls: list[dict] = []

    def search(self, query: str, k: int) -> list[PrecedentHit]:
        self.calls.append({"query": query, "k": k})
        return list(self._hits[:k])


# ===========================================================================
# match_approved_pattern — match case (Kebutuhan 4.5, 4.6)
# ===========================================================================


def test_match_above_threshold_tags_consistent_with_reference():
    """A match → matched=True, the right Approved_Document id, and the exact note."""
    doc_id = uuid.uuid4()
    searcher = _FakeApprovedSearcher(
        [_candidate(source_id=doc_id, combined_score=0.9)]
    )

    result = match_approved_pattern(
        "Klausa kerahasiaan standar", searcher=searcher, threshold=0.5
    )

    assert result.matched is True
    assert result.approved_document_id == doc_id
    assert result.note == APPROVED_PATTERN_MATCH_NOTE
    assert result.note == "konsisten dengan dokumen final sebelumnya"
    assert result.relevance_score == pytest.approx(0.9)


def test_match_picks_best_ranked_approved_document():
    """When several patterns exceed the threshold, the best-ranked one wins."""
    best_id = uuid.uuid4()
    searcher = _FakeApprovedSearcher(
        [
            _candidate(source_id=best_id, combined_score=0.95),
            _candidate(source_id=uuid.uuid4(), combined_score=0.7),
        ]
    )

    result = match_approved_pattern("klausa", searcher=searcher, threshold=0.5)

    assert result.matched is True
    assert result.approved_document_id == best_id
    assert result.relevance_score == pytest.approx(0.95)


# ===========================================================================
# match_approved_pattern — invariants (Kebutuhan 4.6, 4.7, 4.8)
# ===========================================================================


def test_match_does_not_accept_or_return_risk_or_priority():
    """Structurally, matching can't change risk/priority (Kebutuhan 4.6, 4.8).

    The function is pure supporting info: it takes no Risk_Classification
    parameter and its result carries no risk/priority field. We assert the
    result's attributes are exactly the supporting-reference set, so there is no
    channel through which a match could alter risk or review priority.
    """
    import inspect

    sig = inspect.signature(match_approved_pattern)
    param_names = set(sig.parameters)
    # No risk/priority inputs exist to be mutated.
    assert not {"risk", "risk_classification", "priority"} & param_names

    result = match_approved_pattern(
        "klausa",
        searcher=_FakeApprovedSearcher([_candidate(combined_score=0.8)]),
    )
    # The result exposes only supporting-reference data — no risk/priority.
    import dataclasses

    fields = {f.name for f in dataclasses.fields(result)}
    assert fields == {
        "matched",
        "note",
        "approved_document_id",
        "relevance_score",
    }
    assert not any("risk" in f or "priority" in f for f in fields)


def test_approved_pattern_match_is_not_a_citation_type():
    """The result is a supporting reference, a distinct type from Citation (4.7)."""
    result = match_approved_pattern(
        "klausa",
        searcher=_FakeApprovedSearcher([_candidate(combined_score=0.8)]),
    )
    # A supporting reference, never a Citation.
    assert isinstance(result, ApprovedPatternMatch)
    assert not isinstance(result, Citation)
    assert type(result) is not Citation


# ===========================================================================
# match_approved_pattern — no-match case (Kebutuhan 4.9)
# ===========================================================================


def test_no_candidates_returns_no_match_without_error():
    """No Approved_Document candidates → matched=False, no error (Kebutuhan 4.9)."""
    searcher = _FakeApprovedSearcher([])

    result = match_approved_pattern("klausa", searcher=searcher)

    assert result.matched is False
    assert result.approved_document_id is None
    assert result.relevance_score == 0.0
    assert result.note == APPROVED_PATTERN_NO_MATCH_NOTE


def test_candidates_below_threshold_do_not_match():
    """A relevant-but-weak candidate below the threshold is not a match (4.9)."""
    searcher = _FakeApprovedSearcher([_candidate(combined_score=0.3)])

    result = match_approved_pattern("klausa", searcher=searcher, threshold=0.5)

    assert result.matched is False
    assert result.approved_document_id is None
    assert result.note == APPROVED_PATTERN_NO_MATCH_NOTE


def test_blank_clause_text_returns_no_match_without_searching():
    """Blank clause text → immediate no-match; the searcher is never queried."""
    searcher = _FakeApprovedSearcher([_candidate(combined_score=0.9)])

    result = match_approved_pattern("   ", searcher=searcher)

    assert result.matched is False
    assert searcher.calls == []


def test_match_rejects_out_of_range_threshold():
    """Threshold must be within the normalised [0, 1] combined-score range."""
    searcher = _FakeApprovedSearcher([])
    with pytest.raises(ValueError):
        match_approved_pattern("klausa", searcher=searcher, threshold=1.5)


# ===========================================================================
# find_precedents — found case (Kebutuhan 7.4)
# ===========================================================================


def test_find_precedents_returns_traceable_ordered_references():
    """Relevant Precedents come back as Judul + id, in relevance order (7.4)."""
    id_a, id_b = uuid.uuid4(), uuid.uuid4()
    searcher = _FakePrecedentSearcher(
        [
            PrecedentHit(precedent_id=id_a, judul="Prec A", relevance_score=0.9),
            PrecedentHit(precedent_id=id_b, judul="Prec B", relevance_score=0.4),
        ]
    )

    result = find_precedents("klausa sengketa", searcher=searcher)

    assert result.found is True
    assert result.note == ""
    assert [h.precedent_id for h in result.precedents] == [id_a, id_b]
    assert [h.judul for h in result.precedents] == ["Prec A", "Prec B"]
    # Convenience accessor for Finding.precedent_refs (Kebutuhan 7.4).
    assert result.precedent_ids == [id_a, id_b]
    # Each reference is traceable: carries a unique id and a Judul.
    for hit in result.precedents:
        assert isinstance(hit.precedent_id, uuid.UUID)
        assert hit.judul


def test_find_precedents_caps_at_fifty():
    """Precedent association never exceeds the ≤50 ceiling (mirrors Kebutuhan 7.2)."""
    many = [
        PrecedentHit(
            precedent_id=uuid.uuid4(),
            judul=f"Prec {i}",
            relevance_score=1.0 - i / 100.0,
        )
        for i in range(80)
    ]
    searcher = _FakePrecedentSearcher(many)

    result = find_precedents("klausa", searcher=searcher, k=1000)

    assert len(result.precedents) == 50
    assert searcher.calls[0]["k"] == 50


# ===========================================================================
# find_precedents — not-found case (Kebutuhan 7.5)
# ===========================================================================


def test_find_precedents_no_match_signals_not_found_without_fabrication():
    """No relevant Precedent → empty + explicit signal, nothing fabricated (7.5)."""
    searcher = _FakePrecedentSearcher([])

    result = find_precedents("tidak ada yang cocok", searcher=searcher)

    assert result.found is False
    assert result.precedents == []
    assert result.precedent_ids == []
    assert result.note == NO_PRECEDENT_FOUND_NOTE
    assert result.note == "tidak ditemukan preseden terkait"


def test_find_precedents_blank_clause_returns_not_found_without_searching():
    """Blank clause text → not-found; the searcher is never queried."""
    searcher = _FakePrecedentSearcher(
        [PrecedentHit(precedent_id=uuid.uuid4(), judul="X", relevance_score=1.0)]
    )

    result = find_precedents("", searcher=searcher)

    assert result.found is False
    assert result.note == NO_PRECEDENT_FOUND_NOTE
    assert searcher.calls == []


def test_find_precedents_rejects_negative_k():
    searcher = _FakePrecedentSearcher([])
    with pytest.raises(ValueError):
        find_precedents("klausa", searcher=searcher, k=-1)


# ===========================================================================
# Default dataclass shapes (documentation-as-tests)
# ===========================================================================


def test_default_results_are_safe_empties():
    """Default-constructed results represent 'no match / none found' cleanly."""
    assert ApprovedPatternMatch(matched=False, note="").approved_document_id is None
    empty = PrecedentAssociation()
    assert empty.found is False
    assert empty.precedents == []
    assert empty.precedent_ids == []
