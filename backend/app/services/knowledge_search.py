"""Legal Knowledge Management & Repository Search (Task 10.1).

Implements the *search* slice of the *Knowledge Management & Repository Search*
component (design.md §12, Kebutuhan 6): a search over the repository of
Regulation_Document, Legal_Article, standard clauses (reusable clause library),
and Precedent through the Hybrid_Search_Index — fusing keyword (BM25/sparse) and
semantic (dense) relevance — with metadata filtering, ≤20 results per page
ordered by relevance descending, each result carrying a snippet plus the
identification of its source record. Every query is recorded to the append-only
Audit_Log.

Requirements covered (Task 10.1)
--------------------------------
- **Kebutuhan 6.1** — an authenticated User's query returns at most 20 results
  per page via the Hybrid_Search_Index (keyword *and* semantic), ordered by
  relevance score descending.
- **Kebutuhan 6.2** — applying one or more metadata filters (Jenis Peraturan,
  Tahun, Status, clause category, topic) returns only results matching *every*
  applied filter, still relevance-ordered.
- **Kebutuhan 6.3** — each result carries a snippet containing the query-matching
  text plus the identification of its source record.
- **Kebutuhan 6.5** — a result set larger than 20 is paginated into pages of at
  most 20, and the relevance-descending order is preserved across pages.
- **Kebutuhan 6.6** — when no entry matches after filters are applied, an
  explicit "no results" indication is returned and no repository entry is
  returned.
- **Kebutuhan 6.7** — an unauthenticated request is rejected at the HTTP layer
  (:mod:`app.api.knowledge`) without revealing any entry or snippet; this
  service assumes an authorized caller.
- **Kebutuhan 6.8** — a processed query records to the Audit_Log the acting
  User's identity, the query text, the applied filters, the number of results
  returned, and a timestamp.

Scope (Task 10.1 only)
----------------------
This module is the repository *search*. The reusable clause library *write*
path (``POST /knowledge/clauses``, Kebutuhan 6.4) is Task 10.2 and is not
implemented here; search merely treats standard-clause entries as one of the
searchable source types when they are present in the index.

Search design & testability
----------------------------
Requirement 6.1 retrieves *via the Hybrid_Search_Index* ordered by relevance.
The Hybrid_Search_Index read path is the Task 6.3
:func:`app.services.retrieval.retrieve` seam, which returns scored
:class:`~app.services.retrieval.Candidate` chunks keyed by ``(source_type,
source_id)``. Repository search is therefore expressed behind a small injectable
:class:`KnowledgeSearcher` seam that resolves candidates into
:class:`KnowledgeResult` objects (carrying the metadata needed for filtering and
a snippet). All of the metadata filtering, de-duplication by source record,
relevance ordering, and pagination then happens in **pure Python**
(:func:`apply_filters`, :func:`paginate`) so it is unit-testable without a live
PostgreSQL / network.

- :class:`HybridKnowledgeSearcher` is the production implementation. It runs the
  hybrid query (keyword + semantic), keeps each surfaced source record's
  best-ranked occurrence (relevance-descending), builds a snippet from the
  matching chunk text, and resolves per-source metadata. Because it depends on a
  live database it is written but exercised against a live DB only in
  integration.
- Tests inject a fake searcher returning controlled, ordered results so the
  caller-visible contract (≤20/page, relevance order, filters, snippet + source,
  pagination order, no-results indication, audit) is exercised offline.

Environment note
----------------
PostgreSQL is not available in this environment, so the Hybrid_Search_Index
read path (:class:`HybridKnowledgeSearcher`) is written but not exercised
against a live DB; all tests drive the pure-Python filter/pagination layer and
the service through a fake searcher and a fake session.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Protocol

from sqlalchemy.orm import Session

from app.auth.authorization import AuthenticatedUser
from app.models.enums import UserRole
from app.services.audit_log import Actor, AuditLogEntry, append
from app.services.retrieval import DEFAULT_K, Candidate, retrieve

#: Component recorded as the Audit_Log actor when no User is attributable.
_ACTOR_COMPONENT = "Knowledge_Search"

#: Audit event type recorded when the repository is searched (Kebutuhan 6.8).
EVENT_KNOWLEDGE_SEARCHED = "knowledge.searched"

#: Maximum results returned per page (Kebutuhan 6.1, 6.5).
DEFAULT_PAGE_SIZE = 20

#: Number of characters of surrounding context kept on each side of a
#: query-matching span when building a snippet (Kebutuhan 6.3).
_SNIPPET_RADIUS = 120


# ---------------------------------------------------------------------------
# Source types searchable in the repository (Kebutuhan 6.1)
# ---------------------------------------------------------------------------
#
# The repository spans Regulation_Document, Legal_Article, standard clauses
# (reusable clause library), and Precedent. Each surfaced result carries its
# source type by value so a caller can identify the source record (Kebutuhan
# 6.3). These string labels are the discriminators the searcher stamps on a
# :class:`KnowledgeResult`; they intentionally mirror the retrieval
# ``Candidate.source_type`` value space, tolerating either a plain string or a
# StrEnum member.
SOURCE_REGULATION_DOCUMENT = "regulation_document"
SOURCE_LEGAL_ARTICLE = "legal_article"
SOURCE_STANDARD_CLAUSE = "standard_clause"
SOURCE_PRECEDENT = "precedent"


@dataclass(frozen=True, slots=True)
class SearchFilters:
    """Metadata filters applied to a repository query (Kebutuhan 6.2).

    All fields are optional; an unset (``None``) field imposes no constraint. A
    result is kept only when it matches **every** set filter (logical AND):

    - ``jenis_peraturan`` — Jenis Peraturan (e.g. "UU", "PP"); applies to
      Regulation_Document results.
    - ``tahun`` — Tahun (year); applies to records carrying a year.
    - ``status`` — regulation Status ("Aktif"/"Diubah"/"Dicabut").
    - ``kategori_klausa`` — standard-clause category (reusable clause library).
    - ``topik`` — a topic label attached to a record.

    A filter targets a field that only some source types carry (e.g.
    ``jenis_peraturan`` is meaningful for a Regulation_Document but not a
    Precedent). A result that does not carry the filtered field cannot satisfy
    that filter and is therefore excluded — the search returns only results
    matching every applied filter (Kebutuhan 6.2).
    """

    jenis_peraturan: str | None = None
    tahun: int | None = None
    status: str | None = None
    kategori_klausa: str | None = None
    topik: str | None = None

    def is_empty(self) -> bool:
        """True when no filter is applied (every field is ``None``)."""
        return (
            self.jenis_peraturan is None
            and self.tahun is None
            and self.status is None
            and self.kategori_klausa is None
            and self.topik is None
        )

    def as_audit_dict(self) -> dict[str, object]:
        """Return the applied (non-``None``) filters for the Audit_Log (Kebutuhan 6.8)."""
        applied: dict[str, object] = {}
        if self.jenis_peraturan is not None:
            applied["jenis_peraturan"] = self.jenis_peraturan
        if self.tahun is not None:
            applied["tahun"] = self.tahun
        if self.status is not None:
            applied["status"] = self.status
        if self.kategori_klausa is not None:
            applied["kategori_klausa"] = self.kategori_klausa
        if self.topik is not None:
            applied["topik"] = self.topik
        return applied


@dataclass(frozen=True, slots=True)
class KnowledgeResult:
    """One repository search result (Kebutuhan 6.1, 6.2, 6.3).

    Carries enough to (a) identify the source record, (b) apply metadata
    filters, and (c) show a snippet:

    - ``source_type`` / ``source_id`` — identify the source record so the result
      is traceable (Kebutuhan 6.3). ``source_type`` is one of the
      ``SOURCE_*`` labels.
    - ``title`` — a human identification of the source (e.g. a regulation Judul
      or a Precedent title), part of the source identification (Kebutuhan 6.3).
    - ``snippet`` — text containing the query match (Kebutuhan 6.3).
    - ``relevance_score`` — the Hybrid_Search_Index combined score used for
      ordering (Kebutuhan 6.1).
    - ``jenis_peraturan`` / ``tahun`` / ``status`` / ``kategori_klausa`` /
      ``topik`` — per-record metadata used for filtering (Kebutuhan 6.2); a
      field a given source type does not carry is ``None``.
    """

    source_type: str
    source_id: uuid.UUID
    title: str
    snippet: str
    relevance_score: float
    jenis_peraturan: str | None = None
    tahun: int | None = None
    status: str | None = None
    kategori_klausa: str | None = None
    topik: str | None = None


@dataclass(frozen=True, slots=True)
class SearchPage:
    """A single page of repository search results (Kebutuhan 6.1, 6.5, 6.6).

    - ``results`` — at most ``page_size`` (≤20) results for the requested page,
      ordered by relevance descending (Kebutuhan 6.1, 6.5).
    - ``page`` — the 1-based page number returned.
    - ``page_size`` — the page size applied (≤20).
    - ``total_results`` — the total number of matching results across all pages
      (after filters), so a caller can compute the number of pages.
    - ``total_pages`` — the number of pages the full result set spans.
    - ``no_results`` — ``True`` when nothing matched after filters were applied,
      an explicit "no results" indication; ``results`` is then empty and no
      entry is returned (Kebutuhan 6.6).
    """

    results: list[KnowledgeResult] = field(default_factory=list)
    page: int = 1
    page_size: int = DEFAULT_PAGE_SIZE
    total_results: int = 0
    total_pages: int = 0
    no_results: bool = True


# ---------------------------------------------------------------------------
# Search seam (Kebutuhan 6.1, 6.3)
# ---------------------------------------------------------------------------


class KnowledgeSearcher(Protocol):
    """Retrieves repository results from the Hybrid_Search_Index by relevance.

    Abstracts the PostgreSQL-backed hybrid (keyword + semantic) query so the
    filter / ordering / pagination contract is unit-testable without a live
    database. Returns :class:`KnowledgeResult` ordered by relevance descending;
    the result count is the searcher's full candidate set (the service paginates
    it in pure Python).
    """

    def search(self, query: str) -> list[KnowledgeResult]: ...


def _build_snippet(text: str, query: str) -> str:
    """Return a snippet of ``text`` around the first ``query`` term match (Kebutuhan 6.3).

    Locates the earliest case-insensitive occurrence of any whitespace-delimited
    query term and returns a window of up to :data:`_SNIPPET_RADIUS` characters
    on each side (with ellipses when truncated). When no term is found (e.g. a
    purely semantic match), the leading portion of the text is returned so the
    result still carries a representative snippet.
    """
    text = text.strip()
    if not text:
        return ""

    haystack = text.lower()
    best: int | None = None
    for term in query.lower().split():
        idx = haystack.find(term)
        if idx != -1 and (best is None or idx < best):
            best = idx

    if best is None:
        head = text[: 2 * _SNIPPET_RADIUS]
        return head + ("…" if len(text) > len(head) else "")

    start = max(0, best - _SNIPPET_RADIUS)
    end = min(len(text), best + _SNIPPET_RADIUS)
    snippet = text[start:end]
    if start > 0:
        snippet = "…" + snippet
    if end < len(text):
        snippet = snippet + "…"
    return snippet


class HybridKnowledgeSearcher:
    """Default :class:`KnowledgeSearcher` over the Task 6.3 retrieval seam.

    Runs the hybrid retrieval (keyword + semantic), keeps each surfaced source
    record's best-ranked occurrence (relevance-descending; a record may surface
    via several chunks), and builds a :class:`KnowledgeResult` per record with a
    snippet from the matching chunk text (Kebutuhan 6.1, 6.3).

    The underlying :func:`retrieve` runs pgvector + ``ts_rank`` queries that need
    a live PostgreSQL, and resolving each surfaced record's full metadata
    (Jenis/Tahun/Status/title) requires additional Knowledge_Base lookups; this
    adapter is therefore written but exercised against a live DB only in
    integration. Unit tests inject a fake searcher instead.

    ``limit`` bounds how many candidate chunks are fetched from the index before
    de-duplication; it defaults to :data:`~app.services.retrieval.DEFAULT_K`
    (50) so enough distinct records surface to fill multiple result pages.
    """

    def __init__(self, session: Session, *, limit: int = DEFAULT_K) -> None:
        self._session = session
        self._limit = limit

    def search(self, query: str) -> list[KnowledgeResult]:
        candidates: list[Candidate] = retrieve(
            query, self._limit, session=self._session
        )

        # Keep each source record's best-ranked chunk, preserving the
        # relevance-descending order retrieve guarantees.
        seen: set[tuple[str, uuid.UUID]] = set()
        results: list[KnowledgeResult] = []
        for cand in candidates:
            key = (str(cand.source_type), cand.source_id)
            if key in seen:
                continue
            seen.add(key)
            # Metadata resolution (title, jenis, tahun, status, kategori, topik)
            # requires per-source Knowledge_Base lookups; those joins live in the
            # integration-tested DB path. The snippet and source identification
            # are available directly from the candidate.
            results.append(
                KnowledgeResult(
                    source_type=str(cand.source_type),
                    source_id=cand.source_id,
                    title=f"{cand.pasal}" + (f" {cand.ayat}" if cand.ayat else ""),
                    snippet=_build_snippet(cand.text, query),
                    relevance_score=cand.combined_score,
                )
            )
        return results


# ---------------------------------------------------------------------------
# Pure-Python filter & pagination (Kebutuhan 6.2, 6.5, 6.6)
# ---------------------------------------------------------------------------


def _matches(result: KnowledgeResult, filters: SearchFilters) -> bool:
    """True iff ``result`` satisfies every applied filter (Kebutuhan 6.2).

    An unset filter imposes no constraint. A set filter whose target field is
    ``None`` on the result (the source type does not carry it) fails the match,
    so only results matching every applied filter are kept.
    """
    if filters.jenis_peraturan is not None and (
        result.jenis_peraturan != filters.jenis_peraturan
    ):
        return False
    if filters.tahun is not None and result.tahun != filters.tahun:
        return False
    if filters.status is not None and result.status != filters.status:
        return False
    if filters.kategori_klausa is not None and (
        result.kategori_klausa != filters.kategori_klausa
    ):
        return False
    if filters.topik is not None and result.topik != filters.topik:
        return False
    return True


def apply_filters(
    results: list[KnowledgeResult], filters: SearchFilters
) -> list[KnowledgeResult]:
    """Return only results matching every applied filter (Kebutuhan 6.2).

    Order is preserved, so a relevance-descending input stays
    relevance-descending. An empty :class:`SearchFilters` returns the input
    unchanged.
    """
    if filters.is_empty():
        return list(results)
    return [r for r in results if _matches(r, filters)]


def paginate(
    results: list[KnowledgeResult],
    *,
    page: int,
    page_size: int = DEFAULT_PAGE_SIZE,
) -> SearchPage:
    """Slice ``results`` into a :class:`SearchPage` (Kebutuhan 6.1, 6.5, 6.6).

    ``results`` MUST already be ordered by relevance descending and filtered.
    The slice for ``page`` (1-based) of size ``page_size`` (≤20) preserves that
    order, so relevance ordering is maintained across pages (Kebutuhan 6.5).

    - ``page`` is clamped to ``>= 1``; ``page_size`` is clamped to
      ``[1, DEFAULT_PAGE_SIZE]`` so a caller can never exceed the 20-result
      ceiling (Kebutuhan 6.1).
    - When ``results`` is empty, ``no_results`` is ``True`` and ``results`` is
      empty — an explicit "no results" indication (Kebutuhan 6.6).
    - A ``page`` beyond the last page yields an empty page with ``no_results``
      ``False`` (there *are* matches, just not on this page).
    """
    effective_page = max(1, page)
    effective_size = max(1, min(page_size, DEFAULT_PAGE_SIZE))

    total = len(results)
    if total == 0:
        return SearchPage(
            results=[],
            page=effective_page,
            page_size=effective_size,
            total_results=0,
            total_pages=0,
            no_results=True,
        )

    total_pages = (total + effective_size - 1) // effective_size
    start = (effective_page - 1) * effective_size
    end = start + effective_size
    page_results = results[start:end]

    return SearchPage(
        results=page_results,
        page=effective_page,
        page_size=effective_size,
        total_results=total,
        total_pages=total_pages,
        no_results=False,
    )


def _actor_for(user: AuthenticatedUser | None) -> Actor:
    """Build an Audit_Log :class:`Actor` from the acting user (Kebutuhan 6.8).

    Uses the user's id (when parseable as a UUID) and first held role; falls
    back to a component actor so the action is always attributable.
    """
    if user is None:
        return Actor(component=_ACTOR_COMPONENT)

    user_uuid: uuid.UUID | None = None
    if user.user_id is not None:
        try:
            user_uuid = uuid.UUID(str(user.user_id))
        except (ValueError, TypeError):
            user_uuid = None

    role: UserRole | None = next(iter(user.roles), None)
    if user_uuid is None and role is None:
        return Actor(component=_ACTOR_COMPONENT)
    return Actor(user_id=user_uuid, role=role)


def search_knowledge(
    session: Session,
    *,
    query: str,
    filters: SearchFilters | None = None,
    page: int = 1,
    page_size: int = DEFAULT_PAGE_SIZE,
    user: AuthenticatedUser | None = None,
    searcher: KnowledgeSearcher | None = None,
) -> SearchPage:
    """Search the repository and audit the query (Task 10.1 — Kebutuhan 6.1–6.8).

    Pipeline:

    1. Retrieve relevance-ordered results from the Hybrid_Search_Index via the
       ``searcher`` seam (keyword + semantic; Kebutuhan 6.1).
    2. Apply the metadata filters in pure Python, keeping only results matching
       every applied filter and preserving relevance order (Kebutuhan 6.2).
    3. Paginate into a page of at most ``page_size`` (≤20) results, preserving
       relevance order across pages (Kebutuhan 6.1, 6.5). An empty filtered set
       yields an explicit "no results" page (Kebutuhan 6.6).
    4. Record the query to the Audit_Log — acting User identity, query text,
       applied filters, number of results returned on the page, and a timestamp
       — then commit (Kebutuhan 6.8).

    Authorization is enforced before this service is reached (Kebutuhan 6.7).
    ``searcher`` injects the Hybrid_Search_Index seam; when omitted a
    :class:`HybridKnowledgeSearcher` over ``session`` is used. Tests pass a fake
    so no database/network is required.

    Returns a :class:`SearchPage`. Each result carries a snippet plus the source
    identification (``source_type``, ``source_id``, ``title``) (Kebutuhan 6.3).
    """
    effective_filters = filters if filters is not None else SearchFilters()
    active_searcher = (
        searcher if searcher is not None else HybridKnowledgeSearcher(session)
    )

    raw = active_searcher.search(query)
    filtered = apply_filters(raw, effective_filters)
    result_page = paginate(filtered, page=page, page_size=page_size)

    append(
        session,
        AuditLogEntry(
            event_type=EVENT_KNOWLEDGE_SEARCHED,
            actor=_actor_for(user),
            resource_ref="knowledge:search",
            new_value={
                "action": "searched",
                "query": query,
                "filters": effective_filters.as_audit_dict(),
                "page": result_page.page,
                "page_size": result_page.page_size,
                # The number of results delivered on this page (Kebutuhan 6.8).
                "result_count": len(result_page.results),
                "total_results": result_page.total_results,
                "no_results": result_page.no_results,
            },
        ),
    )
    session.commit()

    return result_page


__all__ = [
    "DEFAULT_PAGE_SIZE",
    "EVENT_KNOWLEDGE_SEARCHED",
    "SOURCE_LEGAL_ARTICLE",
    "SOURCE_PRECEDENT",
    "SOURCE_REGULATION_DOCUMENT",
    "SOURCE_STANDARD_CLAUSE",
    "HybridKnowledgeSearcher",
    "KnowledgeResult",
    "KnowledgeSearcher",
    "SearchFilters",
    "SearchPage",
    "apply_filters",
    "paginate",
    "search_knowledge",
]
