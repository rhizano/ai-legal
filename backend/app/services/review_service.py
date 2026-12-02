"""Document Review Side-by-Side service (Task 21.1 — Kebutuhan 16).

Implements the server slice of the **Document Review Side-by-Side** component
(design.md §15): assemble the per-Clause aligned view of a Contract_Document and
apply an audited modification to a single Finding.

Public surface
--------------
- :func:`get_review` — build the side-by-side review of a Contract_Document:
  the original document content plus, aligned per-Clause, each Clause's
  Risk_Classification, its finding, the attached Citation(s) *or* the explicit
  "no legal basis" indication, and any Redline (original vs. proposed phrasing)
  (Kebutuhan 16.1, 16.3, 16.4). When the analysis is not yet complete the view
  reports a progress indication and does **not** present partial results as
  final (Kebutuhan 16.2).
- :func:`modify_finding` — modify a Finding through the Dashboard. The change is
  recorded to the append-only Audit_Log with the acting User, affected Clause,
  previous value, new value, and timestamp (Kebutuhan 16.5). If the Audit_Log
  write fails the modification is rejected, the prior result is preserved
  unchanged, and the error surfaces so the caller returns an error indication
  (Kebutuhan 16.6).

Analysis-completion signal (Kebutuhan 16.1, 16.2)
-------------------------------------------------
An analysis is *complete* for the review view when the Contract_Document has at
least one segmented Clause and **every** Clause has a Finding. This is the
structural signal the Analysis_Engine leaves behind (one Finding per Clause —
Kebutuhan 12.1): while a run is in progress some Clauses still lack a Finding,
so the view reports progress rather than final results. ``review_status`` is
used to distinguish *not started* (``Belum Dimulai``) from *in progress*
(``Sedang Berjalan``) for the progress message. The document is never surfaced
as "completed" unless the per-Clause Findings are all present, so an incomplete
analysis is never presented as final (Kebutuhan 16.2).

Audit-write-failure contract (Kebutuhan 16.6)
---------------------------------------------
:func:`modify_finding` performs the Finding mutation and the ``append`` within
the caller's session and commits them atomically (the Task 5.2 / 9.1 / 13.2
pattern). ``append`` flushes, so a failed Audit_Log write raises *before* the
commit; :func:`modify_finding` rolls the session back — discarding the pending
Finding mutation — and re-raises as :class:`AuditLogWriteError`. The pre-event
Finding is preserved and the endpoint maps the error to a failure response
(Kebutuhan 16.6).

Environment note
----------------
PostgreSQL is not available here, so the by-id reads are injected behind a tiny
:class:`ReviewFetcher` seam (the repository-seam style used across the other
services). Production wiring reads through the request ``Session``; tests pass a
fake fetcher + fake session so the whole assembly + audit contract runs offline.
"""

from __future__ import annotations

import datetime

import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Protocol

from sqlalchemy.orm import Session

from app.auth.authorization import AuthenticatedUser
from app.models.citation import Citation
from app.models.clause import Clause
from app.models.contract_document import ContractDocument
from app.models.enums import (
    FindingValidationStatus,
    ReviewStatus,
    RiskClassification,
    UserRole,
    CitationSourceType,
)
from app.models.finding import (
    FEEDBACK_MAX_LEN,
    VALIDATION_REASON_MAX_LEN,
    Finding,
)
from app.models.legal_article import LegalArticle
from app.models.redline import Redline
from app.models.regulation_document import RegulationDocument
from app.services.audit_log import Actor, AuditLogEntry, append
from app.services.clause_domain import clause_domain_of

#: Audit event emitted when a Finding is modified through the Dashboard (16.5).
EVENT_FINDING_MODIFIED = "finding.modified"
#: Component recorded as the Audit_Log actor when no User is attributable.
_ACTOR_COMPONENT = "Document_Review"

#: Analysis-progress states surfaced by :func:`get_review` (Kebutuhan 16.2).
#: ``completed`` — every Clause has a Finding; results may be shown as final.
#: ``in_progress`` — analysis is running; some Clauses still lack a Finding.
#: ``not_started`` — analysis has not been initiated for the document.
REVIEW_STATE_COMPLETED = "completed"
#: Every Clause was attempted, but at least one evaluation failed (Kebutuhan 12.4).
#: Not final: the failed Clauses were never assessed and need a re-run.
REVIEW_STATE_COMPLETED_WITH_ERRORS = "completed_with_errors"
REVIEW_STATE_IN_PROGRESS = "in_progress"
REVIEW_STATE_NOT_STARTED = "not_started"


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class ReviewServiceError(RuntimeError):
    """Base error for the Task 21.1 review/modification services."""


