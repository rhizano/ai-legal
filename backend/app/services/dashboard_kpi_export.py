"""Reporting / Dashboard KPI — report export (Task 25.2, Kebutuhan 20.6).

Implements the export slice of the **Reporting / Dashboard KPI** component
(design.md §17, Kebutuhan 20):

- :func:`export_kpi_report` recomputes the aggregate :class:`DashboardKpi` over
  the Contract_Documents matching the active :class:`KpiFilters` and renders it
  to a ``.pdf`` / ``.csv`` file whose content is *consistent with the active
  filters* (Kebutuhan 20.6). Because the metric set is recomputed from the same
  filters the Dashboard uses (:func:`compute_kpi`), an export carries the same
  review-status breakdown, risk distribution, turnaround and open-compliance
  issues the on-screen Dashboard shows for those filters.

Filter consistency (Kebutuhan 20.6)
-----------------------------------
The export never caches or re-derives metrics independently — it calls the same
:func:`compute_kpi` used by ``GET /dashboard/kpi`` with the active filters, so
the exported figures match the Dashboard view for the same filters. The active
filter snapshot is embedded in the report header (and the CSV preamble) so the
file states which filters produced it.

"Tidak ada data" (Kebutuhan 20.8)
---------------------------------
When no Contract_Document matches the active filters the generated file carries
the "tidak ada data" statement and *no* numeric metric values, mirroring the
Dashboard's empty-state contract rather than rendering zeros.

Formats (Kebutuhan 20.6)
------------------------
- ``csv`` — a single UTF-8 CSV with a filter preamble then one labelled section
  per metric group (status counts, risk distribution, turnaround, open issues).
- ``pdf`` — the same content rendered as a minimal, dependency-free PDF
  (reusing the hand-built single-stream PDF writer the Audit_Report export uses)
  so the export runs without a document-rendering library.

Traceability (Kebutuhan 20.7)
-----------------------------
The export is recorded to the append-only Audit_Log with the active filter
snapshot and the chosen format so each exported report is traceable to the
Dashboard read that produced it.

Environment note
----------------
As with :mod:`app.services.dashboard_kpi`, PostgreSQL is not available in this
environment, so the underlying metrics are read through the injectable
:class:`~app.services.dashboard_kpi.KpiFetcher` seam and the bytes are stored
through the shared object-storage abstraction — the whole recompute → render →
store contract runs offline in tests.
"""

from __future__ import annotations

import csv
import io
import uuid
from dataclasses import dataclass
from enum import StrEnum

from sqlalchemy.orm import Session

from app.auth.authorization import AuthenticatedUser
from app.services.audit_log import Actor, AuditLogEntry, append
from app.services.audit_report import (
    AuditReportContent,
    _render_pdf,  # reuse the dependency-free PDF
)
from app.services.dashboard_kpi import (
    DashboardKpi,
    KpiFetcher,
    KpiFilters,
    _filters_snapshot,
    compute_kpi,
)
from app.services.dashboard_kpi import (
    _actor_for as _kpi_actor_for,
)

#: Component recorded as the Audit_Log actor when no User is attributable.
_ACTOR_COMPONENT = "Dashboard_KPI_Export"

#: Audit event emitted when a KPI report is exported (Kebutuhan 20.6, 20.7, 22).
EVENT_KPI_EXPORTED = "dashboard.kpi_exported"

#: Object-storage bucket/prefix the generated KPI reports are stored in.
_STORAGE_CATEGORY = "kpi-reports"

#: Statement surfaced when no Contract_Document matches the active filters
#: (Kebutuhan 20.8). Kept consistent with the Dashboard endpoint's message so
#: the exported file states the same empty-state as the on-screen Dashboard.
NO_DATA_STATEMENT = "Tidak ada data untuk ditampilkan."

#: The report title rendered on the first line / PDF header.
_REPORT_TITLE = "Laporan KPI Dashboard"

#: Placeholder shown for an unset (open-ended) filter in the report header.
_FILTER_ANY = "(semua)"


class KpiExportFormat(StrEnum):
    """The KPI report export formats a User may request (Kebutuhan 20.6)."""

    PDF = "pdf"
    CSV = "csv"


#: MIME types for the two export formats.
MEDIA_TYPES: dict[KpiExportFormat, str] = {
    KpiExportFormat.PDF: "application/pdf",
    KpiExportFormat.CSV: "text/csv; charset=utf-8",
}


class KpiExportError(RuntimeError):
    """Base error for the Task 25.2 KPI export service."""


class KpiExportGenerationError(KpiExportError):
    """Raised when rendering/storing the KPI report fails (Kebutuhan 20.6).

    The underlying analysis records are read-only, so a failure here leaves the
    corpus unchanged; the caller maps this to an "ekspor tidak selesai" error.
    """

    def __init__(self) -> None:
        super().__init__(
            "Pembuatan laporan KPI tidak selesai; data analisis dipertahankan "
            "tanpa perubahan."
        )


