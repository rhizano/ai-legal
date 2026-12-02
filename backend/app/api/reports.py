"""Reporting / Dashboard KPI export router (Task 25.2, Kebutuhan 20.6).

Exposes the KPI report export endpoint of the **Reporting / Dashboard KPI**
component (design.md §17):

- ``POST /reports/kpi/export`` — generate a KPI report in the requested
  ``pdf`` / ``csv`` format whose content is *consistent with the active
  filters* (date range on ``upload_timestamp``, Document_Category, review
  status) and return the generated file (Kebutuhan 20.6). The metrics are
  recomputed from the same filters the Dashboard uses, so an exported report
  matches the on-screen Dashboard view for those filters. When no
  Contract_Document matches, the file carries the "tidak ada data" statement
  with no numeric values (Kebutuhan 20.8).

Authorization (Kebutuhan 20.1, 21.4, 21.5)
------------------------------------------
Exporting the Dashboard report is restricted to authenticated Users and gated by
``require_authorization(Action.VIEW_DASHBOARD, ResourceType.DASHBOARD)`` — the
same grant that gates viewing the Dashboard. An unauthenticated request →
**401 "autentikasi diperlukan"**; an authenticated-but-unauthorized request →
**403 "otorisasi tidak mencukupi"**. Because the dependency rejects *before* the
handler runs, a denied request never reaches the service, so no report is
produced or revealed.

Traceability (Kebutuhan 20.7)
-----------------------------
The service recomputes the metrics (recording the Dashboard read) and records
the export (filter snapshot + format) to the append-only Audit_Log; this
endpoint commits those writes so the exported report is traceable.
"""

from __future__ import annotations

import datetime

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.dashboard import _parse_review_status
from app.auth import (
    Action,
    AuthenticatedUser,
    ResourceType,
    require_authorization,
)
from app.db import get_db
from app.services.dashboard_kpi import KpiFilters
from app.services.dashboard_kpi_export import (
    MEDIA_TYPES,
    KpiExportFormat,
    KpiExportGenerationError,
    export_kpi_report,
)
from app.services.object_storage import ObjectStorage, get_object_storage

router = APIRouter(prefix="/reports", tags=["reports"])

# Exporting the KPI report is gated by the same VIEW_DASHBOARD grant that gates
# viewing the Dashboard (Kebutuhan 20.1, 21.4). The dependency rejects before
# the handler runs, so a denied request never produces a file or an audit entry.
_require_dashboard = require_authorization(
    Action.VIEW_DASHBOARD,
    ResourceType.DASHBOARD,
)


class KpiExportRequest(BaseModel):
    """Body for ``POST /reports/kpi/export`` (Kebutuhan 20.6).

    ``format`` must be exactly one of ``pdf`` / ``csv``; any other value is
    rejected with **422** before any generation. The optional filter fields
    mirror the ``GET /dashboard/kpi`` query filters so the export content is
    consistent with the Dashboard view for the same active filters.
    """

    format: str = Field(
        ...,
        description="Export format — exactly one of pdf/csv (Kebutuhan 20.6).",
    )
    date_from: datetime.datetime | None = Field(
        default=None,
        description="Inclusive lower bound on upload_timestamp (ISO-8601).",
    )
    date_to: datetime.datetime | None = Field(
        default=None,
        description="Inclusive upper bound on upload_timestamp (ISO-8601).",
    )
    document_category: str | None = Field(
        default=None,
        description="Restrict to a single Document_Category.",
    )
    review_status: str | None = Field(
        default=None,
        description=(
            "Restrict to a review status "
            "(Belum Dimulai / Sedang Berjalan / Selesai)."
        ),
    )


def _parse_format(value: str) -> KpiExportFormat:
    """Parse the request ``format`` to a :class:`KpiExportFormat` or 422.

    Accepts exactly one of ``pdf`` / ``csv`` (Kebutuhan 20.6); any other value
    is rejected with **422** before any file is generated.
    """
    try:
        return KpiExportFormat(value)
    except ValueError as exc:
        allowed = ", ".join(f.value for f in KpiExportFormat)
        raise HTTPException(
            status_code=422,
            detail=f"format tidak valid: harus salah satu dari {allowed}.",
        ) from exc


@router.post(
    "/kpi/export",
    status_code=status.HTTP_200_OK,
    summary="Export the aggregate Dashboard KPI report consistent with filters",
    responses={
        200: {
            "content": {
                "application/pdf": {},
                "text/csv": {},
            },
            "description": "The generated KPI report file.",
        }
    },
)
def export_kpi_report_endpoint(
    body: KpiExportRequest,
    user: AuthenticatedUser = Depends(_require_dashboard),
    db: Session = Depends(get_db),
    storage: ObjectStorage = Depends(get_object_storage),
) -> Response:
    """Generate and return the KPI report consistent with the active filters (20.6).

    Recomputes the aggregate KPI metrics over the Contract_Documents matching
    the active filters with the same read path the Dashboard uses, then renders
    them to the requested ``pdf`` / ``csv`` format — so the exported content
    matches the Dashboard view for the same filters (Kebutuhan 20.6). When
    nothing matches, the file states "tidak ada data" with no numeric values
    (Kebutuhan 20.8). The computation and the export are recorded to the
    Audit_Log for traceability (Kebutuhan 20.7).

    The authorization dependency guarantees an authorised exporter; an
    unauthenticated request → **401** and an unauthorized one → **403** before
    any report is produced. An invalid ``format`` or ``review_status`` filter →
    **422**; a rendering/storage failure → **500** "ekspor tidak selesai".
    """
    export_format = _parse_format(body.format)
    filters = KpiFilters(
        date_from=body.date_from,
        date_to=body.date_to,
        document_category=body.document_category,
        review_status=_parse_review_status(body.review_status),
    )

    try:
        result = export_kpi_report(
            db,
            export_format=export_format,
            filters=filters,
            user=user,
            storage=storage,
            audit=True,
        )
    except KpiExportGenerationError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(exc),
        ) from exc

    db.commit()

    media_type = MEDIA_TYPES[export_format]
    return Response(
        content=result.data,
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{result.filename}"',
            "X-Kpi-Report-Audit-Id": str(result.audit_entry_id),
        },
    )


__all__ = ["router"]
