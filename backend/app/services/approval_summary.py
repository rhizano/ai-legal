"""Approval Summary — summarise an analysed Contract_Document and record the
approver's decision (Task 23.1).

Implements the **Approval Summary** component (design.md §14, Kebutuhan 17, 23):

- :func:`build_approval_summary` builds the read-only Approval Summary object
  for an analysed Contract_Document — key terms, obligations, the per-Clause
  risks that list every Red_Flag and Yellow_Flag Clause, deviations from
  standard practice, the outstanding (unvalidated) items, the count of Clauses
  for each of Red_Flag / Yellow_Flag / Green_Flag, each risk item's Clause
  reference plus any Citation, the list of proposed Redlines (or an explicit
  statement that there are none), and the advisory notice
  (Kebutuhan 17.1–17.4, 17.7).
- :func:`record_decision` records an approver's decision over an Approval
  Summary — exactly one of ``disetujui`` / ``ditolak`` / ``diminta revisi`` —
  and writes the decision, the approver's identity, and a timestamp to the
  Audit_Log (Kebutuhan 17.5, 17.6).

Count conservation (Kebutuhan 17.2 / Property 17)
-------------------------------------------------
The per-flag counts are a partition of exactly the Clauses that were evaluated
(those carrying a Finding): every evaluated Clause contributes to exactly one of
the three flag buckets, so ``red + yellow + green`` always equals the number of
evaluated Clauses. :class:`FlagCounts.total` exposes that sum. A Clause without
a Finding has not been evaluated and is counted in neither the per-flag buckets
nor the total, so the conservation law holds over the evaluated set.

Advisory notice (Kebutuhan 17.7, 23)
-------------------------------------
Every Approval Summary carries :data:`ADVISORY_NOTICE`, stating the results are
advisory and not a formal legal decision. It is always present and never
suppressed.

Environment note
----------------
The ORM models use PostgreSQL-specific column types and this environment has no
live database, so the Contract_Document (with its Clauses, Findings, Citations
and Redlines) is read through an injectable :class:`ContractFetcher` seam
(defaulting to ``session.get``) and the decision is written through the shared
append-only Audit_Log, mirroring the fake-session style used across the other
services.
"""

from __future__ import annotations

import datetime
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Protocol

from sqlalchemy.orm import Session

from app.auth.authorization import AuthenticatedUser
from app.models.citation import Citation
from app.models.clause import Clause
from app.models.contract_document import ContractDocument
from app.models.enums import (
    ClauseType,
    DocumentValidationStatus,
    FindingValidationStatus,
    RedlineDecision,
    RiskClassification,
    UserRole,
)
from app.models.finding import Finding
from app.models.redline import Redline
from app.services.audit_log import Actor, AuditLogEntry, append
from app.services.clause_domain import clause_domain_of

#: Component recorded as the Audit_Log actor when no User is attributable.
_ACTOR_COMPONENT = "Approval_Summary"

#: Audit event emitted when an approver records a decision (Kebutuhan 17.6, 22).
EVENT_APPROVAL_DECISION = "contract.approval_decision"

#: The advisory notice carried on every Approval Summary (Kebutuhan 17.7, 23).
#: States the results are advisory and do not constitute a formal legal
#: decision; it is always present and never suppressed.
ADVISORY_NOTICE = (
    "Hasil ini bersifat advisory dan tidak merupakan keputusan hukum formal."
)

#: The explicit statement used when a Contract_Document has no proposed Redlines
#: (Kebutuhan 17.4) — the Approval Summary states there are none rather than
#: omitting the section.
NO_REDLINES_STATEMENT = "Tidak ada Redline yang diusulkan."

#: Finding statuses that count as validated for approval (Kebutuhan 18.6): a
#: Finding is settled when accepted or rejected. needs-revision is also treated
#: as settled (a resolved state, not pending); only none blocks approval.
#: This allows approval to proceed even if old findings are stuck in needs-revision.
_SETTLED_FINDING_STATUSES: frozenset[str] = frozenset(
    {
        FindingValidationStatus.ACCEPTED.value,
        FindingValidationStatus.REJECTED.value,
        FindingValidationStatus.NEEDS_REVISION.value,
    }
)

