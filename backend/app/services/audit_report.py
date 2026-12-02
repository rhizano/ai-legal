"""Audit_Report Export — per-document exportable review report (Task 24.1).

Implements the **Audit_Report Export** half of design.md §17 (Kebutuhan 19, 23):
generate a per-Contract_Document ``.pdf`` / ``.docx`` Audit_Report that
summarises the review results.

Public surface
--------------
- :func:`generate_audit_report` — generate the Audit_Report for a *reviewed*
  Contract_Document in the requested format and store it via the object-storage
  abstraction, returning the stored ``file_ref`` plus the format, size and
  filename (Kebutuhan 19.1). The export is audited to the append-only Audit_Log.
- :func:`build_report_content` — assemble the transport-neutral
  :class:`AuditReportContent` (Risk Matrix, Executive Summary, the complete
  Redline set, the legal-reference list, and the first-page advisory notice)
  from the Approval Summary (Kebutuhan 19.4, 19.5, 19.6, 23.3).
- :class:`ReportRenderer` / :class:`StdlibReportRenderer` — the renderer seam
  that turns :class:`AuditReportContent` into ``.pdf`` / ``.docx`` bytes. The
  default is dependency-free (hand-built minimal PDF, stdlib-``zipfile`` DOCX)
  so the export runs without provisioning a document-rendering library; a
  richer renderer can be swapped in later without touching callers.

What the Audit_Report contains (Kebutuhan 19.4–19.6, 23.3)
----------------------------------------------------------
- **First page** carries the advisory notice stating the results are advisory
  and not a formal legal decision (Kebutuhan 23.3).
- **Executive Summary** — the per-flag Clause counts and the headline numbers
  (Kebutuhan 19.4).
- **Risk Matrix** — every evaluated Clause with its Risk_Classification and, for
  the flagged ones, the Clause reference (Kebutuhan 19.4).
- **Redline set** — the complete set of proposed Redlines, original beside
  proposed phrasing (Kebutuhan 19.4).
- **Legal references** — for every risk item, the exact Citation (jenis + nomor
  + tahun + Pasal, plus Ayat when present) identifying the regulation, article
  and — where applicable — clause (Kebutuhan 19.5); a finding with no applicable
  legal basis states that no legal basis was found instead of a Citation
  (Kebutuhan 19.6).

Review-complete gate (Kebutuhan 19.2)
-------------------------------------
Export is only allowed for a Contract_Document whose review is *complete* —
every Finding validated — signalled by ``validation_status == penuh``
(:class:`~app.models.enums.DocumentValidationStatus`, computed by the Validation
Workflow, Kebutuhan 18.6). A request to export a document that has not completed
review is rejected with :class:`ReviewNotCompleteError` (→ **409**) and **no
file is produced** (Kebutuhan 19.2).

Generation-failure contract (Kebutuhan 19.3)
--------------------------------------------
Building the report content and rendering/storing the bytes do not mutate the
Contract_Document or its analysis results — the report is derived read-only. If
rendering or storage fails after a valid request, the failure surfaces as
:class:`AuditReportGenerationError` (→ **500** "ekspor tidak selesai") and the
reviewed Contract_Document and its analysis results are preserved unchanged
(Kebutuhan 19.3). The export is audited only after the file is stored, so a
failed generation leaves no "exported" audit entry either.

Environment note
----------------
PostgreSQL is not available in this environment and the ORM models use
PostgreSQL-specific column types, so the Contract_Document is read through the
same injectable :class:`~app.services.approval_summary.ContractFetcher` seam the
Approval Summary uses (defaulting to ``session.get``), the Approval Summary is
built through an injectable callable, the bytes are stored through the shared
object-storage abstraction, and the export is recorded through the shared
append-only Audit_Log — mirroring the fake-session style used across the other
services.
"""

from __future__ import annotations

import io
import logging
import re
import uuid
import zipfile
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Protocol

from sqlalchemy.orm import Session

_logger = logging.getLogger(__name__)

from app.auth.authorization import AuthenticatedUser
from app.models.contract_document import ContractDocument
from app.models.enums import DocumentValidationStatus, UserRole
from app.services.approval_summary import (
    ADVISORY_NOTICE,
    ApprovalSummary,
    ContractFetcher,
    ContractNotFoundError,
    SessionContractFetcher,
    build_approval_summary,
)
from app.services.audit_log import Actor, AuditLogEntry, append
from app.services.object_storage import ObjectStorage, get_object_storage

#: Component recorded as the Audit_Log actor when no User is attributable.
_ACTOR_COMPONENT = "Audit_Report_Export"

#: Audit event emitted when an Audit_Report is exported (Kebutuhan 22, 19.1).
EVENT_AUDIT_REPORT_EXPORTED = "contract.audit_report_exported"

#: Object-storage bucket/prefix the generated Audit_Report bytes are stored in.
_STORAGE_CATEGORY = "audit-reports"

#: The statement used when a risk item has no applicable legal basis instead of
#: an exact Citation (Kebutuhan 19.6).
NO_LEGAL_BASIS_STATEMENT = "Tidak ditemukan dasar hukum terkait."

#: Re-exported so callers/tests can assert the first-page advisory notice text
#: without reaching into the Approval Summary module (Kebutuhan 23.3).
FIRST_PAGE_ADVISORY_NOTICE = ADVISORY_NOTICE


