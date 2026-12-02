"""Approved_Document router (Kebutuhan 4.1–4.4, 4.10).

Exposes the storage endpoint of the *Precedent & Approved_Document Pattern
Matching* component (design.md §11):

- ``POST /approved-documents`` — store a finalised Contract_Document as an
  Approved_Document (accepted-pattern reference) in the Knowledge_Base, index it
  as a distinguished ``approved_pattern`` entry, and record the action to the
  Audit_Log → ``{approved_document_id, status, metadata_incomplete,
  missing_fields[], indexed}``.

Authorization (Kebutuhan 4.3)
-----------------------------
Storing an Approved_Document is a knowledge-curation action restricted to
authorised Users. The endpoint is gated by
``require_authorization(Action.WRITE_APPROVED_DOCUMENT,
ResourceType.APPROVED_DOCUMENT)``:

- an unauthenticated request → **401 "autentikasi diperlukan"**;
- an authenticated-but-unauthorized request → **403 "otorisasi tidak
  mencukupi"**.

Because the authorization dependency rejects *before* the handler runs, a denied
request never reaches :func:`store_approved_document`, so the Knowledge_Base is
left unchanged (no record created) and no index/audit write occurs — satisfying
Kebutuhan 4.3's "tolak tanpa mengubah Knowledge_Base". Neither rejection reveals
record content.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.auth import (
    Action,
    AuthenticatedUser,
    ResourceType,
    require_authorization,
)
from app.db import get_db
from app.services.approved_document import (
    ApprovedDocumentInput,
    store_approved_document,
)

router = APIRouter(prefix="/approved-documents", tags=["approved-documents"])

# Authorization dependency for storing an Approved_Document (Kebutuhan 4.3).
_require_write = require_authorization(
    Action.WRITE_APPROVED_DOCUMENT,
    ResourceType.APPROVED_DOCUMENT,
)


class ApprovedDocumentRequest(BaseModel):
    """Body for storing an Approved_Document (Kebutuhan 4.1, 4.2, 4.4).

    Required metadata is Judul, Document_Category, and Tanggal Approval; a
    missing/blank required field does not reject the request — the record is
    stored and flagged incomplete (Kebutuhan 4.2). ``pihak`` (parties) is
    optional (Kebutuhan 4.1). ``text`` carries the document content forwarded to
    the Indexer (Kebutuhan 4.4).
    """

    judul: str | None = Field(default=None, description="Judul (required; Kebutuhan 4.1).")
    document_category: str | None = Field(
        default=None, description="Document_Category (required; Kebutuhan 4.1)."
    )
    tanggal_approval: str | None = Field(
        default=None,
        description="Tanggal Approval, ISO-8601 YYYY-MM-DD (required; Kebutuhan 4.1).",
    )
    pihak: list[str] | None = Field(
        default=None, description="Pihak / parties, recorded when available (Kebutuhan 4.1)."
    )
    text: str = Field(
        default="",
        description="Document content forwarded to the Indexer (Kebutuhan 4.4).",
    )


class ApprovedDocumentResponse(BaseModel):
    """Confirmation for a stored Approved_Document (Kebutuhan 4.1, 4.2, 4.4)."""

    approved_document_id: str
    status: str = Field(
        ...,
        description="'stored' when all required metadata was captured; "
        "'stored_incomplete' when the record needs metadata completion.",
    )
    metadata_incomplete: bool
    missing_fields: list[str]
    indexed: bool


@router.post(
    "",
    response_model=ApprovedDocumentResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Store an Approved_Document (accepted-pattern reference)",
)
def store_approved_document_endpoint(
    body: ApprovedDocumentRequest,
    user: AuthenticatedUser = Depends(_require_write),
    db: Session = Depends(get_db),
) -> ApprovedDocumentResponse:
    """Store, index, and audit an Approved_Document (Kebutuhan 4.1, 4.2, 4.4, 4.10).

    The authorization dependency guarantees an authorised caller; an
    unauthorised request is rejected with **401/403** before any write so the
    Knowledge_Base is unchanged (Kebutuhan 4.3). On success the record is stored
    (flagged incomplete when a required field is missing — Kebutuhan 4.2),
    indexed as a distinguished ``approved_pattern`` entry (Kebutuhan 4.4), and
    one Audit_Log entry records the action (Kebutuhan 4.10).
    """
    result = store_approved_document(
        db,
        data=ApprovedDocumentInput(
            judul=body.judul,
            document_category=body.document_category,
            tanggal_approval=body.tanggal_approval,
            pihak=body.pihak,
            text=body.text,
        ),
        user=user,
    )

    return ApprovedDocumentResponse(
        approved_document_id=str(result.record_id),
        status="stored_incomplete" if result.metadata_incomplete else "stored",
        metadata_incomplete=result.metadata_incomplete,
        missing_fields=result.missing_fields,
        indexed=result.indexed,
    )


__all__ = ["router"]