@dataclass(frozen=True, slots=True)
class KpiExportResult:
    """The outcome of a successful KPI report export (Kebutuhan 20.6)."""

    format: KpiExportFormat
    file_ref: str
    filename: str
    size_bytes: int
    audit_entry_id: uuid.UUID
    data: bytes


# ---------------------------------------------------------------------------
# Content assembly — the ordered lines / rows describing the KPI result
# ---------------------------------------------------------------------------


def _filter_lines(filters: KpiFilters) -> list[tuple[str, str]]:
    """Human-readable (label, value) pairs describing the active filters."""
    snapshot = _filters_snapshot(filters)
    return [
        ("Filter: date_from", snapshot["date_from"] or _FILTER_ANY),
        ("Filter: date_to", snapshot["date_to"] or _FILTER_ANY),
        ("Filter: document_category", snapshot["document_category"] or _FILTER_ANY),
        ("Filter: review_status", snapshot["review_status"] or _FILTER_ANY),
    ]


def _kpi_text_lines(kpi: DashboardKpi) -> list[str]:
    """Flatten a :class:`DashboardKpi` to ordered plain-text report lines.

    The header always states the report title and the active filters so the
    file is self-describing (Kebutuhan 20.6). When there is no data the body is
    just the "tidak ada data" statement with no numeric values (Kebutuhan 20.8);
    otherwise each metric group is emitted as a labelled section.
    """
    lines: list[str] = [_REPORT_TITLE, ""]
    for label, value in _filter_lines(kpi.filters):
        lines.append(f"{label}: {value}")
    lines.append("")

    if not kpi.has_data:
        lines.append(NO_DATA_STATEMENT)
        return lines

    lines.extend([f"Dokumen cocok: {kpi.matched_document_count}", ""])

    lines.append("== Status Review ==")
    for item in kpi.status_counts:
        lines.append(f"{item.status.value}: {item.count}")
    lines.append("")

    lines.extend(
        ["== Distribusi Risiko ==", f"Clause dievaluasi: {kpi.evaluated_clause_count}"]
    )
    for item in kpi.risk_distribution:
        lines.append(
            f"{item.risk_classification.value}: {item.count} "
            f"({item.percentage}%)"
        )
    lines.append("")

    lines.append("== Turnaround ==")
    if kpi.average_turnaround_hours is None:
        lines.append("Rata-rata jam upload→Selesai: (tidak ada dokumen selesai)")
    else:
        lines.append(
            f"Rata-rata jam upload→Selesai: {kpi.average_turnaround_hours}"
        )
    lines.extend([f"Dokumen selesai: {kpi.completed_document_count}", ""])

    lines.append("== Isu Kepatuhan Terbuka ==")
    if not kpi.open_compliance_issues:
        lines.append("(tidak ada isu terbuka)")
    else:
        for issue in kpi.open_compliance_issues:
            lines.append(
                f"[{issue.risk_classification.value}] {issue.contract_name} "
                f"— Clause {issue.clause_order_index} ({issue.clause_node_path})"
            )
    return lines


# ---------------------------------------------------------------------------
# Renderers
# ---------------------------------------------------------------------------


def _render_csv(kpi: DashboardKpi) -> bytes:
    """Render the KPI result to a UTF-8 CSV consistent with the active filters.

    Emits a filter preamble then one labelled section per metric group so the
    exported figures mirror the Dashboard view for the same filters
    (Kebutuhan 20.6). An empty match yields the preamble plus the "tidak ada
    data" statement and no numeric rows (Kebutuhan 20.8).
    """
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer)

    writer.writerow(["section", "key", "value", "extra"])
    for label, value in _filter_lines(kpi.filters):
        writer.writerow(["filter", label.removeprefix("Filter: "), value, ""])

    if not kpi.has_data:
        writer.writerow(["status", "has_data", "false", ""])
        writer.writerow(["message", "no_data", NO_DATA_STATEMENT, ""])
        return buffer.getvalue().encode("utf-8")

    writer.writerow(["status", "has_data", "true", ""])
    writer.writerow(
        ["summary", "matched_document_count", kpi.matched_document_count, ""]
    )

    for item in kpi.status_counts:
        writer.writerow(["status_count", item.status.value, item.count, ""])

    writer.writerow(
        ["risk_distribution", "evaluated_clause_count", kpi.evaluated_clause_count, ""]
    )
    for item in kpi.risk_distribution:
        writer.writerow(
            [
                "risk_distribution",
                item.risk_classification.value,
                item.count,
                item.percentage,
            ]
        )

    writer.writerow(
        [
            "turnaround",
            "average_turnaround_hours",
            "" if kpi.average_turnaround_hours is None else kpi.average_turnaround_hours,
            "",
        ]
    )
    writer.writerow(
        ["turnaround", "completed_document_count", kpi.completed_document_count, ""]
    )

    for issue in kpi.open_compliance_issues:
        writer.writerow(
            [
                "open_compliance_issue",
                issue.risk_classification.value,
                issue.contract_name,
                f"clause {issue.clause_order_index} {issue.clause_node_path}",
            ]
        )

    return buffer.getvalue().encode("utf-8")