# ---------------------------------------------------------------------------
# Export format
# ---------------------------------------------------------------------------


class ExportFormat(StrEnum):
    """The Audit_Report export formats a User may request (Kebutuhan 19.1)."""

    PDF = "pdf"
    DOCX = "docx"
    HTML = "html"


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class AuditReportError(RuntimeError):
    """Base error for the Task 24.1 Audit_Report export service."""


class ReviewNotCompleteError(AuditReportError):
    """Raised when the Contract_Document has not completed review (Kebutuhan 19.2).

    The export is rejected and no file is produced; the caller maps this to an
    error indication stating the review is not yet complete.
    """

    def __init__(self, contract_id: uuid.UUID, validation_status: str) -> None:
        self.contract_id = contract_id
        self.validation_status = validation_status
        super().__init__(
            f"Contract_Document {contract_id} belum menyelesaikan review "
            f"(validation_status={validation_status!r}); ekspor ditolak tanpa "
            "menghasilkan file."
        )


class AuditReportGenerationError(AuditReportError):
    """Raised when rendering/storing the Audit_Report fails (Kebutuhan 19.3).

    The reviewed Contract_Document and its analysis results are preserved
    unchanged; the caller maps this to an "ekspor tidak selesai" error.
    """

    def __init__(self, contract_id: uuid.UUID) -> None:
        self.contract_id = contract_id
        super().__init__(
            f"Pembuatan Audit_Report untuk Contract_Document {contract_id} tidak "
            "selesai; dokumen dan hasil analisis dipertahankan tanpa perubahan."
        )


# ---------------------------------------------------------------------------
# Transport-neutral report content DTOs
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class RiskMatrixRow:
    """One row of the Risk Matrix — an evaluated Clause and its risk (19.4)."""

    order_index: int
    clause_type: str
    node_path: str
    risk_classification: str


@dataclass(frozen=True, slots=True)
class LegalReference:
    """A legal reference for a risk item (Kebutuhan 19.5, 19.6).

    When ``no_legal_basis`` is True the item found no applicable legal basis and
    ``citation_text`` is the "no legal basis" statement; otherwise
    ``citation_text`` is the exact Citation identifying the regulation, article
    and (where applicable) clause.
    """

    order_index: int
    clause_type: str
    risk_classification: str
    citation_text: str
    no_legal_basis: bool = False


@dataclass(frozen=True, slots=True)
class RedlineEntry:
    """One Redline in the complete Redline set (Kebutuhan 19.4)."""

    order_index: int
    original_text: str
    proposed_text: str
    no_legal_basis: bool = False


@dataclass(frozen=True, slots=True)
class AuditReportContent:
    """The transport-neutral content of an Audit_Report (Kebutuhan 19.4–19.6, 23.3).

    - ``advisory_notice`` — the first-page advisory notice (Kebutuhan 23.3).
    - ``executive_summary`` — human-readable headline lines (Kebutuhan 19.4).
    - ``risk_matrix`` — every evaluated Clause with its Risk_Classification
      (Kebutuhan 19.4).
    - ``redlines`` — the complete set of proposed Redlines, or
      ``redlines_statement`` when there are none (Kebutuhan 19.4).
    - ``legal_references`` — exact Citations per risk item, or the "no legal
      basis" statement (Kebutuhan 19.5, 19.6).
    - ``flag_counts`` — the Red/Yellow/Green/total counts (Kebutuhan 19.4).
    """

    contract_id: uuid.UUID
    title: str
    advisory_notice: str
    executive_summary: list[str] = field(default_factory=list)
    risk_matrix: list[RiskMatrixRow] = field(default_factory=list)
    redlines: list[RedlineEntry] = field(default_factory=list)
    redlines_statement: str | None = None
    legal_references: list[LegalReference] = field(default_factory=list)
    flag_counts: tuple[int, int, int, int] = (0, 0, 0, 0)


@dataclass(frozen=True, slots=True)
class AuditReportResult:
    """The outcome of a successful export (Kebutuhan 19.1)."""

    contract_id: uuid.UUID
    format: ExportFormat
    file_ref: str
    filename: str
    size_bytes: int
    audit_entry_id: uuid.UUID


# ---------------------------------------------------------------------------
# Renderer seam (dependency-free default)
# ---------------------------------------------------------------------------


class ReportRenderer(Protocol):
    """Renders :class:`AuditReportContent` to bytes in a given format."""

    def render(self, content: AuditReportContent, fmt: ExportFormat) -> bytes: ...


