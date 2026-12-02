"""Precedent router (Kebutuhan 7.1, 7.2, 7.3, 7.6, 7.7).

Exposes the Precedent endpoints of the *Precedent & Approved_Document Pattern
Matching* component (design.md §11):

- ``POST /precedents`` — store a past contract / legal case / internal legal
  decision as a Precedent in the Knowledge_Base, flagging incomplete metadata,
  and record the action to the Audit_Log → ``{precedent_id, status,
  metadata_incomplete, missing_fields[]}``.
- ``GET /precedents/search?q=&k=`` — search stored Precedents through the
  Hybrid_Search_Index, returning at most 50 results ordered by relevance, each
  carrying its Judul and unique id → ``{results[], result_count}``.

Authorization (Kebutuhan 7.6)
-----------------------------
Accessing internal Precedents is restricted to authorized Users:

- storing is gated by ``require_authorization(Action.WRITE_PRECEDENT,
  ResourceType.PRECEDENT)``;
- searching is gated by ``require_authorization(Action.SEARCH_PRECEDENT,
  ResourceType.PRECEDENT)``.

An unauthenticated request → **401 "autentikasi diperlukan"**; an authenticated
-but-unauthorized request → **403 "otorisasi tidak mencukupi"**. Because the
authorization dependency rejects *before* the handler runs, a denied request
never reaches the service, so no Precedent is stored and no Precedent content is
revealed in search — satisfying Kebutuhan 7.6.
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
)
from app.db import get_db
from app.services.precedent import (
    PrecedentInput,
    search_precedents,
    store_precedent,
)
from app.services.retrieval import DEFAULT_K

router = APIRouter(prefix="/precedents", tags=["precedents"])

# Authorization dependencies (Kebutuhan 7.6).
_require_write = require_authorization(
    Action.WRITE_PRECEDENT,
    ResourceType.PRECEDENT,
)
_require_search = require_authorization(
    Action.SEARCH_PRECEDENT,
    ResourceType.PRECEDENT,
)


class PrecedentRequest(BaseModel):
    """Body for storing a Precedent (Kebutuhan 7.1).

    Required metadata is Judul, Tanggal, Pihak, and Kategori; a missing/blank
    required field does not reject the request — the record is stored and
    flagged incomplete with the missing fields listed (Kebutuhan 7.1).
    """

    judul: str | None = Field(default=None, description="Judul (required; Kebutuhan 7.1).")
    tanggal: str | None = Field(
        default=None,
        description="Tanggal, ISO-8601 YYYY-MM-DD (required; Kebutuhan 7.1).",
    )
    pihak: list[str] | None = Field(
        default=None, description="Pihak / parties (required; Kebutuhan 7.1)."
    )
    kategori: str | None = Field(
        default=None, description="Kategori (required; Kebutuhan 7.1)."
    )


class PrecedentResponse(BaseModel):
    """Confirmation for a stored Precedent (Kebutuhan 7.1)."""

    precedent_id: str
    status: str = Field(
        ...,
        description="'stored' when all required metadata was captured; "
        "'stored_incomplete' when the record needs metadata completion.",
    )
    metadata_incomplete: bool
    missing_fields: list[str]


class PrecedentSearchHit(BaseModel):
    """One Precedent search result (Kebutuhan 7.3).

    Carries the Precedent's Judul and unique ``precedent_id`` so its source can
    be traced; ``relevance_score`` is the Hybrid_Search_Index score used for
    ordering (Kebutuhan 7.2).
    """

    precedent_id: str
    judul: str
    relevance_score: float


class PrecedentSearchResponse(BaseModel):
    """Precedent search response (Kebutuhan 7.2, 7.3, 7.5).

    ``results`` is ordered by relevance descending and capped at 50. An empty
    list explicitly indicates no Precedent was found (Kebutuhan 7.5).
    """

    results: list[PrecedentSearchHit]
    result_count: int


@router.post(
    "",
    response_model=PrecedentResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Store a Precedent in the Knowledge_Base",
)
def store_precedent_endpoint(
    body: PrecedentRequest,
    user: AuthenticatedUser = Depends(_require_write),
    db: Session = Depends(get_db),
) -> PrecedentResponse:
    """Store and audit a Precedent (Kebutuhan 7.1, 7.6, 7.7).

    The authorization dependency guarantees an authorized caller; an
    unauthorized request is rejected with **401/403** before any write so the
    Knowledge_Base is unchanged and no content is revealed (Kebutuhan 7.6). On
    success the record is stored (flagged incomplete when a required field is
    missing — Kebutuhan 7.1) and one Audit_Log entry records the action
    (Kebutuhan 7.7).
    """
    result = store_precedent(
        db,
        data=PrecedentInput(
            judul=body.judul,
            tanggal=body.tanggal,
            pihak=body.pihak,
            kategori=body.kategori,
        ),
        user=user,
    )

    return PrecedentResponse(
        precedent_id=str(result.record_id),
        status="stored_incomplete" if result.metadata_incomplete else "stored",
        metadata_incomplete=result.metadata_incomplete,
        missing_fields=result.missing_fields,
    )


@router.get(
    "/search",
    response_model=PrecedentSearchResponse,
    summary="Search Precedents via the Hybrid_Search_Index",
)
def search_precedents_endpoint(
    q: Annotated[
        str,
        Query(description="Keyword / semantic search query over Precedents."),
    ],
    user: AuthenticatedUser = Depends(_require_search),
    db: Session = Depends(get_db),
    k: Annotated[
        int,
        Query(
            ge=1,
            le=DEFAULT_K,
            description="Maximum results to return (≤50; Kebutuhan 7.2).",
        ),
    ] = DEFAULT_K,
) -> PrecedentSearchResponse:
    """Search Precedents and audit the query (Kebutuhan 7.2, 7.3, 7.5, 7.6, 7.7).

    The authorization dependency guarantees an authorized caller; an
    unauthorized request is rejected with **401/403** before any retrieval so no
    Precedent content is revealed (Kebutuhan 7.6). Returns at most 50 results
    ordered by relevance descending, each with its Judul and unique id
    (Kebutuhan 7.2, 7.3); an empty list means none were found (Kebutuhan 7.5).
    The query is recorded to the Audit_Log (Kebutuhan 7.7).
    """
    result = search_precedents(db, query=q, k=k, user=user)

    results = [
        PrecedentSearchHit(
            precedent_id=str(hit.precedent_id),
            judul=hit.judul,
            relevance_score=hit.relevance_score,
        )
        for hit in result.hits
    ]
    return PrecedentSearchResponse(results=results, result_count=len(results))


__all__ = ["router"]
