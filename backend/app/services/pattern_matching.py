"""Approved_Document pattern matching & Precedent association (Task 9.3).

Implements the *matching / association* slice of the **Precedent &
Approved_Document Pattern Matching** component (design.md §11). It provides the
two pure helper functions the Analysis_Engine (Task 15.2) will call per Clause:

- :func:`match_approved_pattern` — does this Clause match an accepted pattern
  from a previously-finalised Approved_Document?
- :func:`find_precedents` — which stored Precedents are relevant to this Clause
  as traceable supporting references?

Both return **supporting-reference information only**. They are the data source
for ``Finding.approved_pattern_match`` (a boolean) and ``Finding.precedent_refs``
(a list of Precedent ids) respectively (design Data Models — Finding). Neither
touches Risk_Classification, review priority, or Citations — those invariants
are the whole point of Kebutuhan 4 and are enforced *structurally* here (see
below).

Scope (Task 9.3 only)
---------------------
This module is pure matching/association logic. It is deliberately **not** the
full analysis pipeline (retrieve → rerank → classify → guardrail), which is
Tasks 15–16. It exposes small, side-effect-light functions the Analysis_Engine
orchestration will call; it does not itself decide risk, write a Finding, or
build a Citation.

Requirements covered (Task 9.3)
-------------------------------
- **Kebutuhan 4.5** — the Analysis_Engine can retrieve relevant approved
  patterns from Approved_Document via the Hybrid_Search_Index as a supporting
  reference. :func:`match_approved_pattern` is that retrieval + match seam.
- **Kebutuhan 4.6** — when a Clause matches an approved pattern, the result is
  tagged *"konsisten dengan dokumen final sebelumnya"* and carries the matched
  Approved_Document reference — **without** changing the Risk_Classification
  derived from Regulation_Document. This function returns information only; it
  neither receives nor produces a Risk_Classification, so a match *cannot*
  change one.
- **Kebutuhan 4.7** — an Approved_Document is never a Citation. The result type
  (:class:`ApprovedPatternMatch`) is a *supporting reference* that is distinct
  from the Citation type (``app.models.citation.Citation``); this module never
  constructs a Citation.
- **Kebutuhan 4.8** — a match (or a non-match) never raises or lowers review
  priority. These functions return no priority signal at all, so priority is
  structurally untouchable from here.
- **Kebutuhan 4.9** — when no approved pattern is relevant, the result is simply
  ``matched=False`` with no error, so the caller continues the normal
  Regulation_Document-based evaluation.
- **Kebutuhan 7.4** — when relevant Precedents are found they are associated
  with the Clause's finding as *traceable* supporting references (Judul + unique
  id), via the reused :class:`~app.services.precedent.PrecedentHit`.
- **Kebutuhan 7.5** — when no relevant Precedent is found, an empty result is
  returned with an explicit "tidak ditemukan preseden terkait" signal; a
  Precedent is never fabricated.

Why these are pure functions (the invariants, structurally)
-----------------------------------------------------------
The Kebutuhan 4 invariants ("a match does not change Risk_Classification"
Kebutuhan 4.6/4.8; "an Approved_Document is never a Citation" Kebutuhan 4.7) are
enforced by *shape*, not by discipline:

- These functions do **not accept** a Risk_Classification argument and do
  **not return** one, so there is no channel through which a match could alter
  risk or priority. The Analysis_Engine derives risk from Regulation_Document
  evidence entirely separately (Task 16.1) and merely records
  ``approved_pattern_match`` alongside it.
- The returned :class:`ApprovedPatternMatch` is explicitly a *supporting
  reference* (its docstring and ``note`` say so) and is a different type from
  ``Citation``; nothing here can place an Approved_Document into a Citation.

Search design & testability
----------------------------
Approved patterns live in the Hybrid_Search_Index as distinguished
``source_type=APPROVED_DOCUMENT`` chunks (Task 9.1 / Kebutuhan 4.4), and
Precedents surface via the Task 6.3 :func:`app.services.retrieval.retrieve`
seam. Both the pgvector + ``ts_rank`` queries need a live PostgreSQL, so each is
hidden behind a small injectable searcher protocol:

- :class:`ApprovedPatternSearcher` → :class:`HybridApprovedPatternSearcher`
  (production) keeps only APPROVED_DOCUMENT candidates above a similarity
  ``threshold``, in relevance order.
- Precedent association reuses the existing
  :class:`~app.services.precedent.PrecedentSearcher` seam.

Unit tests inject fakes returning controlled, ordered hits so the full contract
(match tagging, threshold, no-match, traceable precedents, no fabrication) is
exercised offline. **Environment note:** PostgreSQL is not available here, so the
production searchers are written but validated only through the pure logic via
fakes; the SQL arms run against a live DB in integration.

Audit note
----------
Kebutuhan 4.10 / 7.7 require auditing when an Approved_Document or a Precedent is
*associated with a Clause finding*. That association happens when the
Analysis_Engine persists the Finding (Task 15.2), which owns the session and the
Clause/Finding ids. To keep this layer pure and avoid over-building (the
association record does not exist yet at Task 9.3), auditing is left to that
caller; these functions expose the matched ids precisely so the caller can
audit them. Approved_Document *storage* is already audited at Task 9.1 and
Precedent *search* at Task 9.2.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Protocol

from sqlalchemy.orm import Session

from app.models.enums import IndexSourceType
from app.services.precedent import PrecedentHit, PrecedentSearcher
from app.services.retrieval import DEFAULT_K, Candidate, retrieve

#: Default minimum combined (relevance) score for an Approved_Document candidate
#: to count as a *match* (Kebutuhan 4.5, 4.6). The combined score produced by
#: the retrieval fusion is min-max normalised to ``[0, 1]`` per query, so a
#: mid-range default is a reasonable "clearly similar" bar; callers may override.
DEFAULT_APPROVED_PATTERN_THRESHOLD = 0.5

#: Human-readable tag attached to a matched Clause (Kebutuhan 4.6). Exposed as a
#: constant so the Analysis_Engine / UI can reference the exact phrase.
APPROVED_PATTERN_MATCH_NOTE = "konsisten dengan dokumen final sebelumnya"

#: Note used when no approved pattern is relevant (Kebutuhan 4.9) — no error,
#: normal Regulation_Document evaluation continues.
APPROVED_PATTERN_NO_MATCH_NOTE = (
    "tidak ada approved pattern relevan; lanjutkan evaluasi berbasis peraturan"
)

#: Explicit signal that no related Precedent was found (Kebutuhan 7.5). The
#: empty-result note the caller surfaces instead of fabricating a Precedent.
NO_PRECEDENT_FOUND_NOTE = "tidak ditemukan preseden terkait"


@dataclass(frozen=True, slots=True)
class ApprovedPatternMatch:
    """Result of matching a Clause against Approved_Document patterns.

    A **supporting reference only** (Kebutuhan 4.5, 4.6) — explicitly *not* a
    Citation (Kebutuhan 4.7). It carries no Risk_Classification and no priority
    signal, so by construction a match can neither change the risk derived from
    Regulation_Document nor alter review priority (Kebutuhan 4.6, 4.8).

    - ``matched`` — True when a relevant approved pattern was found at/above the
      threshold. Maps directly to ``Finding.approved_pattern_match``.
    - ``approved_document_id`` — the matched Approved_Document's id (the
      best-ranked match), or ``None`` when ``matched`` is False. This is a
      *supporting reference*, never a Citation source.
    - ``relevance_score`` — the combined relevance of the best match, or ``0.0``
      when no match (useful for the UI / debugging; not used for risk).
    - ``note`` — the human-readable tag: :data:`APPROVED_PATTERN_MATCH_NOTE`
      ("konsisten dengan dokumen final sebelumnya") on a match (Kebutuhan 4.6),
      or :data:`APPROVED_PATTERN_NO_MATCH_NOTE` on no match (Kebutuhan 4.9).
    """

    matched: bool
    note: str
    approved_document_id: uuid.UUID | None = None
    relevance_score: float = 0.0


@dataclass(frozen=True, slots=True)
class PrecedentAssociation:
    """Relevant Precedents associated with a Clause as supporting references.

    - ``precedents`` — the relevant :class:`PrecedentHit`s (Judul + unique id),
      ordered by relevance descending, traceable to their source (Kebutuhan
      7.3, 7.4). Empty when none are relevant.
    - ``found`` — True iff ``precedents`` is non-empty. When False the caller
      states "tidak ditemukan preseden terkait" and never fabricates a Precedent
      (Kebutuhan 7.5).
    - ``note`` — :data:`NO_PRECEDENT_FOUND_NOTE` when none were found, else an
      empty string.
    """

    precedents: list[PrecedentHit] = field(default_factory=list)
    found: bool = False
    note: str = ""

    @property
    def precedent_ids(self) -> list[uuid.UUID]:
        """The matched Precedent ids, for ``Finding.precedent_refs`` (Kebutuhan 7.4)."""
        return [hit.precedent_id for hit in self.precedents]


# ---------------------------------------------------------------------------
# Approved pattern search seam (Kebutuhan 4.5)
# ---------------------------------------------------------------------------


class ApprovedPatternSearcher(Protocol):
    """Retrieves Approved_Document patterns from the Hybrid_Search_Index.

    Abstracts the PostgreSQL-backed hybrid query so the match/threshold logic is
    unit-testable without a live database. Returns Approved_Document candidates
    ordered by relevance (combined score) descending.
    """

    def search(self, query: str, k: int) -> list[Candidate]: ...


class HybridApprovedPatternSearcher:
    """Default :class:`ApprovedPatternSearcher` over the Task 6.3 retrieval seam.

    Runs the hybrid retrieval and keeps only candidates whose source is an
    Approved_Document (``source_type=APPROVED_DOCUMENT`` — the distinguished
    ``approved_pattern`` entry from Task 9.1 / Kebutuhan 4.4), preserving the
    relevance-descending order :func:`retrieve` guarantees. Regulation_Document
    candidates are filtered out here so approved-pattern matching only ever sees
    approved patterns.

    :func:`retrieve` runs pgvector + ``ts_rank`` queries that need a live
    PostgreSQL, so this adapter is exercised against a DB only in integration;
    unit tests inject a fake instead.
    """

    def __init__(self, session: Session) -> None:
        self._session = session

    def search(self, query: str, k: int) -> list[Candidate]:
        candidates = retrieve(query, k, session=self._session)
        return [
            cand
            for cand in candidates
            if str(cand.source_type) == str(IndexSourceType.APPROVED_DOCUMENT.value)
        ]


# ---------------------------------------------------------------------------
# Public API (Task 9.3)
# ---------------------------------------------------------------------------


def match_approved_pattern(
    clause_text: str,
    *,
    searcher: ApprovedPatternSearcher,
    threshold: float = DEFAULT_APPROVED_PATTERN_THRESHOLD,
    k: int = DEFAULT_K,
) -> ApprovedPatternMatch:
    """Match a Clause against Approved_Document patterns (Task 9.3 — Kebutuhan 4.5–4.9).

    Retrieves Approved_Document patterns relevant to ``clause_text`` via the
    Hybrid_Search_Index (the injected ``searcher``) and decides whether the
    Clause *matches* an accepted pattern:

    - If the best Approved_Document candidate's combined relevance is at/above
      ``threshold``, returns ``matched=True`` with that Approved_Document's id
      and the tag :data:`APPROVED_PATTERN_MATCH_NOTE` ("konsisten dengan dokumen
      final sebelumnya") (Kebutuhan 4.6).
    - Otherwise (no candidate, or none above ``threshold``) returns
      ``matched=False`` with :data:`APPROVED_PATTERN_NO_MATCH_NOTE` and no
      error, so the caller continues normal Regulation_Document-based evaluation
      (Kebutuhan 4.9).

    **Invariants (Kebutuhan 4.6, 4.7, 4.8), enforced structurally:** this
    function takes no Risk_Classification and returns none, so a match cannot
    change risk or review priority; and the result is a *supporting reference*
    (:class:`ApprovedPatternMatch`), never a Citation — no Citation is ever
    constructed here.

    ``threshold`` must be within ``[0, 1]`` (the combined score's normalised
    range); ``k`` must be non-negative. A blank ``clause_text`` yields an
    immediate no-match (nothing to match against), avoiding a needless query.
    """
    if not 0.0 <= threshold <= 1.0:
        raise ValueError("threshold must be within [0, 1]")
    if k < 0:
        raise ValueError("k must be non-negative")

    query = clause_text.strip()
    if not query or k == 0:
        return _no_match()

    candidates = searcher.search(query, k)

    # Candidates arrive in relevance-descending order; the first at/above the
    # threshold is the best match. (Scanning rather than trusting index 0 keeps
    # the function robust to a searcher that returns slightly out-of-order hits.)
    best: Candidate | None = None
    for cand in candidates:
        if cand.combined_score >= threshold:
            if best is None or cand.combined_score > best.combined_score:
                best = cand

    if best is None:
        return _no_match()

    return ApprovedPatternMatch(
        matched=True,
        note=APPROVED_PATTERN_MATCH_NOTE,
        approved_document_id=best.source_id,
        relevance_score=best.combined_score,
    )


def find_precedents(
    clause_text: str,
    *,
    searcher: PrecedentSearcher,
    k: int = DEFAULT_K,
) -> PrecedentAssociation:
    """Find Precedents relevant to a Clause as supporting references (Task 9.3).

    Searches stored Precedents relevant to ``clause_text`` via the
    Hybrid_Search_Index (the injected ``searcher``, reusing the Task 9.2
    :class:`~app.services.precedent.PrecedentSearcher` seam). Each relevant
    Precedent is returned as a traceable supporting reference (Judul + unique id)
    the caller can attach to the Clause's finding (Kebutuhan 7.4).

    When no Precedent is relevant, returns an empty association with ``found=
    False`` and the explicit note :data:`NO_PRECEDENT_FOUND_NOTE` ("tidak
    ditemukan preseden terkait") — the caller states none were found and never
    fabricates a Precedent (Kebutuhan 7.5).

    ``k`` is clamped to ``[0, DEFAULT_K]`` (≤50, mirroring Precedent search —
    Kebutuhan 7.2). A blank ``clause_text`` yields an immediate empty result.
    """
    if k < 0:
        raise ValueError("k must be non-negative")
    effective_k = min(k, DEFAULT_K)

    query = clause_text.strip()
    if not query or effective_k == 0:
        return PrecedentAssociation(note=NO_PRECEDENT_FOUND_NOTE)

    hits = searcher.search(query, effective_k)
    # Defensive: honour the ≤50 ceiling even if a searcher over-returns.
    hits = list(hits[:effective_k])

    if not hits:
        return PrecedentAssociation(note=NO_PRECEDENT_FOUND_NOTE)

    return PrecedentAssociation(precedents=hits, found=True, note="")


def _no_match() -> ApprovedPatternMatch:
    """Build the canonical no-match result (Kebutuhan 4.9)."""
    return ApprovedPatternMatch(
        matched=False,
        note=APPROVED_PATTERN_NO_MATCH_NOTE,
        approved_document_id=None,
        relevance_score=0.0,
    )


__all__ = [
    "APPROVED_PATTERN_MATCH_NOTE",
    "APPROVED_PATTERN_NO_MATCH_NOTE",
    "DEFAULT_APPROVED_PATTERN_THRESHOLD",
    "NO_PRECEDENT_FOUND_NOTE",
    "ApprovedPatternMatch",
    "ApprovedPatternSearcher",
    "HybridApprovedPatternSearcher",
    "PrecedentAssociation",
    "find_precedents",
    "match_approved_pattern",
]