def _content_lines(content: AuditReportContent) -> list[str]:
    """Flatten the report content to an ordered list of plain-text lines.

    The advisory notice is emitted first so it lands on the first page of the
    rendered document (Kebutuhan 23.3). The sections then follow in a stable
    order: Executive Summary, Risk Matrix, Redline set, Legal references.
    """
    red, yellow, green, total = content.flag_counts
    lines: list[str] = []

    # First-page advisory notice (Kebutuhan 23.3).
    lines.append(content.advisory_notice)
    lines.append("")
    lines.append(content.title)
    lines.append(f"Contract_Document: {content.contract_id}")
    lines.append("")

    # Executive Summary (Kebutuhan 19.4).
    lines.append("== Executive Summary ==")
    lines.extend(content.executive_summary)
    lines.append("")

    # Risk Matrix (Kebutuhan 19.4).
    lines.append("== Risk Matrix ==")
    lines.append(
        f"Red_Flag: {red} | Yellow_Flag: {yellow} | Green_Flag: {green} | "
        f"Total: {total}"
    )
    for row in content.risk_matrix:
        lines.append(
            f"[{row.order_index}] {row.clause_type} ({row.node_path}): "
            f"{row.risk_classification}"
        )
    lines.append("")

    # Complete Redline set (Kebutuhan 19.4).
    lines.append("== Redline ==")
    if content.redlines:
        for rl in content.redlines:
            lines.append(f"[{rl.order_index}] Asli: {rl.original_text}")
            lines.append(f"[{rl.order_index}] Usulan: {rl.proposed_text}")
    else:
        lines.append(content.redlines_statement or "")
    lines.append("")

    # Legal references (Kebutuhan 19.5, 19.6).
    lines.append("== Referensi Hukum ==")
    for ref in content.legal_references:
        lines.append(
            f"[{ref.order_index}] {ref.clause_type} "
            f"({ref.risk_classification}): {ref.citation_text}"
        )

    return lines


def _render_pdf(content: AuditReportContent) -> bytes:
    """Render a professional PDF using ReportLab (works on Windows without GObject).

    Creates a PDF directly from the report content using ReportLab, which doesn't
    require external system dependencies like GObject. The output preserves
    professional styling and typography. The advisory notice is prominently
    displayed on the first page (Kebutuhan 23.3).
    """
    try:
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
        from reportlab.lib.units import mm, inch
        from reportlab.platypus import (
            SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, PageBreak
        )
        from reportlab.lib import colors
        from reportlab.lib.enums import TA_LEFT, TA_CENTER
    except ImportError as exc:
        raise ImportError(
            "ReportLab is required for PDF export. "
            "Install it with: pip install reportlab"
        ) from exc

    try:
        buffer = io.BytesIO()
        doc = SimpleDocTemplate(
            buffer, pagesize=A4, topMargin=15*mm, bottomMargin=15*mm
        )
        
        styles = getSampleStyleSheet()
        
        # Custom styles
        title_style = ParagraphStyle(
            'CustomTitle',
            parent=styles['Heading1'],
            fontSize=24,
            textColor=colors.HexColor('#1b5e3b'),
            spaceAfter=12,
            alignment=TA_LEFT,
        )
        
        heading_style = ParagraphStyle(
            'CustomHeading',
            parent=styles['Heading2'],
            fontSize=14,
            textColor=colors.HexColor('#1b5e3b'),
            spaceAfter=8,
            spaceBefore=8,
        )
        
        body_style = ParagraphStyle(
            'CustomBody',
            parent=styles['BodyText'],
            fontSize=10,
            alignment=TA_LEFT,
            spaceAfter=6,
        )
        
        red, yellow, green, total = content.flag_counts
        story = []
        
        # Advisory notice
        advisory = Paragraph(
            f"<b>Advisory Notice</b><br/>{_escape_html(content.advisory_notice)}",
            body_style
        )
        story.append(advisory)
        story.append(Spacer(1, 0.2*inch))
        
        # Title
        story.append(Paragraph(content.title, title_style))
        story.append(Paragraph(
            f"Contract ID: {content.contract_id}", styles['Normal']
        ))
        story.append(Spacer(1, 0.1*inch))
        
        # Risk Summary
        story.append(Paragraph("Risk Summary", heading_style))
        summary_data = [
            ["Red Flag", "Yellow Flag", "Green Flag", "Total"],
            [str(red), str(yellow), str(green), str(total)]
        ]
        summary_table = Table(summary_data)
        summary_table.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#1b5e3b')),
            ('TEXTCOLOR', (0, 0), (-1, 0), colors.whitesmoke),
            ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
            ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
            ('FONTSIZE', (0, 0), (-1, 0), 11),
            ('BOTTOMPADDING', (0, 0), (-1, 0), 8),
            ('BACKGROUND', (0, 1), (-1, 1), colors.beige),
            ('GRID', (0, 0), (-1, -1), 1, colors.grey),
        ]))
        story.append(summary_table)
        story.append(Spacer(1, 0.15*inch))
        
        # Executive Summary
        story.append(Paragraph("Executive Summary", heading_style))
        for item in content.executive_summary:
            story.append(Paragraph(f"• {_escape_html(item)}", body_style))
        story.append(Spacer(1, 0.15*inch))
        
        # Risk Matrix
        story.append(Paragraph("Risk Matrix", heading_style))
        if content.risk_matrix:
            matrix_data = [
                ["#", "Clause Type", "Node Path", "Risk Classification"]
            ]
            for row in content.risk_matrix:
                matrix_data.append([
                    str(row.order_index),
                    _escape_html(row.clause_type),
                    _escape_html(row.node_path),
                    _escape_html(row.risk_classification),
                ])
            risk_table = Table(
                matrix_data, 
                colWidths=[0.3*inch, 1.2*inch, 2.5*inch, 1.5*inch]
            )
            risk_table.setStyle(TableStyle([
                ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#1b5e3b')),
                ('TEXTCOLOR', (0, 0), (-1, 0), colors.whitesmoke),
                ('ALIGN', (0, 0), (-1, -1), 'LEFT'),
                ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
                ('FONTSIZE', (0, 0), (-1, 0), 9),
                ('FONTSIZE', (0, 1), (-1, -1), 8),
                ('BOTTOMPADDING', (0, 0), (-1, 0), 6),
                ('ROWBACKGROUNDS', (0, 1), (-1, -1), 
                 [colors.white, colors.HexColor('#f9fafb')]),
                ('GRID', (0, 0), (-1, -1), 0.5, colors.grey),
                ('VALIGN', (0, 0), (-1, -1), 'TOP'),
            ]))
            story.append(risk_table)
        story.append(Spacer(1, 0.15*inch))
        
        # Redlines
        story.append(Paragraph("Redlines", heading_style))
        if content.redlines:
            for rl in content.redlines:
                story.append(Paragraph(
                    f"<b>Redline #{rl.order_index}</b>", styles['Normal']
                ))
                story.append(Paragraph(
                    f"<b>Original:</b><br/>{_escape_html(rl.original_text)}", 
                    body_style
                ))
                story.append(Paragraph(
                    f"<b>Proposed:</b><br/>{_escape_html(rl.proposed_text)}", 
                    body_style
                ))
                story.append(Spacer(1, 0.1*inch))
        else:
            statement = content.redlines_statement or "No redlines proposed."
            story.append(Paragraph(_escape_html(statement), body_style))
        
        story.append(Spacer(1, 0.15*inch))
        
        # Legal References
        story.append(Paragraph("Legal References", heading_style))
        if content.legal_references:
            for ref in content.legal_references:
                ref_text = (
                    f"[{ref.order_index}] {_escape_html(ref.clause_type)} "
                    f"({_escape_html(ref.risk_classification)}): "
                    f"{_escape_html(ref.citation_text)}"
                )
                story.append(Paragraph(ref_text, body_style))
        else:
            story.append(Paragraph("No legal references found.", body_style))
        
        # Build the PDF
        doc.build(story)
        return buffer.getvalue()
    
    except Exception as exc:
        _logger.exception("ReportLab PDF rendering failed")
        raise RuntimeError(
            f"PDF rendering failed: {type(exc).__name__}: {exc}"
        ) from exc


