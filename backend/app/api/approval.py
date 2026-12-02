"""Approval Summary router (Task 23.1, Kebutuhan 17).

Exposes the two endpoints of the **Approval Summary** component (design.md §14,
Kebutuhan 17):

- ``GET /contracts/{id}/approval-summary`` — build the read-only Approval
  Summary for an analysed Contract_Document: key terms / obligations, the
  per-Clause risks listing every Red_Flag and Yellow_Flag Clause, deviations
  from standard practice, outstanding items, the count of Clauses per
  Red/Yellow/Green flag, each risk item's Clause reference plus any Citation,
  the list of proposed Redlines (or the explicit "no Redlines" statement), and
  the always-present advisory notice (Kebutuhan 17.1–17.4, 17.7).
- ``POST /contracts/{id}/approval-decision`` — record an approver's decision —
  exactly one of ``disetujui`` / ``ditolak`` / ``diminta revisi`` — writing the
  decision, the approver's identity, and a timestamp to the Audit_Log
  (Kebutuhan 17.5, 17.6).

Authorization (Kebutuhan 21.4, 21.5)
------------------------------------
- The summary read is gated by ``REVIEW_DOCUMENT`` on
  ``ResourceType.CONTRACT_DOCUMENT`` — the same read-access gate the
  side-by-side review uses, so any reviewer who may read the analysis may read
  its summary.
- The decision write is gated by role: only a **Legal Counsel** or **Compliance
  Officer** (the approver roles named in Kebutuhan 17's user story) may record
  an approval decision.

Because both dependencies reject *before* the handler runs, an unauthenticated
request → **401 "autentikasi diperlukan"** and an unauthorized one → **403
"otorisasi tidak mencukupi"** without reading content or writing any Audit_Log
entry. Neither rejection reveals resource content.

Error mapping
-------------
- unknown Contract_Document → **404** (:class:`ContractNotFoundError`);
- summary requested for a not-yet-analysed Contract_Document → **409**
  (:class:`ContractNotAnalyzedError`) — there is nothing to summarise, and an
  empty summary must not be presented as a finished one (Kebutuhan 17.1);
- an invalid decision value → **422** (rejected before any Audit_Log write).
"""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, status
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
from app.models.contract_document import ContractDocument
from app.models.enums import UserRole
from app.services.approval_summary import (
    ApprovalDecision,
    ApprovalAlreadyDecidedError,
    ApprovalIncompleteError,
    RejectionReasonRequiredError,
    ApprovalSummary,
    ContractNotAnalyzedError,
    ContractNotFoundError,
    build_approval_summary,
    record_decision,
)

router = APIRouter(prefix="/contracts", tags=["approval"])

# The Approval Summary read reuses the review read-access gate (Kebutuhan 21.4):
# any reviewer authorised to read the analysis may read its summary. The
# concrete ``contract_document:<id>`` ref is derived from the path param.
_require_summary = require_authorization(
    Action.REVIEW_DOCUMENT,
    ResourceType.CONTRACT_DOCUMENT,
)

# Recording an approval decision is reserved for the approver roles named in the
# Kebutuhan 17 user story — Legal Counsel or Legal Officer (Kebutuhan 17.5).
_require_approver = require_roles(
    UserRole.LEGAL_COUNSEL,
    UserRole.LEGAL_OFFICER,
)


# ---------------------------------------------------------------------------
# Response / request models
# ---------------------------------------------------------------------------


class CitationRefModel(BaseModel):
    """A legal Citation attached to a risk item (Kebutuhan 17.3)."""

    citation_id: str
    jenis_peraturan: str
    nomor: str
    tahun: int
    pasal: str
    ayat: str | None = None
    status_flag: str | None = None


class RiskItemModel(BaseModel):
    """One risk point referencing its Clause + any Citation (Kebutuhan 17.1, 17.3).

    ``no_legal_basis`` True → the Finding found no applicable legal basis and
    carries no Citation (``citations`` is empty).
    """

    clause_id: str
    order_index: int
    clause_type: str
    node_path: str
    risk_classification: str
    finding_id: str
    no_legal_basis: bool = False
    citations: list[CitationRefModel] = Field(default_factory=list)
    #: Review domain: Legal / Finance / Tax (label only).
    domain: str = "Legal"


class RedlineItemModel(BaseModel):
    """One proposed Redline listed in the summary (Kebutuhan 17.4)."""

    redline_id: str
    clause_id: str
    order_index: int
    original_text: str
    proposed_text: str
    no_legal_basis: bool = False
    decision: str


class DeviationModel(BaseModel):
    """A deviation from standard practice (Kebutuhan 17.1)."""

    clause_id: str
    order_index: int
    clause_type: str
    node_path: str
    risk_classification: str


class OutstandingItemModel(BaseModel):
    """An outstanding (unresolved) item needing attention (Kebutuhan 17.1)."""

    clause_id: str
    order_index: int
    clause_type: str
    node_path: str
    risk_classification: str
    reason: str