class ContractNotFoundError(ReviewServiceError):
    """Raised when the review targets a non-existent Contract_Document (→ 404)."""

    def __init__(self, contract_id: uuid.UUID) -> None:
        super().__init__(f"Contract_Document tidak ditemukan: {contract_id}")
        self.contract_id = contract_id


class FindingNotFoundError(ReviewServiceError):
    """Raised when a modification targets a non-existent Finding (→ 404)."""

    def __init__(self, finding_id: uuid.UUID) -> None:
        super().__init__(f"Finding tidak ditemukan: {finding_id}")
        self.finding_id = finding_id


class InvalidModificationError(ReviewServiceError):
    """Raised when a requested Finding modification is malformed (→ 400).

    Covers an out-of-range Risk_Classification / validation status, or an
    over-length reason/feedback. Raised before any mutation so nothing is
    written.
    """


class AuditLogWriteError(ReviewServiceError):
    """Raised when recording the modification to the Audit_Log fails (16.6 → 500).

    When this is raised the Finding mutation has been rolled back and the prior
    analysis result is preserved unchanged. The endpoint maps it to an error
    indication for the caller.
    """

    def __init__(self, finding_id: uuid.UUID) -> None:
        super().__init__(
            "Gagal mencatat modifikasi ke Audit_Log; modifikasi ditolak dan "
            f"hasil analisis dipertahankan: {finding_id}"
        )
        self.finding_id = finding_id


# ---------------------------------------------------------------------------
# Read projections (transport-neutral DTOs for the side-by-side view)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class CitationView:
    """One Citation as shown in the review (Kebutuhan 16.3).

    Carries the exact reference fields (jenis/nomor/tahun/pasal/+ayat) and the
    optional Diubah/Dicabut Status flag. When available, includes file_ref (URL
    or local file reference) resolved from the source record.
    """

    citation_id: uuid.UUID
    jenis_peraturan: str
    nomor: str
    tahun: int
    pasal: str
    ayat: str | None = None
    status_flag: str | None = None
    file_ref: str | None = None


@dataclass(frozen=True, slots=True)
class RedlineView:
    """One Redline as shown in the review (Kebutuhan 16.4).

    Presents the immutable ``original_text`` beside the ``proposed_text`` and,
    when grounded, the supporting ``citations``; ``no_legal_basis`` marks a
    Redline presented without a supporting Citation (Kebutuhan 15.5).
    """

    redline_id: uuid.UUID
    original_text: str
    proposed_text: str
    no_legal_basis: bool
    decision: str
    citations: list[CitationView] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class FindingView:
    """The finding shown for a Clause (Kebutuhan 16.3).

    - ``risk_classification`` — the Clause's single Risk_Classification.
    - ``no_legal_basis`` — True → the view shows the explicit "tidak ada dasar
      hukum" indication *and* ``citations`` is empty (Kebutuhan 16.3, 14.2).
    - ``evaluation_error`` — True → the Clause could not be assessed.
    - ``validation_status`` / ``validation_reason`` / ``feedback`` — the User
      validation state (set elsewhere; shown here for context).
    - ``citations`` — attached Citation(s); empty when ``no_legal_basis``.
    """

    finding_id: uuid.UUID
    risk_classification: str
    no_legal_basis: bool
    evaluation_error: bool
    validation_status: str
    validation_reason: str | None
    feedback: str | None
    citations: list[CitationView] = field(default_factory=list)
    #: The judge's assessment and the material issues + suggestions it found.
    rationale: str | None = None
    issues: list[str] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class ClauseReviewRow:
    """One aligned per-Clause row of the side-by-side review (Kebutuhan 16.1).

    Pairs the original Clause text with its finding and any Redlines so the
    frontend can render the document content and its analysis side-by-side and
    aligned per-Clause. ``finding`` is ``None`` only while the analysis is still
    in progress and this Clause has not been evaluated yet.
    """

    clause_id: uuid.UUID
    order_index: int
    clause_type: str
    node_path: str
    text: str
    finding: FindingView | None = None
    redlines: list[RedlineView] = field(default_factory=list)
    #: Review domain (Legal / Finance / Tax); a label only.
    domain: str = "Legal"