def _escape_xml(text: str) -> str:
    """Escape a string for inclusion in DOCX WordprocessingML XML."""
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def _escape_html(text: str) -> str:
    """Escape a string for safe inclusion in HTML."""
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
        .replace("'", "&#39;")
    )


def _get_risk_color(risk_classification: str) -> str:
    """Get the hex color for a risk classification."""
    risk_lower = risk_classification.lower()
    if "red" in risk_lower:
        return "#E74C3C"
    elif "yellow" in risk_lower:
        return "#F39C12"
    elif "green" in risk_lower:
        return "#27AE60"
    return "#95A5A6"


def _render_html(content: AuditReportContent) -> bytes:
    """Render a professional styled HTML document of the audit report.

    Creates a single-page HTML with embedded CSS styling based on the frontend
    design. Includes the advisory notice prominently on the first page, followed
    by executive summary, risk matrix, redlines, and legal references sections.
    """
    red, yellow, green, total = content.flag_counts

    html_parts = [
        '<!DOCTYPE html>',
        '<html lang="id">',
        '<head>',
        '<meta charset="UTF-8">',
        '<meta name="viewport" content="width=device-width, initial-scale=1.0">',
        f'<title>Audit Report - {_escape_html(content.title)}</title>',
        '<style>',
        """
            * {
                margin: 0;
                padding: 0;
                box-sizing: border-box;
            }
            body {
                font-family: "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
                line-height: 1.6;
                color: #1e293b;
                background-color: #f5f7fa;
                padding: 2rem;
            }
            .page {
                background-color: #ffffff;
                max-width: 900px;
                margin: 0 auto;
                padding: 2rem;
                box-shadow: 0 1px 3px rgba(0,0,0,0.1);
            }
            /* Advisory Banner */
            .advisory-banner {
                background-color: #fff8e1;
                border-left: 4px solid #f0ad4e;
                padding: 1rem 1.5rem;
                margin-bottom: 2rem;
                border-radius: 4px;
            }
            .advisory-banner strong {
                display: block;
                color: #664d03;
                margin-bottom: 0.5rem;
                font-size: 0.95rem;
            }
            .advisory-banner p {
                color: #664d03;
                font-size: 0.9rem;
                line-height: 1.5;
            }
            /* Headers */
            .page-title {
                font-size: 1.8rem;
                font-weight: 700;
                color: #1b5e3b;
                margin-bottom: 0.5rem;
            }
            .document-info {
                font-size: 0.85rem;
                color: #64748b;
                margin-bottom: 1.5rem;
                padding-bottom: 1rem;
                border-bottom: 1px solid #e2e8f0;
            }
            .section-title {
                font-size: 1.3rem;
                font-weight: 600;
                color: #1b5e3b;
                margin-top: 2rem;
                margin-bottom: 1rem;
                padding-bottom: 0.75rem;
                border-bottom: 2px solid #1b5e3b;
            }
            /* Executive Summary */
            .executive-summary {
                background-color: #eff3f8;
                padding: 1.5rem;
                border-radius: 6px;
                margin-bottom: 1.5rem;
            }
            .summary-item {
                font-size: 0.95rem;
                margin-bottom: 0.75rem;
                color: #334155;
            }
            /* Risk Matrix */
            .risk-matrix {
                width: 100%;
                margin-bottom: 2rem;
            }
            .risk-matrix table {
                width: 100%;
                border-collapse: collapse;
                font-size: 0.9rem;
            }
            .risk-matrix th {
                background-color: #1b5e3b;
                color: #ffffff;
                padding: 0.75rem;
                text-align: left;
                font-weight: 600;
                border-bottom: 2px solid #0f3d28;
            }
            .risk-matrix td {
                padding: 0.75rem;
                border-bottom: 1px solid #e2e8f0;
            }
            .risk-matrix tr:nth-child(even) {
                background-color: #f9fafb;
            }
            .risk-badge {
                display: inline-block;
                padding: 0.35rem 0.75rem;
                border-radius: 4px;
                font-size: 0.8rem;
                font-weight: 600;
                color: #ffffff;
                min-width: 90px;
                text-align: center;
            }
            .risk-badge.red {
                background-color: #E74C3C;
            }
            .risk-badge.yellow {
                background-color: #F39C12;
            }
            .risk-badge.green {
                background-color: #27AE60;
            }
            /* Risk Summary Stats */
            .risk-summary {
                display: grid;
                grid-template-columns: repeat(4, 1fr);
                gap: 1rem;
                margin-bottom: 1.5rem;
                background-color: #eff3f8;
                padding: 1.5rem;
                border-radius: 6px;
            }
            .risk-stat {
                text-align: center;
            }
            .risk-stat-value {
                font-size: 2rem;
                font-weight: 700;
                margin-bottom: 0.25rem;
            }
            .risk-stat-label {
                font-size: 0.85rem;
                color: #64748b;
            }
            .risk-stat-value.red { color: #E74C3C; }
            .risk-stat-value.yellow { color: #F39C12; }
            .risk-stat-value.green { color: #27AE60; }
            .risk-stat-value.total { color: #1b5e3b; }
            /* Redlines */
            .redline-container {
                margin-bottom: 1.5rem;
                border: 1px solid #e2e8f0;
                border-radius: 6px;
                overflow: hidden;
            }
            .redline-header {
                background-color: #f1f5f9;
                padding: 0.75rem 1rem;
                font-weight: 600;
                font-size: 0.9rem;
                color: #334155;
                border-bottom: 1px solid #e2e8f0;
            }
            .redline-content {
                display: grid;
                grid-template-columns: 1fr 1fr;
                gap: 0;
            }
            .redline-side {
                padding: 1rem;
                border-right: 1px solid #e2e8f0;
                font-size: 0.9rem;
            }
            .redline-side:last-child {
                border-right: none;
            }
            .redline-label {
                font-weight: 600;
                font-size: 0.8rem;
                color: #64748b;
                text-transform: uppercase;
                margin-bottom: 0.5rem;
            }
            .redline-text {
                background-color: #f9fafb;
                padding: 0.75rem;
                border-radius: 4px;
                font-family: "Monaco", "Menlo", "Ubuntu Mono", monospace;
                white-space: pre-wrap;
                word-wrap: break-word;
                line-height: 1.5;
            }
            .redline-original {
                background-color: #f3f4f6;
            }
            .redline-proposed {
                background-color: #f0fdf4;
            }
            .deletion {
                background-color: #fee2e2;
                text-decoration: line-through;
                color: #991b1b;
                opacity: 0.8;
            }
            .addition {
                background-color: #dcfce7;
                color: #166534;
                font-weight: 500;
            }
            /* No Redlines Message */
            .no-content-message {
                background-color: #f0fdf4;
                border-left: 4px solid #27AE60;
                padding: 1rem 1.5rem;
                margin-bottom: 1rem;
                border-radius: 4px;
                color: #27AE60;
            }
            /* Legal References */
            .legal-reference {
                margin-bottom: 1rem;
                padding: 0.75rem 1rem;
                background-color: #f9fafb;
                border-left: 3px solid #1b5e3b;
                border-radius: 4px;
            }
            .reference-header {
                font-weight: 600;
                font-size: 0.9rem;
                margin-bottom: 0.25rem;
                color: #1e293b;
            }
            .reference-text {
                font-size: 0.85rem;
                color: #475569;
                font-family: "Monaco", "Menlo", "Ubuntu Mono", monospace;
            }
            .reference-no-basis {
                color: #7c3aed;
                font-weight: 500;
            }
            /* Responsive */
            @media (max-width: 768px) {
                .page {
                    padding: 1rem;
                }
                .risk-summary {
                    grid-template-columns: repeat(2, 1fr);
                }
                .redline-content {
                    grid-template-columns: 1fr;
                }
                .redline-side {
                    border-right: none;
                    border-bottom: 1px solid #e2e8f0;
                }
            }
            /* Print styles */
            @media print {
                body {
                    background-color: #ffffff;
                    padding: 0;
                }
                .page {
                    box-shadow: none;
                    page-break-after: always;
                }
            }
        """,
        "</style>",
        "</head>",
        "<body>",
        "<div class='page'>",
    ]

    # Advisory Banner
    html_parts.extend([
        '<div class="advisory-banner">',
        '<strong>Advisory Notice</strong>',
        f'<p>{_escape_html(content.advisory_notice)}</p>',
        '</div>',
    ])

    # Page Header
    html_parts.extend([
        f'<h1 class="page-title">{_escape_html(content.title)}</h1>',
        f'<div class="document-info">Contract ID: <code>{content.contract_id}</code></div>',
    ])

    # Risk Summary Stats
    html_parts.append('<div class="risk-summary">')
    html_parts.append(f'<div class="risk-stat"><div class="risk-stat-value red">{red}</div><div class="risk-stat-label">Red Flag</div></div>')
    html_parts.append(f'<div class="risk-stat"><div class="risk-stat-value yellow">{yellow}</div><div class="risk-stat-label">Yellow Flag</div></div>')
    html_parts.append(f'<div class="risk-stat"><div class="risk-stat-value green">{green}</div><div class="risk-stat-label">Green Flag</div></div>')
    html_parts.append(f'<div class="risk-stat"><div class="risk-stat-value total">{total}</div><div class="risk-stat-label">Total Clauses</div></div>')
    html_parts.append('</div>')

    # Executive Summary
    html_parts.append('<h2 class="section-title">Executive Summary</h2>')
    html_parts.append('<div class="executive-summary">')
    for item in content.executive_summary:
        html_parts.append(f'<div class="summary-item">• {_escape_html(item)}</div>')
    html_parts.append('</div>')

    # Risk Matrix
    html_parts.append('<h2 class="section-title">Risk Matrix</h2>')
    html_parts.append('<div class="risk-matrix">')
    html_parts.append('<table>')
    html_parts.append('<thead><tr><th>#</th><th>Clause Type</th><th>Node Path</th><th>Risk Classification</th></tr></thead>')
    html_parts.append('<tbody>')
    for row in content.risk_matrix:
        risk_lower = row.risk_classification.lower()
        risk_class_key = "red" if "red" in risk_lower else ("yellow" if "yellow" in risk_lower else "green")
        html_parts.append(f'<tr><td>{row.order_index}</td>')
        html_parts.append(f'<td>{_escape_html(row.clause_type)}</td>')
        html_parts.append(f'<td><code>{_escape_html(row.node_path)}</code></td>')
        html_parts.append(f'<td><span class="risk-badge {risk_class_key}">{_escape_html(row.risk_classification)}</span></td>')
        html_parts.append('</tr>')
    html_parts.append('</tbody>')
    html_parts.append('</table>')
    html_parts.append('</div>')

    # Redlines
    html_parts.append('<h2 class="section-title">Redlines</h2>')
    if content.redlines:
        for rl in content.redlines:
            html_parts.append('<div class="redline-container">')
            html_parts.append(f'<div class="redline-header">Redline #{rl.order_index}</div>')
            html_parts.append('<div class="redline-content">')
            
            # Original text
            html_parts.append('<div class="redline-side">')
            html_parts.append('<div class="redline-label">Original</div>')
            html_parts.append(f'<div class="redline-text redline-original">{_escape_html(rl.original_text)}</div>')
            html_parts.append('</div>')
            
            # Proposed text
            html_parts.append('<div class="redline-side">')
            html_parts.append('<div class="redline-label">Proposed</div>')
            html_parts.append(f'<div class="redline-text redline-proposed">{_escape_html(rl.proposed_text)}</div>')
            html_parts.append('</div>')
            
            html_parts.append('</div>')
            html_parts.append('</div>')
    else:
        html_parts.append(f'<div class="no-content-message">{_escape_html(content.redlines_statement or "No redlines proposed.")}</div>')

    # Legal References
    html_parts.append('<h2 class="section-title">Legal References</h2>')
    if content.legal_references:
        for ref in content.legal_references:
            html_parts.append('<div class="legal-reference">')
            html_parts.append(f'<div class="reference-header">[{ref.order_index}] {_escape_html(ref.clause_type)} - {_escape_html(ref.risk_classification)}</div>')
            if ref.no_legal_basis:
                html_parts.append(f'<div class="reference-text reference-no-basis">{_escape_html(ref.citation_text)}</div>')
            else:
                html_parts.append(f'<div class="reference-text">{_escape_html(ref.citation_text)}</div>')
            html_parts.append('</div>')
    else:
        html_parts.append('<p class="no-content-message">No legal references found.</p>')

    # Footer
    html_parts.extend([
        "</div>",
        "</body>",
        "</html>",
    ])

    return "\n".join(html_parts).encode("utf-8")