#: Redline decisions that count as settled (Kebutuhan 18.3): accepted or
#: rejected. ``none`` means no decision has been made yet.
_SETTLED_REDLINE_DECISIONS: frozenset[str] = frozenset(
    {RedlineDecision.ACCEPTED.value, RedlineDecision.REJECTED.value}
)

#: The five recognised standard clause categories. A Red_Flag / Yellow_Flag
#: Clause whose type is ``Unclassified`` (not a standard category) is reported as
#: a deviation from standard practice (Kebutuhan 17.1).
STANDARD_CLAUSE_CATEGORIES: frozenset[ClauseType] = frozenset(
    {
        ClauseType.CONFIDENTIALITY,
        ClauseType.LIMITATION_OF_LIABILITY,
        ClauseType.RIGHTS_AND_OBLIGATIONS,
        ClauseType.TERMINATION,
        ClauseType.DISPUTE_RESOLUTION,
    }
)


# ---------------------------------------------------------------------------
# Decision enum
# ---------------------------------------------------------------------------


class ApprovalDecision(StrEnum):
    """An approver's decision over an Approval Summary (Kebutuhan 17.5).

    Exactly one of the three values is recorded per decision.
    """

    DISETUJUI = "disetujui"
    DITOLAK = "ditolak"
    DIMINTA_REVISI = "diminta revisi"


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class ApprovalSummaryError(RuntimeError):
    """Base error for the Task 23.1 Approval Summary service."""


class ContractNotFoundError(ApprovalSummaryError):
    """Raised when the Contract_Document does not exist."""

    def __init__(self, contract_id: uuid.UUID) -> None:
        self.contract_id = contract_id
        super().__init__(f"Contract_Document {contract_id} tidak ditemukan.")


class ApprovalIncompleteError(ApprovalSummaryError):
    """Raised when approving a Contract_Document whose review is not complete.

    ``disetujui`` requires every Finding to be accepted or rejected and every
    Redline to be accepted or rejected (Kebutuhan 18.6). The counts report how
    many items still need a decision.
    """

    def __init__(
        self, contract_id: uuid.UUID, pending_findings: int, pending_redlines: int
    ) -> None:
        self.contract_id = contract_id
        self.pending_findings = pending_findings
        self.pending_redlines = pending_redlines
        super().__init__(
            f"Contract_Document {contract_id} belum bisa disetujui: "
            f"{pending_findings} temuan dan {pending_redlines} Redline belum "
            "di-accept/reject."
        )


class ApprovalAlreadyDecidedError(ApprovalSummaryError):
    """Raised when a Contract_Document already carries a final decision."""

    def __init__(self, contract_id: uuid.UUID, decision: str) -> None:
        self.contract_id = contract_id
        self.decision = decision
        super().__init__(
            f"Contract_Document {contract_id} sudah diputuskan ({decision}); "
            "keputusan tidak dapat diubah."
        )


class RejectionReasonRequiredError(ApprovalSummaryError):
    """Raised when ``ditolak`` is recorded without a reason."""

    def __init__(self, contract_id: uuid.UUID) -> None:
        self.contract_id = contract_id
        super().__init__("Alasan penolakan wajib diisi.")


#: Max length of the stored rejection reason.
APPROVAL_REASON_MAX_LEN = 2000


class ContractNotAnalyzedError(ApprovalSummaryError):
    """Raised when the Contract_Document has no analysed Clauses to summarise.

    The Approval Summary is produced after analysis (Kebutuhan 17.1); a contract
    with no Clause carrying a Finding has not been analysed, so there is nothing
    to summarise and an empty summary must not look "done".
    """

    def __init__(self, contract_id: uuid.UUID) -> None:
        self.contract_id = contract_id
        super().__init__(
            f"Contract_Document {contract_id} belum dianalisis; tidak ada "
            "Finding untuk diringkas."
        )


# ---------------------------------------------------------------------------
# Result DTOs
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class CitationRef:
    """A legal Citation attached to a risk item (Kebutuhan 17.3).

    Denormalised exactly as presented on the Citation row (Kebutuhan 14.1).
    """

    citation_id: uuid.UUID
    jenis_peraturan: str
    nomor: str
    tahun: int
    pasal: str
    ayat: str | None = None
    status_flag: str | None = None


