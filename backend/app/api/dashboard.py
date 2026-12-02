"""Reporting / Dashboard KPI router (Task 25.1, Kebutuhan 20).

Exposes the aggregate-metrics endpoint of the **Reporting / Dashboard KPI**
component (design.md §17):

- ``GET /dashboard/kpi?date_from=&date_to=&document_category=&review_status=``
  — compute the aggregate KPI metrics over the Contract_Documents matching the
  active filters: the review-status breakdown with a count per status
  (Kebutuhan 20.1), the aggregate risk distribution with a count *and*
  percentage per Red/Yellow/Green totalling 100% (Kebutuhan 20.2), the average
  turnaround in hours from upload to the Selesai timestamp (Kebutuhan 20.3), and
  the open compliance issues — every unresolved Red_Flag / Yellow_Flag Finding
  identified by its Contract_Document and Clause (Kebutuhan 20.4). Applying a
  filter recomputes every metric over the matching subset (Kebutuhan 20.5). When
  no Contract_Document matches, ``has_data`` is ``false`` and no numeric metric
  values are returned — the Dashboard states "tidak ada data" (Kebutuhan 20.8).

Authorization (Kebutuhan 20.1, 21.4, 21.5)
------------------------------------------
Viewing the Dashboard is restricted to authenticated Users and gated by
``require_authorization(Action.VIEW_DASHBOARD, ResourceType.DASHBOARD)``. An
unauthenticated request → **401 "autentikasi diperlukan"**; an authenticated
-but-unauthorized request → **403 "otorisasi tidak mencukupi"**. Because the
dependency rejects *before* the handler runs, a denied request never reaches the
service, so no metric is computed or revealed.

Traceability (Kebutuhan 20.7)
-----------------------------
The service derives every value from the analysis records and records the
computation (the active filters + resulting counts) to the append-only
Audit_Log; this endpoint commits that write so the Dashboard read is traceable.
"""

from __future__ import annotations

import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.auth import (
    Action,
    AuthenticatedUser,
    ResourceType,
    require_authorization,
)
from app.db import get_db
from app.models.enums import ReviewStatus
from app.services.dashboard_kpi import (
    DashboardKpi,
    KpiFilters,
    compute_kpi,
)
from app.services.token_usage import summarize_token_usage

router = APIRouter(prefix="/dashboard", tags=["dashboard"])

# Authorization dependency — viewing the Dashboard (Kebutuhan 20.1, 21.4).
_require_dashboard = require_authorization(
    Action.VIEW_DASHBOARD,
    ResourceType.DASHBOARD,
)


# ---------------------------------------------------------------------------
# Response models
# ---------------------------------------------------------------------------


class StatusCountModel(BaseModel):
    """Contract_Document count for one review status (Kebutuhan 20.1)."""

    status: str
    count: int


class RiskDistributionItemModel(BaseModel):
    """Clause count + percentage for one risk flag (Kebutuhan 20.2).

    The three ``percentage`` values across a result sum to exactly 100.0
    (Property 18).
    """

    risk_classification: str
    count: int
    percentage: float


class OpenComplianceIssueModel(BaseModel):
    """An unresolved Red/Yellow issue identified by document + Clause (20.4)."""

    contract_id: str
    contract_name: str
    clause_id: str
    clause_order_index: int
    clause_node_path: str
    risk_classification: str
    finding_id: str


class DashboardKpiResponse(BaseModel):
    """Response for ``GET /dashboard/kpi`` (Kebutuhan 20.1–20.5, 20.8).

    When ``has_data`` is ``false`` no Contract_Document matched the active
    filters: the numeric metric fields are empty / ``null`` and ``message``
    carries the "tidak ada data" statement (Kebutuhan 20.8).
    """

    has_data: bool
    message: str | None = None
    matched_document_count: int = 0
    status_counts: list[StatusCountModel] = Field(default_factory=list)
    risk_distribution: list[RiskDistributionItemModel] = Field(default_factory=list)
    evaluated_clause_count: int = 0
    average_turnaround_hours: float | None = None
    completed_document_count: int = 0
    open_compliance_issues: list[OpenComplianceIssueModel] = Field(
        default_factory=list
    )


#: Statement surfaced when no Contract_Document matches the active filters
#: (Kebutuhan 20.8). The Dashboard shows this instead of numeric metrics.
NO_DATA_MESSAGE = "Tidak ada data untuk ditampilkan."


# ---------------------------------------------------------------------------
# Projection + filter parsing
# ---------------------------------------------------------------------------


def _parse_review_status(value: str | None) -> ReviewStatus | None:
    """Parse the ``review_status`` filter to a :class:`ReviewStatus` or 422."""
    if value is None:
        return None
    try:
        return ReviewStatus(value)
    except ValueError as exc:
        allowed = ", ".join(s.value for s in ReviewStatus)
        # Numeric literal (not a Starlette constant whose name changed across
        # versions) to stay version-agnostic — mirroring app.api.validation.
        raise HTTPException(
            status_code=422,
            detail=f"review_status tidak valid: harus salah satu dari {allowed}.",
        ) from exc