def _render_docx_paragraphs(lines: list[str]) -> bytes:
    """Render a minimal, valid ``.docx`` from a list of paragraph strings.

    A DOCX is a ZIP of XML parts. This writes the three parts a reader needs —
    ``[Content_Types].xml``, ``_rels/.rels`` and ``word/document.xml`` — with one
    paragraph per line, using only :mod:`zipfile` from the stdlib so the output
    is dependency-free. Shared by the Audit_Report and the revised-document
    export so both produce identical, reader-safe DOCX bytes.
    """
    paragraphs = "".join(
        f"<w:p><w:r><w:t xml:space=\"preserve\">{_escape_xml(line)}</w:t>"
        f"</w:r></w:p>"
        for line in lines
    )
    document_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/'
        '2006/main"><w:body>'
        f"{paragraphs}"
        "</w:body></w:document>"
    )
    content_types_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/'
        'content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-'
        'package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/word/document.xml" ContentType="application/vnd.'
        'openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        "</Types>"
    )
    rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/'
        'relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/'
        'officeDocument/2006/relationships/officeDocument" Target="word/'
        'document.xml"/>'
        "</Relationships>"
    )

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types_xml)
        zf.writestr("_rels/.rels", rels_xml)
        zf.writestr("word/document.xml", document_xml)
    return buffer.getvalue()