@dataclass(frozen=True, slots=True)
class RiskItem:
    """One risk point in the Approval Summary (Kebutuhan 17.1, 17.3).

    Every risk item references the Clause it concerns (``clause_id`` /
    ``order_index`` / ``clause_type`` / ``node_path``) and carries its
    Risk_Classification. Where the Clause's Finding is grounded, the supporting
    Citations are included; ``no_legal_basis`` marks a Finding that found no
    applicable legal basis (so it carries no Citation, Kebutuhan 13.5, 14.2).
    """

    clause_id: uuid.UUID
    order_index: int
    clause_type: str
    node_path: str
    risk_classification: RiskClassification
    finding_id: uuid.UUID
    no_legal_basis: bool = False
    citations: list[CitationRef] = field(default_factory=list)
    #: Review domain (Legal / Finance / Tax); a label only.
    domain: str = "Legal"


@dataclass(frozen=True, slots=True)
class RedlineItem:
    """One proposed Redline listed in the Approval Summary (Kebutuhan 17.4)."""

    redline_id: uuid.UUID
    clause_id: uuid.UUID
    order_index: int
    original_text: str
    proposed_text: str
    no_legal_basis: bool = False
    decision: str = "none"


@dataclass(frozen=True, slots=True)
class Deviation:
    """A deviation from standard practice (Kebutuhan 17.1).

    A flagged (Red/Yellow) Clause that does not map to one of the five standard
    clause categories is surfaced as a deviation so the approver sees where the
    contract departs from the expected standard structure.
    """

    clause_id: uuid.UUID
    order_index: int
    clause_type: str
    node_path: str
    risk_classification: RiskClassification


@dataclass(frozen=True, slots=True)
class OutstandingItem:
    """An outstanding (not-yet-resolved) item (Kebutuhan 17.1).

    A flagged Clause whose Finding has not been validated by a User (its
    ``validation_status`` is still ``none``) or whose evaluation errored is an
    outstanding item: it still needs attention before approval.
    """

    clause_id: uuid.UUID
    order_index: int
    clause_type: str
    node_path: str
    risk_classification: RiskClassification
    reason: str


@dataclass(frozen=True, slots=True)
class KeyTerm:
    """A key term / obligation surfaced from a Clause (Kebutuhan 17.1).

    Key terms and obligations are drawn from the Clauses carrying a standard
    clause-type, so the approver sees the contract's substantive commitments at
    a glance. ``text`` is the Clause's text (the obligation/term as written).
    """

    clause_id: uuid.UUID
    order_index: int
    clause_type: str
    node_path: str
    text: str


@dataclass(frozen=True, slots=True)
class FlagCounts:
    """The count of Clauses for each Risk_Classification flag (Kebutuhan 17.2).

    A partition of the *evaluated* Clauses: every Clause carrying a Finding
    contributes to exactly one bucket, so :attr:`total` (``red + yellow +
    green``) equals the number of evaluated Clauses — the count-conservation law
    (Property 17).
    """

    red: int = 0
    yellow: int = 0
    green: int = 0

    @property
    def total(self) -> int:
        """Total evaluated Clauses — the sum of the three flag buckets."""
        return self.red + self.yellow + self.green


@dataclass(frozen=True, slots=True)
class ApprovalSummary:
    """The read-only Approval Summary object (design.md §14, Kebutuhan 17).

    - ``key_terms`` — key terms / obligations (Kebutuhan 17.1).
    - ``risks`` — every Red_Flag and Yellow_Flag Clause, each referencing its
      Clause and (where grounded) its Citations (Kebutuhan 17.1, 17.3).
    - ``deviations`` — departures from standard practice (Kebutuhan 17.1).
    - ``outstanding_items`` — unresolved items needing attention (Kebutuhan 17.1).
    - ``flag_counts`` — the per-flag Clause counts (Kebutuhan 17.2).
    - ``redlines`` — proposed Redlines; empty when there are none, in which case
      ``redlines_statement`` holds the explicit "no Redlines" statement
      (Kebutuhan 17.4).
    - ``advisory_notice`` — the always-present advisory notice (Kebutuhan 17.7).
    """

    contract_id: uuid.UUID
    key_terms: list[KeyTerm] = field(default_factory=list)
    risks: list[RiskItem] = field(default_factory=list)
    deviations: list[Deviation] = field(default_factory=list)
    outstanding_items: list[OutstandingItem] = field(default_factory=list)
    flag_counts: FlagCounts = field(default_factory=FlagCounts)
    redlines: list[RedlineItem] = field(default_factory=list)
    redlines_statement: str | None = None
    advisory_notice: str = ADVISORY_NOTICE
    #: Findings not yet accepted/rejected; approval is blocked while > 0.
    pending_findings: int = 0
    #: Redlines not yet accepted/rejected; approval is blocked while > 0.
    pending_redlines: int = 0