def _kpi_response(kpi: DashboardKpi) -> DashboardKpiResponse:
    """Project the service :class:`DashboardKpi` DTO to its response model.

    When the result has no data the numeric fields are left at their empty
    defaults and ``message`` carries the "tidak ada data" statement so the
    Dashboard never shows numeric values for an empty filter match (20.8).
    """
    if not kpi.has_data:
        return DashboardKpiResponse(has_data=False, message=NO_DATA_MESSAGE)

    return DashboardKpiResponse(
        has_data=True,
        matched_document_count=kpi.matched_document_count,
        status_counts=[
            StatusCountModel(status=s.status.value, count=s.count)
            for s in kpi.status_counts
        ],
        risk_distribution=[
            RiskDistributionItemModel(
                risk_classification=r.risk_classification.value,
                count=r.count,
                percentage=r.percentage,
            )
            for r in kpi.risk_distribution
        ],
        evaluated_clause_count=kpi.evaluated_clause_count,
        average_turnaround_hours=kpi.average_turnaround_hours,
        completed_document_count=kpi.completed_document_count,
        open_compliance_issues=[
            OpenComplianceIssueModel(
                contract_id=str(i.contract_id),
                contract_name=i.contract_name,
                clause_id=str(i.clause_id),
                clause_order_index=i.clause_order_index,
                clause_node_path=i.clause_node_path,
                risk_classification=i.risk_classification.value,
                finding_id=str(i.finding_id),
            )
            for i in kpi.open_compliance_issues
        ],
    )


# ---------------------------------------------------------------------------
# GET /dashboard/kpi — aggregate KPI metrics with filters (Kebutuhan 20)
# ---------------------------------------------------------------------------


@router.get(
    "/kpi",
    response_model=DashboardKpiResponse,
    status_code=status.HTTP_200_OK,
    summary="Compute aggregate Dashboard KPI metrics over the filtered corpus",
)
def get_dashboard_kpi_endpoint(
    date_from: Annotated[
        datetime.datetime | None,
        Query(description="Inclusive lower bound on upload_timestamp (ISO-8601)."),
    ] = None,
    date_to: Annotated[
        datetime.datetime | None,
        Query(description="Inclusive upper bound on upload_timestamp (ISO-8601)."),
    ] = None,
    document_category: Annotated[
        str | None,
        Query(description="Restrict to a single Document_Category."),
    ] = None,
    review_status: Annotated[
        str | None,
        Query(
            description="Restrict to a review status "
            "(Belum Dimulai / Sedang Berjalan / Selesai)."
        ),
    ] = None,
    user: AuthenticatedUser = Depends(_require_dashboard),
    db: Session = Depends(get_db),
) -> DashboardKpiResponse:
    """Compute and return the aggregate Dashboard KPI metrics (Kebutuhan 20).

    Builds the metric set over the Contract_Documents matching the active
    filters — the per-status counts (20.1), the risk distribution with
    percentages summing to 100% (20.2), the average upload→Selesai turnaround in
    hours (20.3), and the open compliance issues identified by document + Clause
    (20.4). Each applied filter recomputes every metric over only the matching
    subset (20.5). When nothing matches, ``has_data`` is ``false`` and no numeric
    values are returned — the Dashboard states "tidak ada data" (20.8). The
    computation is recorded to the Audit_Log for traceability (20.7).

    The authorization dependency guarantees an authorised viewer; an
    unauthenticated request → **401** and an unauthorized one → **403** before
    any metric is computed. An invalid ``review_status`` filter → **422**.
    """
    filters = KpiFilters(
        date_from=date_from,
        date_to=date_to,
        document_category=document_category,
        review_status=_parse_review_status(review_status),
    )

    kpi = compute_kpi(db, filters=filters, user=user, audit=True)
    db.commit()

    return _kpi_response(kpi)


# ---------------------------------------------------------------------------
# GET /dashboard/token-usage — accumulated LLM input/output tokens
# ---------------------------------------------------------------------------


class ModelTokenUsageModel(BaseModel):
    """Token totals for one provider + model."""

    provider: str
    model: str
    input_tokens: int
    output_tokens: int
    call_count: int


class TokenUsageResponse(BaseModel):
    """Response for ``GET /dashboard/token-usage``.

    Counts cover every metered cloud LLM / embedding call since token metering
    was introduced; earlier calls were not recorded.
    """

    input_tokens: int
    output_tokens: int
    total_tokens: int
    call_count: int
    by_model: list[ModelTokenUsageModel] = Field(default_factory=list)


@router.get(
    "/token-usage",
    response_model=TokenUsageResponse,
    status_code=status.HTTP_200_OK,
    summary="Accumulated LLM input and output tokens",
)
def get_token_usage_endpoint(
    date_from: Annotated[
        datetime.datetime | None,
        Query(description="Inclusive lower bound on the call time (ISO-8601)."),
    ] = None,
    date_to: Annotated[
        datetime.datetime | None,
        Query(description="Inclusive upper bound on the call time (ISO-8601)."),
    ] = None,
    user: AuthenticatedUser = Depends(_require_dashboard),
    db: Session = Depends(get_db),
) -> TokenUsageResponse:
    """Return the accumulated input/output tokens of all metered LLM calls.

    Same authorization as the KPI Dashboard (401 / 403 before any query runs).
    """
    _ = user
    summary = summarize_token_usage(db, date_from=date_from, date_to=date_to)
    return TokenUsageResponse(
        input_tokens=summary.input_tokens,
        output_tokens=summary.output_tokens,
        total_tokens=summary.total_tokens,
        call_count=summary.call_count,
        by_model=[
            ModelTokenUsageModel(
                provider=m.provider,
                model=m.model,
                input_tokens=m.input_tokens,
                output_tokens=m.output_tokens,
                call_count=m.call_count,
            )
            for m in summary.by_model
        ],
    )


__all__ = ["router", "NO_DATA_MESSAGE"]