def _render_docx(content: AuditReportContent) -> bytes:
    """Render a minimal, valid ``.docx`` (Office Open XML) of the report lines.

    Delegates to :func:`_render_docx_paragraphs`. The advisory notice is the
    first paragraph so it appears on the first page (Kebutuhan 23.3).
    """
    return _render_docx_paragraphs(_content_lines(content))


class StdlibReportRenderer:
    """Default dependency-free :class:`ReportRenderer` (PDF + DOCX + HTML via stdlib)."""

    def render(self, content: AuditReportContent, fmt: ExportFormat) -> bytes:
        if fmt is ExportFormat.PDF:
            return _render_pdf(content)
        if fmt is ExportFormat.DOCX:
            return _render_docx(content)
        if fmt is ExportFormat.HTML:
            return _render_html(content)
        raise ValueError(f"Format Audit_Report tidak didukung: {fmt!r}")


#: The builder signature used to assemble the Approval Summary (injectable so
#: the service stays fake-session/offline friendly).
SummaryBuilder = Callable[..., ApprovalSummary]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _citation_text(citation) -> str:  # noqa: ANN001 - CitationRef (avoid import)
    """Format an exact Citation string (Kebutuhan 19.5).

    Identifies the regulation (jenis + nomor + tahun), the Pasal (article) and —
    when present — the Ayat (clause). Appends the Status flag when the underlying
    record is Diubah/Dicabut so a stale source is visible.
    """
    base = (
        f"{citation.jenis_peraturan} No. {citation.nomor}/{citation.tahun} "
        f"Pasal {citation.pasal}"
    )
    if citation.ayat:
        base += f" Ayat {citation.ayat}"
    if citation.status_flag:
        base += f" [Status: {citation.status_flag}]"
    return base