@dataclass(frozen=True, slots=True)
class ReviewView:
    """The full side-by-side review of a Contract_Document (Kebutuhan 16.1, 16.2).

    - ``analysis_state`` — one of :data:`REVIEW_STATE_COMPLETED` /
      :data:`REVIEW_STATE_IN_PROGRESS` / :data:`REVIEW_STATE_NOT_STARTED`.
    - ``is_final`` — True **only** when ``analysis_state`` is completed; the
      frontend must not present the rows as final otherwise (Kebutuhan 16.2).
    - ``progress`` — a human-readable progress indication when not final, else
      ``None`` (Kebutuhan 16.2).
    - ``clauses_total`` / ``clauses_analyzed`` — progress counters.
    - ``rows`` — the aligned per-Clause rows (Kebutuhan 16.1).
    """

    contract_id: uuid.UUID
    nama_file: str
    review_status: str
    analysis_state: str
    is_final: bool
    clauses_total: int
    clauses_analyzed: int
    #: Clauses whose evaluation errored (error Finding). Not counted in
    #: ``clauses_analyzed``; they need a re-run (Kebutuhan 12.4).
    clauses_failed: int = 0
    rows: list[ClauseReviewRow] = field(default_factory=list)
    progress: str | None = None
    #: When the latest analysis run finished (UTC), or ``None`` if never analysed.
    analyzed_at: datetime.datetime | None = None


# ---------------------------------------------------------------------------
# Lookup seam (injectable so the service stays fake-session friendly)
# ---------------------------------------------------------------------------


class ReviewFetcher(Protocol):
    """Resolves the records the review/modification services read."""

    def get_contract(self, contract_id: uuid.UUID) -> ContractDocument | None: ...

    def get_clauses(self, contract_id: uuid.UUID) -> Sequence[Clause]: ...

    def get_finding(self, finding_id: uuid.UUID) -> Finding | None: ...

    def get_finding_citations(self, finding_id: uuid.UUID) -> Sequence[Citation]: ...

    def get_clause_redlines(self, clause_id: uuid.UUID) -> Sequence[Redline]: ...

    def get_redline_citations(self, redline_id: uuid.UUID) -> Sequence[Citation]: ...

    def get_citation_source_file_ref(self, citation: Citation) -> str | None:
        """Resolve the file_ref for a Citation's source record."""
        ...


class SessionReviewFetcher:
    """Default :class:`ReviewFetcher` backed by the caller's DB session."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def get_contract(self, contract_id: uuid.UUID) -> ContractDocument | None:
        return self._session.get(ContractDocument, contract_id)

    def get_clauses(self, contract_id: uuid.UUID) -> Sequence[Clause]:
        return (
            self._session.query(Clause)
            .filter(Clause.contract_id == contract_id)
            .order_by(Clause.order_index)
            .all()
        )

    def get_finding(self, finding_id: uuid.UUID) -> Finding | None:
        return self._session.get(Finding, finding_id)

    def get_finding_citations(self, finding_id: uuid.UUID) -> Sequence[Citation]:
        # Redline-supporting copies also carry finding_id; list them under the
        # Redline only, so the Finding's Citations are not shown twice.
        return (
            self._session.query(Citation)
            .filter(Citation.finding_id == finding_id, Citation.redline_id.is_(None))
            .all()
        )

    def get_clause_redlines(self, clause_id: uuid.UUID) -> Sequence[Redline]:
        return (
            self._session.query(Redline)
            .filter(Redline.clause_id == clause_id)
            .all()
        )

    def get_redline_citations(self, redline_id: uuid.UUID) -> Sequence[Citation]:
        return (
            self._session.query(Citation)
            .filter(Citation.redline_id == redline_id)
            .all()
        )

    def get_citation_source_file_ref(self, citation: Citation) -> str | None:
        """Resolve the file_ref for a Citation's source record."""
        if citation.source_record_type == CitationSourceType.REGULATION_DOCUMENT:
            source = self._session.get(RegulationDocument, citation.source_record_id)
            return source.file_ref if source else None
        elif citation.source_record_type == CitationSourceType.LEGAL_ARTICLE:
            source = self._session.get(LegalArticle, citation.source_record_id)
            return source.file_ref if source else None
        return None


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _citation_view(citation: Citation, fetcher: ReviewFetcher) -> CitationView:
    file_ref = fetcher.get_citation_source_file_ref(citation)
    return CitationView(
        citation_id=citation.id,
        jenis_peraturan=citation.jenis_peraturan,
        nomor=citation.nomor,
        tahun=citation.tahun,
        pasal=citation.pasal,
        ayat=citation.ayat,
        status_flag=citation.status_flag,
        file_ref=file_ref,
    )