class KeyTermModel(BaseModel):
    """A key term / obligation surfaced from a Clause (Kebutuhan 17.1)."""

    clause_id: str
    order_index: int
    clause_type: str
    node_path: str
    text: str


class FlagCountsModel(BaseModel):
    """The count of Clauses per Risk_Classification flag (Kebutuhan 17.2).

    ``total`` is ``red + yellow + green`` — the number of evaluated Clauses, so
    the per-flag counts conserve the evaluated total (Property 17).
    """

    red: int
    yellow: int
    green: int
    total: int


class ApprovalSummaryResponse(BaseModel):
    """Response for ``GET /contracts/{id}/approval-summary`` (Kebutuhan 17).

    ``redlines_statement`` carries the explicit "no Redlines" statement only when
    ``redlines`` is empty (Kebutuhan 17.4); ``advisory_notice`` is always present
    (Kebutuhan 17.7).
    """

    contract_id: str
    #: Original file name of the Contract_Document, shown above its id in the UI.
    nama_file: str | None = None
    #: Final decision (``disetujui`` / ``ditolak``) once decided, else ``None``.
    approval_decision: str | None = None
    #: The approver's reason, only for a rejection.
    approval_reason: str | None = None
    key_terms: list[KeyTermModel] = Field(default_factory=list)
    risks: list[RiskItemModel] = Field(default_factory=list)
    deviations: list[DeviationModel] = Field(default_factory=list)
    outstanding_items: list[OutstandingItemModel] = Field(default_factory=list)
    flag_counts: FlagCountsModel
    redlines: list[RedlineItemModel] = Field(default_factory=list)
    redlines_statement: str | None = None
    advisory_notice: str
    # Findings / Redlines still needing accept/reject; "disetujui" is blocked
    # while either is > 0 (Kebutuhan 18.6).
    pending_findings: int = 0
    pending_redlines: int = 0


class ApprovalDecisionRequest(BaseModel):
    """Body for ``POST /contracts/{id}/approval-decision`` (Kebutuhan 17.5).

    ``decision`` must be exactly one of ``disetujui`` / ``ditolak`` / ``diminta
    revisi``; any other value is rejected with **422**.
    """

    decision: str = Field(
        ...,
        description="Exactly one of disetujui/ditolak/diminta revisi (Kebutuhan 17.5).",
    )
    reason: str | None = Field(
        default=None,
        max_length=2000,
        description="Required when decision is ditolak: why the document is rejected.",
    )


class ApprovalDecisionResponse(BaseModel):
    """Confirmation for a recorded approval decision (Kebutuhan 17.5, 17.6)."""

    contract_id: str
    decision: str
    approver: str | None = None
    audit_entry_id: str


# ---------------------------------------------------------------------------
# Projection helpers
# ---------------------------------------------------------------------------


def _summary_response(summary: ApprovalSummary) -> ApprovalSummaryResponse:
    """Project the service :class:`ApprovalSummary` DTO to its response model."""
    return ApprovalSummaryResponse(
        contract_id=str(summary.contract_id),
        key_terms=[
            KeyTermModel(
                clause_id=str(k.clause_id),
                order_index=k.order_index,
                clause_type=k.clause_type,
                node_path=k.node_path,
                text=k.text,
            )
            for k in summary.key_terms
        ],
        risks=[
            RiskItemModel(
                clause_id=str(r.clause_id),
                order_index=r.order_index,
                clause_type=r.clause_type,
                node_path=r.node_path,
                risk_classification=r.risk_classification.value,
                finding_id=str(r.finding_id),
                no_legal_basis=r.no_legal_basis,
                citations=[
                    CitationRefModel(
                        citation_id=str(c.citation_id),
                        jenis_peraturan=c.jenis_peraturan,
                        nomor=c.nomor,
                        tahun=c.tahun,
                        pasal=c.pasal,
                        ayat=c.ayat,
                        status_flag=c.status_flag,
                    )
                    for c in r.citations
                ],
                domain=r.domain,
            )
            for r in summary.risks
        ],
        deviations=[
            DeviationModel(
                clause_id=str(d.clause_id),
                order_index=d.order_index,
                clause_type=d.clause_type,
                node_path=d.node_path,
                risk_classification=d.risk_classification.value,
            )
            for d in summary.deviations
        ],
        outstanding_items=[
            OutstandingItemModel(
                clause_id=str(o.clause_id),
                order_index=o.order_index,
                clause_type=o.clause_type,
                node_path=o.node_path,
                risk_classification=o.risk_classification.value,
                reason=o.reason,
            )
            for o in summary.outstanding_items
        ],
        flag_counts=FlagCountsModel(
            red=summary.flag_counts.red,
            yellow=summary.flag_counts.yellow,
            green=summary.flag_counts.green,
            total=summary.flag_counts.total,
        ),
        redlines=[
            RedlineItemModel(
                redline_id=str(rl.redline_id),
                clause_id=str(rl.clause_id),
                order_index=rl.order_index,
                original_text=rl.original_text,
                proposed_text=rl.proposed_text,
                no_legal_basis=rl.no_legal_basis,
                decision=rl.decision,
            )
            for rl in summary.redlines
        ],
        redlines_statement=summary.redlines_statement,
        advisory_notice=summary.advisory_notice,
        pending_findings=summary.pending_findings,
        pending_redlines=summary.pending_redlines,
    )