def _actor_for(user: AuthenticatedUser | None) -> tuple[Actor, str | None]:
    """Build an Audit_Log :class:`Actor` + a display identity for the exporter."""
    if user is None:
        return Actor(component=_ACTOR_COMPONENT), None

    user_uuid: uuid.UUID | None = None
    if user.user_id is not None:
        try:
            user_uuid = uuid.UUID(str(user.user_id))
        except (ValueError, TypeError):
            user_uuid = None

    role: UserRole | None = next(iter(user.roles), None)
    identity = user.auth_identity or (str(user_uuid) if user_uuid else None)
    actor = Actor(user_id=user_uuid, role=role, component=_ACTOR_COMPONENT)
    return actor, identity


# ---------------------------------------------------------------------------
# Build the report content from the Approval Summary
# ---------------------------------------------------------------------------


def build_report_content(summary: ApprovalSummary) -> AuditReportContent:
    """Assemble :class:`AuditReportContent` from an Approval Summary (19.4–19.6, 23.3).

    Maps the Approval Summary's per-Clause risks, proposed Redlines and Citations
    into the report sections:

    - **Executive Summary** — the per-flag counts and the headline totals (19.4);
    - **Risk Matrix** — every flagged risk item as a matrix row (19.4);
    - **Redline set** — the complete set of proposed Redlines, or the explicit
      "no Redlines" statement (19.4);
    - **Legal references** — for each risk item the exact Citation(s), or the
      "no legal basis" statement when the finding has no applicable legal basis
      (19.5, 19.6);
    - the first-page advisory notice (23.3).
    """
    red = summary.flag_counts.red
    yellow = summary.flag_counts.yellow
    green = summary.flag_counts.green
    total = summary.flag_counts.total

    executive_summary = [
        f"Total Clause dievaluasi: {total}.",
        f"Red_Flag: {red}; Yellow_Flag: {yellow}; Green_Flag: {green}.",
        f"Jumlah Redline diusulkan: {len(summary.redlines)}.",
        f"Item belum terselesaikan (outstanding): {len(summary.outstanding_items)}.",
        f"Deviasi dari praktik standar: {len(summary.deviations)}.",
    ]

    # Risk Matrix: every flagged Clause (Red/Yellow) is surfaced in summary.risks.
    risk_matrix = [
        RiskMatrixRow(
            order_index=r.order_index,
            clause_type=r.clause_type,
            node_path=r.node_path,
            risk_classification=r.risk_classification.value,
        )
        for r in summary.risks
    ]

    # Legal references: one line per risk item. A grounded item lists each exact
    # Citation; a no-legal-basis item states no legal basis was found (19.6).
    legal_references: list[LegalReference] = []
    for r in summary.risks:
        if r.no_legal_basis or not r.citations:
            legal_references.append(
                LegalReference(
                    order_index=r.order_index,
                    clause_type=r.clause_type,
                    risk_classification=r.risk_classification.value,
                    citation_text=NO_LEGAL_BASIS_STATEMENT,
                    no_legal_basis=True,
                )
            )
        else:
            for citation in r.citations:
                legal_references.append(
                    LegalReference(
                        order_index=r.order_index,
                        clause_type=r.clause_type,
                        risk_classification=r.risk_classification.value,
                        citation_text=_citation_text(citation),
                        no_legal_basis=False,
                    )
                )

    redlines = [
        RedlineEntry(
            order_index=rl.order_index,
            original_text=rl.original_text,
            proposed_text=rl.proposed_text,
            no_legal_basis=rl.no_legal_basis,
        )
        for rl in summary.redlines
    ]

    return AuditReportContent(
        contract_id=summary.contract_id,
        title="Audit_Report",
        advisory_notice=summary.advisory_notice,
        executive_summary=executive_summary,
        risk_matrix=risk_matrix,
        redlines=redlines,
        redlines_statement=summary.redlines_statement,
        legal_references=legal_references,
        flag_counts=(red, yellow, green, total),
    )