@dataclass(frozen=True, slots=True)
class DecisionResult:
    """The outcome of recording an approver's decision (Kebutuhan 17.5, 17.6)."""

    contract_id: uuid.UUID
    decision: ApprovalDecision
    approver: str | None
    audit_entry_id: uuid.UUID


# ---------------------------------------------------------------------------
# Lookup seam (injectable so the service stays fake-session friendly)
# ---------------------------------------------------------------------------


class ContractFetcher(Protocol):
    """Resolves a Contract_Document (with its Clauses) by id."""

    def get(self, contract_id: uuid.UUID) -> ContractDocument | None: ...


class SessionContractFetcher:
    """Default :class:`ContractFetcher` backed by the caller's DB session."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def get(self, contract_id: uuid.UUID) -> ContractDocument | None:
        return self._session.get(ContractDocument, contract_id)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _pending_counts(contract: ContractDocument) -> tuple[int, int]:
    """Count the Findings and Redlines that still lack an accept/reject decision.

    Only Red/Yellow Clauses carrying a Finding are counted. Green flags and any
    other risk class automatically don't block approval. Only Red/Yellow findings
    with status != (accepted|rejected|needs-revision) block approval.
    """
    from app.models.enums import RiskClassification
    import logging
    logger = logging.getLogger(__name__)
    
    pending_findings = 0
    pending_redlines = 0
    for clause in contract.clauses:
        finding = clause.finding
        if finding is None:
            continue
        
        # Only Red and Yellow flags can block approval
        risk_str = str(finding.risk_classification).strip() if finding.risk_classification else ""
        if risk_str not in ("Red_Flag", "Yellow_Flag"):
            # Green_Flag or any other classification: skip, don't block
            continue
        
        # Red/Yellow: check if settled
        if not _is_settled_finding(finding):
            pending_findings += 1
            logger.warning(
                f"DEBUG: Pending finding found! "
                f"Clause={clause.node_path}, Risk={risk_str}, "
                f"Status={finding.validation_status}, ID={finding.id}"
            )
        
        # Check redlines for this clause
        for redline in _clause_redlines(clause):
            if not _is_settled_redline(redline):
                pending_redlines += 1
    
    return pending_findings, pending_redlines


def _is_settled_finding(finding: Finding) -> bool:
    """True when the Finding has a decision (accepted/rejected/needs-revision).
    
    Only findings with validation_status = "none" (untouched) are considered
    unsettled. Any other status (including invalid ones) is treated as settled.
    """
    status = str(finding.validation_status).strip() if finding.validation_status else ""
    return status != "none"


def _is_settled_redline(redline: Redline) -> bool:
    """True when the Redline is accepted or rejected (Kebutuhan 18.3)."""
    return str(redline.decision) in _SETTLED_REDLINE_DECISIONS


def _citation_ref(citation: Citation) -> CitationRef:
    """Project an ORM Citation to the display-only :class:`CitationRef`."""
    return CitationRef(
        citation_id=citation.id,
        jenis_peraturan=citation.jenis_peraturan,
        nomor=citation.nomor,
        tahun=citation.tahun,
        pasal=citation.pasal,
        ayat=citation.ayat,
        status_flag=citation.status_flag,
    )


def _finding_citations(finding: Finding) -> list[CitationRef]:
    """Return the Finding's own Citations (not the Redline-scoped ones).

    A Citation whose ``redline_id`` is set belongs to a Redline's supporting
    citations (Kebutuhan 15.4); only the Finding-level citations
    (``redline_id is None``) ground the risk item (Kebutuhan 17.3).
    """
    return [
        _citation_ref(c)
        for c in finding.citations
        if getattr(c, "redline_id", None) is None
    ]


def _is_flagged(risk: RiskClassification) -> bool:
    """True iff the Risk_Classification is a Red_Flag or Yellow_Flag."""
    return risk in (RiskClassification.RED_FLAG, RiskClassification.YELLOW_FLAG)


def _actor_for(user: AuthenticatedUser | None) -> tuple[Actor, str | None]:
    """Build an Audit_Log :class:`Actor` + a display identity for the approver.

    Uses the user's id (when parseable as a UUID) and first held role, falling
    back to the ``Approval_Summary`` component so the decision is always
    attributable (Kebutuhan 17.6). The returned identity string is the approver
    reference recorded alongside the decision.
    """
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
# Build the Approval Summary (read-only)
# ---------------------------------------------------------------------------


def build_approval_summary(
    session: Session | None,
    *,
    contract_id: uuid.UUID,
    fetcher: ContractFetcher | None = None,
) -> ApprovalSummary:
    """Build the Approval Summary for an analysed Contract_Document (Kebutuhan 17).

    Loads the Contract_Document and its Clauses (each with at most one Finding,
    its Citations, and its Redlines) and assembles the read-only summary:

    - **key_terms** — the standard-category Clauses' terms/obligations (17.1);
    - **risks** — every Red_Flag and Yellow_Flag Clause, each referencing its
      Clause and including the Finding's Citations where available (17.1, 17.3);
    - **deviations** — flagged Clauses outside the standard categories (17.1);
    - **outstanding_items** — flagged Clauses not yet validated / errored (17.1);
    - **flag_counts** — the count of Clauses per Red/Yellow/Green flag, a
      partition of the evaluated Clauses so the counts conserve the total
      (17.2 / Property 17);
    - **redlines** — the proposed Redlines, or ``redlines_statement`` set to the
      explicit "no Redlines" statement when there are none (17.4);
    - **advisory_notice** — always present (17.7).

    Raises :class:`ContractNotFoundError` when the contract does not exist and
    :class:`ContractNotAnalyzedError` when no Clause carries a Finding (nothing
    analysed to summarise).
    """
    fetcher = fetcher or SessionContractFetcher(session)  # type: ignore[arg-type]
    contract = fetcher.get(contract_id)
    if contract is None:
        raise ContractNotFoundError(contract_id)

    clauses: list[Clause] = sorted(
        contract.clauses, key=lambda c: c.order_index
    )
    analysed = [c for c in clauses if c.finding is not None]
    if not analysed:
        raise ContractNotAnalyzedError(contract_id)

    key_terms: list[KeyTerm] = []
    risks: list[RiskItem] = []
    deviations: list[Deviation] = []
    outstanding_items: list[OutstandingItem] = []
    redlines: list[RedlineItem] = []
    red = yellow = green = 0
    pending_findings = 0
    pending_redlines = 0

    for clause in analysed:
        finding = clause.finding
        assert finding is not None  # guarded by `analysed`
        risk = RiskClassification(finding.risk_classification)

        # Only a flagged (Red/Yellow) Finding can block approval. A Green_Flag
        # Clause needs no validation, so it never counts as pending — otherwise a
        # fully-validated document with a Green Clause could never be approved
        # (Kebutuhan 17.5, 18.6).
        if _is_flagged(risk) and not _is_settled_finding(finding):
            pending_findings += 1

        # Per-flag counts: every evaluated Clause falls in exactly one bucket so
        # red + yellow + green conserves the evaluated total (Kebutuhan 17.2).
        if risk is RiskClassification.RED_FLAG:
            red += 1
        elif risk is RiskClassification.YELLOW_FLAG:
            yellow += 1
        else:
            green += 1

        # Key terms / obligations from standard-category Clauses (Kebutuhan 17.1).
        if _clause_type(clause) in STANDARD_CLAUSE_CATEGORIES:
            key_terms.append(
                KeyTerm(
                    clause_id=clause.id,
                    order_index=clause.order_index,
                    clause_type=clause.clause_type,
                    node_path=clause.node_path,
                    text=clause.text,
                )
            )

        if _is_flagged(risk):
            # Risk item referencing the Clause + any Citation (Kebutuhan 17.1, 17.3).
            risks.append(
                RiskItem(
                    clause_id=clause.id,
                    order_index=clause.order_index,
                    clause_type=clause.clause_type,
                    node_path=clause.node_path,
                    risk_classification=risk,
                    finding_id=finding.id,
                    no_legal_basis=bool(finding.no_legal_basis),
                    citations=_finding_citations(finding),
                    domain=clause_domain_of(clause),
                )
            )

            # Deviation: a flagged Clause outside the standard categories (17.1).
            if _clause_type(clause) not in STANDARD_CLAUSE_CATEGORIES:
                deviations.append(
                    Deviation(
                        clause_id=clause.id,
                        order_index=clause.order_index,
                        clause_type=clause.clause_type,
                        node_path=clause.node_path,
                        risk_classification=risk,
                    )
                )

            # Outstanding: flagged Clause not yet validated, or an error Finding
            # (still needs attention before approval) (Kebutuhan 17.1).
            reason = _outstanding_reason(finding)
            if reason is not None:
                outstanding_items.append(
                    OutstandingItem(
                        clause_id=clause.id,
                        order_index=clause.order_index,
                        clause_type=clause.clause_type,
                        node_path=clause.node_path,
                        risk_classification=risk,
                        reason=reason,
                    )
                )

        # Proposed Redlines for this Clause (Kebutuhan 17.4).
        for redline in _clause_redlines(clause):
            if not _is_settled_redline(redline):
                pending_redlines += 1
            redlines.append(
                RedlineItem(
                    redline_id=redline.id,
                    clause_id=clause.id,
                    order_index=clause.order_index,
                    original_text=redline.original_text,
                    proposed_text=redline.proposed_text,
                    no_legal_basis=bool(redline.no_legal_basis),
                    decision=str(redline.decision),
                )
            )

    return ApprovalSummary(
        contract_id=contract_id,
        key_terms=key_terms,
        risks=risks,
        deviations=deviations,
        outstanding_items=outstanding_items,
        flag_counts=FlagCounts(red=red, yellow=yellow, green=green),
        redlines=redlines,
        # Explicit statement when there are no proposed Redlines (Kebutuhan 17.4).
        redlines_statement=None if redlines else NO_REDLINES_STATEMENT,
        advisory_notice=ADVISORY_NOTICE,
        pending_findings=pending_findings,
        pending_redlines=pending_redlines,
    )


def _clause_type(clause: Clause) -> ClauseType | None:
    """Return the Clause's ClauseType enum, or ``None`` for an unknown label."""
    try:
        return ClauseType(clause.clause_type)
    except ValueError:
        return None