def _parse_decision(value: str) -> ApprovalDecision:
    """Parse the request ``decision`` to an :class:`ApprovalDecision` or 422.

    Accepts exactly one of the three recorded values (Kebutuhan 17.5); any other
    value is rejected with **422** before any Audit_Log write.
    """
    try:
        return ApprovalDecision(value)
    except ValueError as exc:
        allowed = ", ".join(d.value for d in ApprovalDecision)
        raise HTTPException(
            status_code=422,
            detail=f"decision tidak valid: harus salah satu dari {allowed}.",
        ) from exc


# ---------------------------------------------------------------------------
# GET /contracts/{id}/approval-summary — build the Approval Summary (Kebutuhan 17)
# ---------------------------------------------------------------------------


@router.get(
    "/{contract_id}/approval-summary",
    response_model=ApprovalSummaryResponse,
    status_code=status.HTTP_200_OK,
    summary="Build the Approval Summary for an analysed Contract_Document",
)
def get_approval_summary_endpoint(
    contract_id: Annotated[uuid.UUID, Path(description="Contract_Document id")],
    user: AuthenticatedUser = Depends(_require_summary),
    db: Session = Depends(get_db),
) -> ApprovalSummaryResponse:
    """Assemble the read-only Approval Summary of an analysed Contract_Document.

    Returns the key terms / obligations, the per-Clause risks listing every
    Red_Flag and Yellow_Flag Clause (each referencing its Clause and, where
    grounded, its Citation), the deviations from standard practice, the
    outstanding items, the per-flag Clause counts (which conserve the evaluated
    total), the proposed Redlines (or the explicit "no Redlines" statement), and
    the always-present advisory notice (Kebutuhan 17.1–17.4, 17.7).

    The authorization dependency guarantees an authorised reader; an
    unauthenticated request → **401** and an unauthorized one → **403** before
    any read, so no content is revealed. When the Contract_Document does not
    exist → **404**; when it has not yet been analysed (no Clause carries a
    Finding) → **409**, so an empty summary is never presented as finished.
    """
    try:
        summary = build_approval_summary(db, contract_id=contract_id)
    except ContractNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except ContractNotAnalyzedError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc

    response = _summary_response(summary)
    contract = db.get(ContractDocument, contract_id)
    response.nama_file = contract.nama_file if contract is not None else None
    if contract is not None:
        response.approval_decision = getattr(contract, "approval_decision", None)
        response.approval_reason = getattr(contract, "approval_reason", None)
    return response


# ---------------------------------------------------------------------------
# POST /contracts/{id}/approval-decision — record the decision (Kebutuhan 17.5, 17.6)
# ---------------------------------------------------------------------------


@router.post(
    "/{contract_id}/approval-decision",
    response_model=ApprovalDecisionResponse,
    status_code=status.HTTP_200_OK,
    summary="Record an approver's decision over an Approval Summary",
)
def record_approval_decision_endpoint(
    body: ApprovalDecisionRequest,
    contract_id: Annotated[uuid.UUID, Path(description="Contract_Document id")],
    user: AuthenticatedUser = Depends(_require_approver),
    db: Session = Depends(get_db),
) -> ApprovalDecisionResponse:
    """Record an approver's decision and audit it (Kebutuhan 17.5, 17.6).

    Records exactly one of ``disetujui`` / ``ditolak`` / ``diminta revisi``
    (Kebutuhan 17.5) and writes one Audit_Log entry capturing the decision, the
    approver's identity, and a timestamp (Kebutuhan 17.6).

    The role dependency guarantees an approver (Legal Counsel / Compliance
    Officer); an unauthenticated request → **401** and a non-approver → **403**
    before any write, so no decision/audit entry is recorded. An invalid
    ``decision`` value → **422** (rejected before any write). An unknown
    Contract_Document → **404**, so a decision is never recorded against a
    non-existent contract.
    """
    decision = _parse_decision(body.decision)
    try:
        result = record_decision(
            db,
            contract_id=contract_id,
            decision=decision,
            user=user,
            reason=body.reason,
        )
    except ContractNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except RejectionReasonRequiredError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except ApprovalAlreadyDecidedError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except ApprovalIncompleteError as exc:
        # Approval is refused before any write; nothing is recorded or audited.
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc

    return ApprovalDecisionResponse(
        contract_id=str(result.contract_id),
        decision=result.decision.value,
        approver=result.approver,
        audit_entry_id=str(result.audit_entry_id),
    )


__all__ = ["router"]