# ---------------------------------------------------------------------------
# Generate + store the Audit_Report
# ---------------------------------------------------------------------------


def generate_audit_report(
    session: Session,
    *,
    contract_id: uuid.UUID,
    export_format: ExportFormat,
    user: AuthenticatedUser | None = None,
    fetcher: ContractFetcher | None = None,
    summary_builder: SummaryBuilder = build_approval_summary,
    renderer: ReportRenderer | None = None,
    storage: ObjectStorage | None = None,
) -> AuditReportResult:
    """Generate and store the Audit_Report for a reviewed Contract_Document (19).

    Steps, in order:

    1. Load the Contract_Document; raise :class:`ContractNotFoundError`
       (→ **404**) when it does not exist.
    2. Reject the export when the review is not complete — the document's
       ``validation_status`` is not ``penuh`` (:class:`ReviewNotCompleteError`
       → **409**); no file is produced (Kebutuhan 19.2).
    3. Build the Approval Summary and derive the report content: Risk Matrix,
       Executive Summary, the complete Redline set, and the legal-reference list
       with exact Citations (or the "no legal basis" statement), plus the
       first-page advisory notice (Kebutuhan 19.4–19.6, 23.3).
    4. Render the content to ``.pdf`` / ``.docx`` bytes and store them via the
       object-storage abstraction. A rendering/storage failure raises
       :class:`AuditReportGenerationError` (→ **500**); the reviewed document and
       its analysis results are left unchanged (Kebutuhan 19.3).
    5. Append one Audit_Log entry recording the export and commit it.

    The report is derived read-only — no Contract_Document / analysis mutation
    occurs — so a failure at any step preserves the reviewed state (Kebutuhan
    19.3). ``fetcher`` / ``summary_builder`` / ``renderer`` / ``storage`` are
    injectable so the service runs offline in tests.
    """
    active_fetcher = fetcher or SessionContractFetcher(session)
    contract = active_fetcher.get(contract_id)
    if contract is None:
        raise ContractNotFoundError(contract_id)

    _require_review_complete(contract_id, contract)

    # Read-only assembly of the report content (Kebutuhan 19.4–19.6, 23.3).
    summary = summary_builder(session, contract_id=contract_id, fetcher=active_fetcher)
    content = build_report_content(summary)

    active_renderer = renderer or StdlibReportRenderer()
    active_storage = storage or get_object_storage()

    # Render + store. Any failure here is an incomplete export (Kebutuhan 19.3):
    # the Contract_Document and its analysis results were never mutated, so the
    # reviewed state is preserved. No "exported" audit entry is written on
    # failure (the append happens only after a successful store).
    filename = f"audit-report-{contract_id}.{export_format.value}"
    try:
        data = active_renderer.render(content, export_format)
        file_ref = active_storage.put(
            data=data, filename=filename, category=_STORAGE_CATEGORY
        )
    except Exception as exc:  # noqa: BLE001 — any render/store failure → 19.3
        _logger.exception(
            "Failed to generate audit report for contract %s (format: %s)",
            contract_id,
            export_format.value,
        )
        raise AuditReportGenerationError(contract_id) from exc

    actor, exporter = _actor_for(user)
    result = append(
        session,
        AuditLogEntry(
            event_type=EVENT_AUDIT_REPORT_EXPORTED,
            actor=actor,
            resource_ref=f"contract_document:{contract_id}",
            new_value={
                "format": export_format.value,
                "file_ref": file_ref,
                "exporter": exporter,
            },
        ),
    )
    session.commit()

    return AuditReportResult(
        contract_id=contract_id,
        format=export_format,
        file_ref=file_ref,
        filename=filename,
        size_bytes=len(data),
        audit_entry_id=result["entry_id"],
    )


def _require_review_complete(
    contract_id: uuid.UUID,
    contract: ContractDocument,
) -> None:
    """Reject the export unless the document's review is complete (Kebutuhan 19.2).

    "Complete" is the aggregate ``validation_status == penuh`` the Validation
    Workflow computes (Kebutuhan 18.6): every Finding has been validated. Any
    other status (``menunggu`` / ``sebagian``) means the review is not yet
    complete and the export must be rejected with no file produced.
    """
    status_value = getattr(contract, "validation_status", None)
    if status_value != DocumentValidationStatus.PENUH.value:
        raise ReviewNotCompleteError(contract_id, str(status_value))


__all__ = [
    "ADVISORY_NOTICE",
    "EVENT_AUDIT_REPORT_EXPORTED",
    "FIRST_PAGE_ADVISORY_NOTICE",
    "NO_LEGAL_BASIS_STATEMENT",
    "AuditReportContent",
    "AuditReportError",
    "AuditReportGenerationError",
    "AuditReportResult",
    "ExportFormat",
    "LegalReference",
    "RedlineEntry",
    "ReportRenderer",
    "ReviewNotCompleteError",
    "RiskMatrixRow",
    "StdlibReportRenderer",
    "build_report_content",
    "generate_audit_report",
]
