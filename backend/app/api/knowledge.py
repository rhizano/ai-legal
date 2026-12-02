"""Knowledge repository search router (Kebutuhan 6.1, 6.2, 6.3, 6.5, 6.6, 6.7, 6.8).

Exposes the repository-search endpoint of the *Knowledge Management & Repository
Search* component (design.md §12):

- ``GET /knowledge/search?q=&page=&page_size=&jenis=&tahun=&status=&kategori=&topik=``
  — search the repository (Regulation_Document, Legal_Article, standard clauses,
  Precedent) through the Hybrid_Search_Index (keyword + semantic), returning at
  most 20 results per page ordered by relevance descending, each carrying a
  snippet plus its source identification; metadata filters narrow the results;
  pagination preserves relevance order; no match after filters yields an
  explicit "no results" indication → ``{results[], page, page_size,
  total_results, total_pages, no_results}``.

Authorization (Kebutuhan 6.7)
-----------------------------
Searching the repository is restricted to authenticated Users and gated by
``require_authorization(Action.SEARCH_REPOSITORY, ResourceType.REPOSITORY)``. An
unauthenticated request → **401 "autentikasi diperlukan"**; an authenticated
-but-unauthorized request → **403 "otorisasi tidak mencukupi"**. Because the
authorization dependency rejects *before* the handler runs, a denied request
never reaches the service, so no repository entry or snippet is revealed —
satisfying Kebutuhan 6.7.

The query (acting User, query text, applied filters, result count, timestamp) is
recorded to the Audit_Log by the service (Kebutuhan 6.8).
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.auth import (
    Action,
    AuthenticatedUser,
    ResourceType,
    require_authorization,
    require_roles,
)
from app.db import get_db
from app.models.enums import UserRole
from app.services.knowledge_search import (
    DEFAULT_PAGE_SIZE,
    SearchFilters,
    search_knowledge,
)
from app.services.standard_clause import (
    StandardClauseInput,
    store_standard_clause,
)

router = APIRouter(prefix="/knowledge", tags=["knowledge"])

# Authorization dependency (Kebutuhan 6.7).
_require_search = require_authorization(
    Action.SEARCH_REPOSITORY,
    ResourceType.REPOSITORY,
)

# Saving a reusable clause library entry is a knowledge-curation action,
# restricted to curation roles (Legal Officer / Legal Counsel / Legal).
# require_roles rejects an unauthenticated request with 401 and an
# authenticated-but-unauthorized one with 403 (Kebutuhan 6.7-aligned).
_require_curation = require_roles(
    UserRole.LEGAL_OFFICER,
    UserRole.LEGAL_COUNSEL,
    UserRole.LEGAL_REVIEWER,
)


class KnowledgeSearchHit(BaseModel):
    """One repository search result (Kebutuhan 6.1, 6.2, 6.3).

    Carries the source identification (``source_type``, ``source_id``,
    ``title``) so the result is traceable, a ``snippet`` of the query-matching
    text (Kebutuhan 6.3), the ``relevance_score`` used for ordering (Kebutuhan
    6.1), and the per-record metadata exposed for transparency.
    """

    source_type: str
    source_id: str
    title: str
    snippet: str
    relevance_score: float
    jenis_peraturan: str | None = None
    tahun: int | None = None
    status: str | None = None
    kategori_klausa: str | None = None
    topik: str | None = None


class KnowledgeSearchResponse(BaseModel):
    """Repository search response (Kebutuhan 6.1, 6.5, 6.6).

    ``results`` is ordered by relevance descending and capped at ``page_size``
    (≤20). ``no_results`` is ``True`` when nothing matched after filters — an
    explicit "no results" indication with an empty ``results`` list (Kebutuhan
    6.6). ``total_results`` / ``total_pages`` let the client page through the
    full result set while relevance order is preserved across pages (Kebutuhan
    6.5).
    """

    results: list[KnowledgeSearchHit]
    page: int
    page_size: int
    total_results: int
    total_pages: int
    no_results: bool


@router.get(
    "/search",
    response_model=KnowledgeSearchResponse,
    summary="Search the legal knowledge repository via the Hybrid_Search_Index",
)
def search_knowledge_endpoint(
    q: Annotated[
        str,
        Query(description="Keyword / semantic search query over the repository."),
    ],
    user: AuthenticatedUser = Depends(_require_search),
    db: Session = Depends(get_db),
    page: Annotated[
        int,
        Query(ge=1, description="1-based page number (Kebutuhan 6.5)."),
    ] = 1,
    page_size: Annotated[
        int,
        Query(
            ge=1,
            le=DEFAULT_PAGE_SIZE,
            description="Results per page (≤20; Kebutuhan 6.1).",
        ),
    ] = DEFAULT_PAGE_SIZE,
    jenis: Annotated[
        str | None,
        Query(description="Filter: Jenis Peraturan (Kebutuhan 6.2)."),
    ] = None,
    tahun: Annotated[
        int | None,
        Query(description="Filter: Tahun / year (Kebutuhan 6.2)."),
    ] = None,
    status_filter: Annotated[
        str | None,
        Query(
            alias="status",
            description="Filter: Status Aktif/Diubah/Dicabut (Kebutuhan 6.2).",
        ),
    ] = None,
    kategori: Annotated[
        str | None,
        Query(description="Filter: clause category (Kebutuhan 6.2)."),
    ] = None,
    topik: Annotated[
        str | None,
        Query(description="Filter: topic (Kebutuhan 6.2)."),
    ] = None,
) -> KnowledgeSearchResponse:
    """Search the repository and audit the query (Kebutuhan 6.1–6.8).

    The authorization dependency guarantees an authorized caller; an
    unauthorized request is rejected with **401/403** before any retrieval so no
    repository entry or snippet is revealed (Kebutuhan 6.7). Returns at most 20
    results per page ordered by relevance descending, each with a snippet and
    source identification (Kebutuhan 6.1, 6.3); metadata filters narrow the
    results (Kebutuhan 6.2); pagination preserves relevance order (Kebutuhan
    6.5); an empty filtered set yields ``no_results=True`` (Kebutuhan 6.6). The
    query is recorded to the Audit_Log (Kebutuhan 6.8).
    """
    result_page = search_knowledge(
        db,
        query=q,
        filters=SearchFilters(
            jenis_peraturan=jenis,
            tahun=tahun,
            status=status_filter,
            kategori_klausa=kategori,
            topik=topik,
        ),
        page=page,
        page_size=page_size,
        user=user,
    )

    results = [
        KnowledgeSearchHit(
            source_type=hit.source_type,
            source_id=str(hit.source_id),
            title=hit.title,
            snippet=hit.snippet,
            relevance_score=hit.relevance_score,
            jenis_peraturan=hit.jenis_peraturan,
            tahun=hit.tahun,
            status=hit.status,
            kategori_klausa=hit.kategori_klausa,
            topik=hit.topik,
        )
        for hit in result_page.results
    ]
    return KnowledgeSearchResponse(
        results=results,
        page=result_page.page,
        page_size=result_page.page_size,
        total_results=result_page.total_results,
        total_pages=result_page.total_pages,
        no_results=result_page.no_results,
    )


class StandardClauseRequest(BaseModel):
    """Body for saving a reusable clause library entry (Kebutuhan 6.4).

    Judul, clause_type, and text are required — a reusable clause has no meaning
    without a title, a category, and the clause body (with no text there is
    nothing to index and therefore nothing retrievable). ``topik`` is optional
    and, like ``clause_type``, is a repository-search filter dimension
    (Kebutuhan 6.2).
    """

    judul: str = Field(..., min_length=1, description="Clause title (required).")
    clause_type: str = Field(
        ..., min_length=1, description="Clause category / kategori klausa (required)."
    )
    text: str = Field(
        ..., min_length=1, description="Clause / template body forwarded to the Indexer."
    )
    topik: str | None = Field(
        default=None, description="Optional topic label (search filter; Kebutuhan 6.2)."
    )


class StandardClauseResponse(BaseModel):
    """Confirmation for a stored standard clause (Kebutuhan 6.4).

    ``indexed`` is ``True`` when the clause text was forwarded to the Indexer so
    the entry is retrievable on subsequent ``GET /knowledge/search`` queries as a
    ``standard_clause`` result (Kebutuhan 6.4, 6.1).
    """

    standard_clause_id: str
    status: str = "stored"
    indexed: bool


@router.post(
    "/clauses",
    response_model=StandardClauseResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Save a reusable standard/template clause to the repository",
)
def store_standard_clause_endpoint(
    body: StandardClauseRequest,
    user: AuthenticatedUser = Depends(_require_curation),
    db: Session = Depends(get_db),
) -> StandardClauseResponse:
    """Store, index, and audit a reusable clause library entry (Kebutuhan 6.4).

    The authorization dependency guarantees an authorised caller; an
    unauthenticated request is rejected with **401** and an authenticated-but
    -unauthorized one with **403** before any write, so no entry is created
    (Kebutuhan 6.7-aligned). On success the clause is stored and its text
    forwarded to the Indexer with ``source_type=STANDARD_CLAUSE`` so it is
    retrievable on subsequent repository searches as a ``standard_clause``
    result (Kebutuhan 6.4, 6.1); the action is recorded to the Audit_Log.
    """
    result = store_standard_clause(
        db,
        data=StandardClauseInput(
            judul=body.judul,
            clause_type=body.clause_type,
            text=body.text,
            topik=body.topik,
        ),
        user=user,
    )
    return StandardClauseResponse(
        standard_clause_id=str(result.record_id),
        status="stored",
        indexed=result.indexed,
    )


__all__ = ["router"]