def _actor_for(user: AuthenticatedUser | None) -> Actor:
    """Build an Audit_Log :class:`Actor` from the acting user (Kebutuhan 16.5).

    Uses the user's id (when parseable as a UUID) and first held role; falls
    back to the ``Document_Review`` component so the event is always
    attributable.
    """
    if user is None:
        return Actor(component=_ACTOR_COMPONENT)

    user_uuid: uuid.UUID | None = None
    if user.user_id is not None:
        try:
            user_uuid = uuid.UUID(str(user.user_id))
        except (ValueError, TypeError):
            user_uuid = None

    role: UserRole | None = next(iter(user.roles), None)
    if user_uuid is None and role is None:
        return Actor(component=_ACTOR_COMPONENT)
    return Actor(user_id=user_uuid, role=role, component=_ACTOR_COMPONENT)


# ---------------------------------------------------------------------------
# Kebutuhan 16.1–16.4 — assemble the side-by-side review
# ---------------------------------------------------------------------------


def get_review(
    session: Session,
    *,
    contract_id: uuid.UUID,
    fetcher: ReviewFetcher | None = None,
) -> ReviewView:
    """Build the per-Clause aligned side-by-side review (Kebutuhan 16.1–16.4).

    Loads the Contract_Document, its Clauses (in ``order_index`` order), and for
    each Clause its single Finding, the Finding's Citation(s), and any Redlines
    with their supporting citations. For each Clause the row carries the
    Risk_Classification, the finding, either the attached Citation(s) or the
    explicit "no legal basis" indication, and the Redline (original vs. proposed)
    (Kebutuhan 16.1, 16.3, 16.4).

    Analysis-completion (Kebutuhan 16.2): the view's ``analysis_state`` is
    ``completed`` only when there is at least one Clause and *every* Clause has a
    Finding; otherwise it is ``in_progress`` (analysis running / partially done)
    or ``not_started`` (``review_status == Belum Dimulai`` and no Findings).
    ``is_final`` is True only when completed, and ``progress`` carries a
    human-readable indication otherwise — so incomplete analysis is never
    presented as final.

    Raises :class:`ContractNotFoundError` when the Contract_Document does not
    exist (mapped to **404**). ``fetcher`` injects the reads; when omitted a
    :class:`SessionReviewFetcher` over ``session`` is used.
    """
    active = fetcher or SessionReviewFetcher(session)

    contract = active.get_contract(contract_id)
    if contract is None:
        raise ContractNotFoundError(contract_id)

    clauses = list(active.get_clauses(contract_id))

    rows: list[ClauseReviewRow] = []
    # ``analyzed`` counts Clauses assessed successfully. A Clause whose
    # evaluation errored has an error Finding but was never assessed, so it is
    # counted in ``failed`` instead (Kebutuhan 12.4, 16.2).
    analyzed = 0
    failed = 0
    for clause in clauses:
        finding = clause.finding
        finding_view: FindingView | None = None
        if finding is not None:
            if finding.evaluation_error:
                failed += 1
            else:
                analyzed += 1
            # No-legal-basis findings carry no Citation (Kebutuhan 16.3, 14.2);
            # only read/attach citations for a grounded finding.
            citations = (
                []
                if finding.no_legal_basis
                else [
                    _citation_view(c, active)
                    for c in active.get_finding_citations(finding.id)
                ]
            )
            finding_view = FindingView(
                finding_id=finding.id,
                risk_classification=finding.risk_classification,
                no_legal_basis=finding.no_legal_basis,
                evaluation_error=finding.evaluation_error,
                validation_status=finding.validation_status,
                validation_reason=finding.validation_reason,
                feedback=finding.feedback,
                citations=citations,
                rationale=getattr(finding, "rationale", None),
                issues=list(getattr(finding, "issues", None) or []),
            )

        redlines: list[RedlineView] = []
        for rl in active.get_clause_redlines(clause.id):
            rl_citations = (
                []
                if rl.no_legal_basis
                else [
                    _citation_view(c, active)
                    for c in active.get_redline_citations(rl.id)
                ]
            )
            redlines.append(
                RedlineView(
                    redline_id=rl.id,
                    original_text=rl.original_text,
                    proposed_text=rl.proposed_text,
                    no_legal_basis=rl.no_legal_basis,
                    decision=rl.decision,
                    citations=rl_citations,
                )
            )

        rows.append(
            ClauseReviewRow(
                clause_id=clause.id,
                order_index=clause.order_index,
                clause_type=clause.clause_type,
                node_path=clause.node_path,
                text=clause.text,
                finding=finding_view,
                redlines=redlines,
                domain=clause_domain_of(clause),
            )
        )

    total = len(clauses)
    state, is_final, progress = _resolve_analysis_state(
        review_status=contract.review_status,
        total=total,
        analyzed=analyzed,
        failed=failed,
    )

    return ReviewView(
        contract_id=contract_id,
        nama_file=contract.nama_file,
        review_status=contract.review_status,
        analysis_state=state,
        is_final=is_final,
        clauses_total=total,
        clauses_analyzed=analyzed,
        clauses_failed=failed,
        rows=rows,
        progress=progress,
        analyzed_at=contract.analyzed_at,
    )