def _render_pdf_report(kpi: DashboardKpi) -> bytes:
    """Render the KPI result to a minimal PDF consistent with the active filters.

    Reuses the dependency-free single-stream PDF writer the Audit_Report export
    uses by wrapping the KPI text lines in an :class:`AuditReportContent` whose
    executive summary carries the whole flattened report. This keeps a single
    PDF code path across the two exporters (Kebutuhan 20.6).
    """
    lines = _kpi_text_lines(kpi)
    # The PDF writer draws the advisory_notice first then the title + sections.
    # Put the whole report in executive_summary and keep the other sections
    # empty so only the KPI content is rendered (header is supplied via title).
    content = AuditReportContent(
        contract_id=uuid.UUID(int=0),
        title=_REPORT_TITLE,
        advisory_notice=lines[0] if lines else _REPORT_TITLE,
        executive_summary=lines[1:],
    )
    return _render_pdf(content)


def render_kpi_report(kpi: DashboardKpi, fmt: KpiExportFormat) -> bytes:
    """Render a :class:`DashboardKpi` to bytes in the requested format (20.6)."""
    if fmt is KpiExportFormat.CSV:
        return _render_csv(kpi)
    if fmt is KpiExportFormat.PDF:
        return _render_pdf_report(kpi)
    raise ValueError(f"Format laporan KPI tidak didukung: {fmt!r}")


# ---------------------------------------------------------------------------
# Export orchestration
# ---------------------------------------------------------------------------


def export_kpi_report(
    session: Session | None,
    *,
    export_format: KpiExportFormat,
    filters: KpiFilters | None = None,
    fetcher: KpiFetcher | None = None,
    user: AuthenticatedUser | None = None,
    storage=None,
    audit: bool = True,
) -> KpiExportResult:
    """Export the aggregate KPI report in the chosen format (Kebutuhan 20.6).

    Recomputes the metric set over the Contract_Documents matching the active
    ``filters`` with the same :func:`compute_kpi` the Dashboard uses, so the
    exported content is consistent with the active filters (Kebutuhan 20.6). The
    result is rendered to ``.pdf`` / ``.csv`` bytes, stored via the shared
    object-storage abstraction and returned alongside the generated bytes.

    When no Contract_Document matches the filters the file carries the "tidak ada
    data" statement with no numeric values (Kebutuhan 20.8).

    The export is recorded to the append-only Audit_Log with the active filter
    snapshot and the chosen format for traceability (Kebutuhan 20.7); the caller
    owns the commit boundary. ``fetcher`` / ``storage`` are injectable so the
    service runs offline in tests.
    """
    from app.services.object_storage import get_object_storage

    filters = filters or KpiFilters.empty()

    # Recompute the metrics from the active filters — the same read path the
    # Dashboard uses — so the export is consistent with the filters. The metric
    # computation records its own traceability audit entry (Kebutuhan 20.7);
    # suppress it here only when the whole export is unaudited (tests).
    kpi = compute_kpi(
        session,
        filters=filters,
        fetcher=fetcher,
        user=user,
        audit=audit,
    )

    active_storage = storage or get_object_storage()
    filename = f"kpi-report.{export_format.value}"

    try:
        data = render_kpi_report(kpi, export_format)
        file_ref = active_storage.put(
            data=data, filename=filename, category=_STORAGE_CATEGORY
        )
    except Exception as exc:  # noqa: BLE001 — any render/store failure → 20.6
        raise KpiExportGenerationError() from exc

    audit_entry_id = uuid.UUID(int=0)
    if audit and session is not None:
        actor = _export_actor_for(user)
        result = append(
            session,
            AuditLogEntry(
                event_type=EVENT_KPI_EXPORTED,
                actor=actor,
                resource_ref="dashboard:kpi",
                new_value={
                    "format": export_format.value,
                    "file_ref": file_ref,
                    "filters": _filters_snapshot(filters),
                    "has_data": kpi.has_data,
                    "matched_document_count": kpi.matched_document_count,
                },
            ),
        )
        audit_entry_id = result["entry_id"]

    return KpiExportResult(
        format=export_format,
        file_ref=file_ref,
        filename=filename,
        size_bytes=len(data),
        audit_entry_id=audit_entry_id,
        data=data,
    )


def _export_actor_for(user: AuthenticatedUser | None) -> Actor:
    """Build the Audit_Log :class:`Actor` for the export (Kebutuhan 20.7).

    Reuses the KPI service's actor resolution then rebrands the component to the
    export component so the export entry is distinguishable from the compute
    entry while keeping the same user/role attribution.
    """
    base = _kpi_actor_for(user)
    return Actor(user_id=base.user_id, role=base.role, component=_ACTOR_COMPONENT)


__all__ = [
    "EVENT_KPI_EXPORTED",
    "MEDIA_TYPES",
    "NO_DATA_STATEMENT",
    "KpiExportError",
    "KpiExportFormat",
    "KpiExportGenerationError",
    "KpiExportResult",
    "export_kpi_report",
    "render_kpi_report",
]