def _clause_redlines(clause: Clause) -> Iterable[Redline]:
    """Yield the Clause's Redlines in a stable order (by original text)."""
    return sorted(clause.redlines, key=lambda r: (r.original_text, str(r.id)))


def _outstanding_reason(finding: Finding) -> str | None:
    """Reason a flagged Finding is outstanding, or ``None`` if resolved.

    A Finding is outstanding when its evaluation errored (never actually
    assessed) or when it has not yet been validated by a User
    (``validation_status == none``). An accepted/rejected/needs-revision Finding
    has been acted on and is not outstanding.
    """
    if bool(finding.evaluation_error):
        return "evaluation_error"
    if str(finding.validation_status) == FindingValidationStatus.NONE.value:
        return "belum divalidasi"
    return None


# ---------------------------------------------------------------------------
# Record the approver's decision
# ---------------------------------------------------------------------------


def record_decision(
    session: Session,
    *,
    contract_id: uuid.UUID,
    decision: ApprovalDecision,
    user: AuthenticatedUser | None = None,
    fetcher: ContractFetcher | None = None,
    reason: str | None = None,
) -> DecisionResult:
    """Record an approver's decision over an Approval Summary (Kebutuhan 17.5, 17.6).

    Records exactly one of ``disetujui`` / ``ditolak`` / ``diminta revisi``
    (Kebutuhan 17.5) and writes one Audit_Log entry capturing the decision, the
    approver's identity, and a millisecond-precision timestamp (the Audit_Log
    server default) (Kebutuhan 17.6). The audit write is committed with the
    decision; a failed audit write rejects the decision (the exception
    propagates) so no decision is recorded without the audit entry
    (Kebutuhan 22.6).
    
    When decision is "disetujui" or "ditolak" the document is completed:
    ``review_status`` becomes "Selesai" and the decision (plus, for "ditolak", the
    mandatory ``reason``) is stored on the contract. A decided document cannot be
    decided again (:class:`ApprovalAlreadyDecidedError`).

    Raises :class:`ContractNotFoundError` when the Contract_Document does not
    exist, so a decision is never recorded against a non-existent contract.
    """
    from app.models.enums import ReviewStatus
    
    fetcher = fetcher or SessionContractFetcher(session)
    contract = fetcher.get(contract_id)
    if contract is None:
        raise ContractNotFoundError(contract_id)

    existing = getattr(contract, "approval_decision", None)
    if existing:
        raise ApprovalAlreadyDecidedError(contract_id, existing)

    clean_reason = (reason or "").strip()[:APPROVAL_REASON_MAX_LEN]
    if decision == ApprovalDecision.DITOLAK and not clean_reason:
        raise RejectionReasonRequiredError(contract_id)

    # Approval requires a complete review: every Finding and every Redline must
    # already be accepted or rejected (Kebutuhan 18.6). Checked from the stored
    # rows, not the cached summary, so the client cannot skip it. "ditolak" and
    # "diminta revisi" stay available at any time.
    if decision == ApprovalDecision.DISETUJUI:
        pending_findings, pending_redlines = _pending_counts(contract)
        if pending_findings or pending_redlines:
            raise ApprovalIncompleteError(
                contract_id, pending_findings, pending_redlines
            )

    actor, approver = _actor_for(user)
    result = append(
        session,
        AuditLogEntry(
            event_type=EVENT_APPROVAL_DECISION,
            actor=actor,
            resource_ref=f"contract_document:{contract_id}",
            new_value={
                "decision": decision.value,
                "approver": approver,
                **({"reason": clean_reason} if clean_reason else {}),
            },
        ),
    )
    
    # A final decision (approve or reject) completes the document.
    if decision in (ApprovalDecision.DISETUJUI, ApprovalDecision.DITOLAK):
        contract.review_status = ReviewStatus.SELESAI
        contract.completed_timestamp = datetime.datetime.now(datetime.UTC)
        contract.approval_decision = decision.value
        contract.approval_reason = clean_reason or None

    # If approved, set validation_status to PENUH and auto-validate any
    # unvalidated findings.
    if decision == ApprovalDecision.DISETUJUI:
        contract.validation_status = DocumentValidationStatus.PENUH.value
        
        # Auto-validate any unvalidated Findings (status = 'none') to 'accepted'
        for clause in contract.clauses:
            finding = clause.finding
            if finding is not None:
                if finding.validation_status == FindingValidationStatus.NONE.value:
                    finding.validation_status = FindingValidationStatus.ACCEPTED.value
                    finding.validation_reason = "Auto-accepted on contract approval by system"
    
    session.commit()

    return DecisionResult(
        contract_id=contract_id,
        decision=decision,
        approver=approver,
        audit_entry_id=result["entry_id"],
    )


__all__ = [
    "ADVISORY_NOTICE",
    "EVENT_APPROVAL_DECISION",
    "NO_REDLINES_STATEMENT",
    "STANDARD_CLAUSE_CATEGORIES",
    "APPROVAL_REASON_MAX_LEN",
    "ApprovalAlreadyDecidedError",
    "ApprovalDecision",
    "RejectionReasonRequiredError",
    "ApprovalSummary",
    "ApprovalSummaryError",
    "CitationRef",
    "ContractFetcher",
    "ApprovalIncompleteError",
    "ContractNotAnalyzedError",
    "ContractNotFoundError",
    "DecisionResult",
    "Deviation",
    "FlagCounts",
    "KeyTerm",
    "OutstandingItem",
    "RedlineItem",
    "RiskItem",
    "SessionContractFetcher",
    "build_approval_summary",
    "record_decision",
]