def _resolve_analysis_state(
    *, review_status: str, total: int, analyzed: int, failed: int = 0
) -> tuple[str, bool, str | None]:
    """Resolve the (state, is_final, progress) triple (Kebutuhan 16.1, 16.2).

    - ``completed`` (final) only when every Clause was assessed successfully.
    - ``completed_with_errors`` (not final) when every Clause was attempted but
      ``failed`` of them errored; the progress text names the count.
    - ``not_started`` when nothing was attempted and the document is ``Belum
      Dimulai``.
    - ``in_progress`` otherwise, with a progress indication.

    ``analyzed`` and ``failed`` are disjoint: a Clause is either assessed or
    failed. Only the completed state is presented as final.
    """
    attempted = analyzed + failed
    if total > 0 and attempted == total:
        if failed == 0:
            return REVIEW_STATE_COMPLETED, True, None
        return (
            REVIEW_STATE_COMPLETED_WITH_ERRORS,
            False,
            f"Analisis selesai, tetapi {failed} Clause gagal dianalisis. "
            "Jalankan ulang analisis untuk mencoba klausa tersebut lagi.",
        )

    if attempted == 0 and review_status == ReviewStatus.BELUM_DIMULAI.value:
        return (
            REVIEW_STATE_NOT_STARTED,
            False,
            "Analisis belum dimulai untuk dokumen ini.",
        )

    return (
        REVIEW_STATE_IN_PROGRESS,
        False,
        f"Analisis sedang berlangsung ({attempted}/{total} Clause selesai).",
    )


# ---------------------------------------------------------------------------
# Kebutuhan 16.5, 16.6 — modify a Finding with audit
# ---------------------------------------------------------------------------


# The set of fields a Dashboard modification may change on a Finding. Each maps
# to a column on the Finding model; a modification supplies any subset.
_RISK_VALUES = frozenset(member.value for member in RiskClassification)
_VALIDATION_VALUES = frozenset(member.value for member in FindingValidationStatus)


@dataclass(frozen=True, slots=True)
class FindingModification:
    """A requested modification to a Finding (Kebutuhan 16.5).

    Only the supplied (non-``None``) fields are changed. ``UNSET`` sentinel is
    avoided by treating ``None`` as "leave unchanged"; to explicitly clear
    ``validation_reason`` / ``feedback`` pass an empty string.
    """

    risk_classification: str | None = None
    validation_status: str | None = None
    validation_reason: str | None = None
    feedback: str | None = None


@dataclass(frozen=True, slots=True)
class FindingModificationResult:
    """Confirmation returned by :func:`modify_finding` (Kebutuhan 16.5)."""

    finding_id: uuid.UUID
    clause_id: uuid.UUID
    risk_classification: str
    validation_status: str
    validation_reason: str | None
    feedback: str | None


