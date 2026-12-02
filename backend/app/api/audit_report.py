"""Audit_Report Export router (Task 24.1, Kebutuhan 19, 23).

Exposes the per-document Audit_Report export endpoint of the **Audit_Report
Export** component (design.md §17, Kebutuhan 19):

- ``POST /contracts/{id}/audit-report`` — generate an Audit_Report for a
  *reviewed* Contract_Document in the requested ``pdf`` / ``docx`` format and
  return the generated file (Kebutuhan 19.1). The report carries a Risk Matrix,
  an Executive Summary, the complete Redline set and a list of legal references
  with exact Citations (or the "no legal basis" statement), and the first page
  carries the advisory notice (Kebutuhan 19.4–19.6, 23.3).

Authorization (Kebutuhan 21.4, 21.5)
------------------------------------
Exporting is gated by ``require_authorization(EXPORT_AUDIT_REPORT,
AUDIT_REPORT)``. Because the dependency rejects *before* the handler runs, an
unauthenticated request → **401 "autentikasi diperlukan"** and an unauthorized
one → **403 "otorisasi tidak mencukupi"** without producing any file or writing
any Audit_Log entry. Neither rejection reveals resource content.

Error mapping
-------------
- unknown Contract_Document → **404** (:class:`ContractNotFoundError`);
- review not yet complete → **409** (:class:`ReviewNotCompleteError`) — the
  export is rejected with no file produced (Kebutuhan 19.2);
- generation/storage failure → **500** (:class:`AuditReportGenerationError`) —
  "ekspor tidak selesai"; the reviewed document and its analysis results are
  preserved unchanged (Kebutuhan 19.3);
- an invalid ``format`` value → **422** (rejected before any generation).
"""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Response, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.auth import (
    Action,
    AuthenticatedUser,
    ResourceType,
    require_authorization,
)
from app.db import get_db
from app.services.approval_summary import ContractNotFoundError
from app.services.audit_report import (
    AuditReportGenerationError,
    ExportFormat,
    ReviewNotCompleteError,
    generate_audit_report,
)
from app.services.object_storage import ObjectStorage, get_object_storage

router = APIRouter(prefix="/contracts", tags=["audit-report"])

# Exporting an Audit_Report is gated by the EXPORT_AUDIT_REPORT action on the
# AUDIT_REPORT resource type (Kebutuhan 21.4). The dependency rejects before the
# handler runs, so a denied request never produces a file or an audit entry.
_require_export = require_authorization(
    Action.EXPORT_AUDIT_REPORT,
    ResourceType.AUDIT_REPORT,
)

#: MIME types for the export formats.
_MEDIA_TYPES: dict[ExportFormat, str] = {
    ExportFormat.PDF: "application/pdf",
    ExportFormat.DOCX: (
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    ),
    ExportFormat.HTML: "text/html; charset=utf-8",
}


class AuditReportRequest(BaseModel):
    """Body for ``POST /contracts/{id}/audit-report`` (Kebutuhan 19.1).

    ``format`` must be exactly one of ``pdf`` / ``docx`` / ``html``; any other value is
    rejected with **422** before any generation.
    """

    format: str = Field(
        ...,
        description="Export format — exactly one of pdf/docx/html (Kebutuhan 19.1).",
    )


def _parse_format(value: str) -> ExportFormat:
    """Parse the request ``format`` to an :class:`ExportFormat` or 422.

    Accepts exactly one of ``pdf`` / ``docx`` (Kebutuhan 19.1); any other value
    is rejected with **422** before any file is generated.
    """
    try:
        return ExportFormat(value)
    except ValueError as exc:
        allowed = ", ".join(f.value for f in ExportFormat)
        raise HTTPException(
            status_code=422,
            detail=f"format tidak valid: harus salah satu dari {allowed}.",
        ) from exc


@router.post(
    "/{contract_id}/audit-report",
    status_code=status.HTTP_200_OK,
    summary="Export the Audit_Report for a reviewed Contract_Document",
    responses={
        200: {
            "content": {
                "application/pdf": {},
                "application/vnd.openxmlformats-officedocument.wordprocessingml."
                "document": {},
            },
            "description": "The generated Audit_Report file.",
        }
    },
)
def export_audit_report_endpoint(
    body: AuditReportRequest,
    contract_id: Annotated[uuid.UUID, Path(description="Contract_Document id")],
    user: AuthenticatedUser = Depends(_require_export),
    db: Session = Depends(get_db),
    storage: ObjectStorage = Depends(get_object_storage),
) -> Response:
    """Generate and return the Audit_Report for a reviewed Contract_Document (19).

    Generates the report in the requested format ≤30 seconds (Kebutuhan 19.1),
    with a Risk Matrix, an Executive Summary, the complete Redline set and the
    legal-reference list with exact Citations (or the "no legal basis"
    statement), and the first-page advisory notice (Kebutuhan 19.4–19.6, 23.3).
    The generated bytes are returned as a file download and the export is written
    to the Audit_Log.

    The authorization dependency guarantees an authorised exporter; an
    unauthenticated request → **401** and an unauthorized one → **403** before
    any generation, so no file is produced. When the Contract_Document does not
    exist → **404**; when its review is not complete → **409** with no file
    produced (Kebutuhan 19.2); when generation fails → **500** "ekspor tidak
    selesai" with the reviewed document and analysis preserved (Kebutuhan 19.3);
    an invalid ``format`` → **422** before any generation.
    """
    export_format = _parse_format(body.format)

    try:
        result = generate_audit_report(
            db,
            contract_id=contract_id,
            export_format=export_format,
            user=user,
            storage=storage,
        )
    except ContractNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except ReviewNotCompleteError as exc:
        # Review not complete → reject with no file produced (Kebutuhan 19.2).
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc
    except AuditReportGenerationError as exc:
        # Generation failed → "ekspor tidak selesai"; reviewed state preserved
        # (Kebutuhan 19.3).
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(exc),
        ) from exc

    data = storage.get(result.file_ref)
    media_type = _MEDIA_TYPES[export_format]
    return Response(
        content=data,
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{result.filename}"',
            "X-Audit-Report-Id": str(result.audit_entry_id),
        },
    )


__all__ = ["router"]