def modify_finding(
    session: Session,
    *,
    finding_id: uuid.UUID,
    modification: FindingModification,
    user: AuthenticatedUser | None = None,
    fetcher: ReviewFetcher | None = None,
) -> FindingModificationResult:
    """Modify a Finding and record the change to the Audit_Log (Kebutuhan 16.5, 16.6).

    Steps, in order:

    1. Fetch the target Finding; raise :class:`FindingNotFoundError` when it does
       not exist (mapped to **404**).
    2. Validate the requested change: an out-of-range Risk_Classification /
       validation status or an over-length reason/feedback raises
       :class:`InvalidModificationError` (**400**) *before* any mutation.
    3. Capture the previous values for the audit before/after snapshot, apply the
       supplied fields to the Finding (Kebutuhan 16.5), and ``append`` one
       Audit_Log entry recording the acting User, the affected Clause, the
       previous value, the new value, and (via the log) a timestamp.
    4. Commit the mutation and the audit entry atomically.

    Audit-write-failure (Kebutuhan 16.6): :func:`append` flushes, so a failed
    Audit_Log write raises before the commit. This function catches it, rolls the
    session back — discarding the pending Finding mutation so the prior result is
    preserved unchanged — and re-raises as :class:`AuditLogWriteError`, which the
    endpoint maps to an error indication.

    ``fetcher`` injects the by-id lookup; when omitted a
    :class:`SessionReviewFetcher` over ``session`` is used.
    """
    active = fetcher or SessionReviewFetcher(session)

    finding = active.get_finding(finding_id)
    if finding is None:
        raise FindingNotFoundError(finding_id)

    _validate_modification(modification)

    previous = {
        "risk_classification": finding.risk_classification,
        "validation_status": finding.validation_status,
        "validation_reason": finding.validation_reason,
        "feedback": finding.feedback,
    }

    if modification.risk_classification is not None:
        finding.risk_classification = modification.risk_classification
    if modification.validation_status is not None:
        finding.validation_status = modification.validation_status
    if modification.validation_reason is not None:
        finding.validation_reason = modification.validation_reason or None
    if modification.feedback is not None:
        finding.feedback = modification.feedback or None

    new_value = {
        "risk_classification": finding.risk_classification,
        "validation_status": finding.validation_status,
        "validation_reason": finding.validation_reason,
        "feedback": finding.feedback,
    }

    session.add(finding)

    # Record the modification to the Audit_Log in the same transaction. A failed
    # write raises here (append flushes); we reject the modification, preserve
    # the prior result, and surface an error indication (Kebutuhan 16.6).
    try:
        append(
            session,
            AuditLogEntry(
                event_type=EVENT_FINDING_MODIFIED,
                actor=_actor_for(user),
                resource_ref=f"finding:{finding_id}",
                previous_value={"clause_id": str(finding.clause_id), **previous},
                new_value={"clause_id": str(finding.clause_id), **new_value},
            ),
        )
        session.commit()
    except Exception as exc:  # noqa: BLE001 — reject on any audit/commit failure (16.6)
        session.rollback()
        raise AuditLogWriteError(finding_id) from exc

    return FindingModificationResult(
        finding_id=finding.id,
        clause_id=finding.clause_id,
        risk_classification=finding.risk_classification,
        validation_status=finding.validation_status,
        validation_reason=finding.validation_reason,
        feedback=finding.feedback,
    )


def _validate_modification(modification: FindingModification) -> None:
    """Validate a :class:`FindingModification` (Kebutuhan 16.5 — reject bad input).

    Raises :class:`InvalidModificationError` when the Risk_Classification or
    validation status is outside its enum, or when the reason/feedback exceeds
    its max length. Called before any mutation so an invalid request writes
    nothing.
    """
    if (
        modification.risk_classification is not None
        and modification.risk_classification not in _RISK_VALUES
    ):
        raise InvalidModificationError(
            f"Risk_Classification tidak valid: {modification.risk_classification!r}"
        )
    if (
        modification.validation_status is not None
        and modification.validation_status not in _VALIDATION_VALUES
    ):
        raise InvalidModificationError(
            f"validation_status tidak valid: {modification.validation_status!r}"
        )
    if (
        modification.validation_reason is not None
        and len(modification.validation_reason) > VALIDATION_REASON_MAX_LEN
    ):
        raise InvalidModificationError(
            f"validation_reason melebihi {VALIDATION_REASON_MAX_LEN} karakter."
        )
    if (
        modification.feedback is not None
        and len(modification.feedback) > FEEDBACK_MAX_LEN
    ):
        raise InvalidModificationError(
            f"feedback melebihi {FEEDBACK_MAX_LEN} karakter."
        )


__all__ = [
    "EVENT_FINDING_MODIFIED",
    "REVIEW_STATE_COMPLETED",
    "REVIEW_STATE_IN_PROGRESS",
    "REVIEW_STATE_NOT_STARTED",
    "AuditLogWriteError",
    "CitationView",
    "ClauseReviewRow",
    "ContractNotFoundError",
    "FindingModification",
    "FindingModificationResult",
    "FindingNotFoundError",
    "FindingView",
    "InvalidModificationError",
    "RedlineView",
    "ReviewFetcher",
    "ReviewServiceError",
    "ReviewView",
    "SessionReviewFetcher",
    "get_review",
    "modify_finding",
]
