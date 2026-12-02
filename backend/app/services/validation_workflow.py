"""Multi-team Validation Workflow services (Task 22.1, Kebutuhan 18).

This module implements the *write* slice of the *Validation Workflow Multi-Tim*
component (design.md §16, Kebutuhan 18): a Legal/Finance/Tax User validates an
AI Finding, decides on a proposed Redline, or submits textual feedback, and
every action is recorded to the append-only Audit_Log.

Public surface
--------------
- :func:`validate_finding` — set a Finding's ``validation_status`` to exactly
  one of ``accepted`` / ``rejected`` / ``needs-revision`` with an optional
  ``reason`` ≤2000 chars; recompute the parent Contract_Document's aggregate
  ``validation_status``; audit the change (Kebutuhan 18.2, 18.5, 18.6).
- :func:`decide_redline` — set a Redline's ``decision`` to exactly one of
  ``accepted`` / ``rejected``; audit the change (Kebutuhan 18.3, 18.5).
- :func:`submit_feedback` — persist textual ``feedback`` ≤5000 chars on a
  Finding so it is available as input for review-quality improvement; audit the
  change (Kebutuhan 18.4, 18.5).

Transitions are triggered only by User action here; the Analysis_Engine never
sets a validation status (Kebutuhan 18.8) — it has no path into these functions.

Authorization (Kebutuhan 18.1, 18.7)
------------------------------------
Authorization is enforced at the HTTP layer (``app.api.validation``) via the
scoped ``VALIDATE_FINDING`` / ``DECIDE_REDLINE`` / ``SUBMIT_FEEDBACK`` actions,
which additionally require the acting User's Legal/Finance/Tax role to be
assigned to the specific Contract_Document / Finding. A denied request is
rejected before any service call, so no state changes and no audit entry is
written (state is preserved — Kebutuhan 18.7). These services assume an
already-authorised caller.

Transaction & audit contract
----------------------------
Every mutation and its Audit_Log entry are written within the caller's session
and committed atomically — mirroring the Document_Classification (Task 13.2) and
Ingestion_Engine (Task 5.2) contracts. If any step raises (including the audit
``append``) the caller's transaction is rolled back and nothing is persisted;
the originating event is rejected and pre-event state is preserved (Kebutuhan
22.6).

Document aggregate validation status (Kebutuhan 18.6)
-----------------------------------------------------
After a Finding validation the parent Contract_Document's ``validation_status``
is recomputed from its findings:

- ``menunggu`` — no Finding has been validated yet (all ``none``);
- ``penuh`` — every Finding is ``accepted`` or ``rejected`` (``needs-revision``
  does *not* count as validated for "penuh", per Kebutuhan 18.6);
- ``sebagian`` — otherwise (some validated, not all to accepted/rejected).

Environment note
----------------
PostgreSQL is not available in this environment; the ORM models use
PostgreSQL-specific column types. These services are therefore exercised with a
lightweight fake ``Session`` plus injectable lookup seams
(:class:`FindingFetcher` / :class:`RedlineFetcher`) and the shared
:func:`app.services.audit_log.append` write path, so no live database is needed.
The production ``session.get(...)`` / relationship-walk path is written but only
exercised against a live database in integration.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Protocol

from sqlalchemy.orm import Session

from app.auth.authorization import (
    AuthenticatedUser,
    can_validate_domain,
    validation_domains,
)
from app.models.enums import (
    DocumentValidationStatus,
    FindingValidationStatus,
    RedlineDecision,
    UserRole,
)
from app.models.finding import (
    FEEDBACK_MAX_LEN,
    VALIDATION_REASON_MAX_LEN,
    Finding,
)
from app.models.redline import Redline
from app.services.audit_log import Actor, AuditLogEntry, append
from app.services.clause_domain import clause_domain_of

#: Component recorded as the Audit_Log actor when no User is attributable.
_ACTOR_COMPONENT = "Validation_Workflow"

#: Audit event types (Kebutuhan 18.5).
EVENT_FINDING_VALIDATED = "finding.validated"
EVENT_REDLINE_DECIDED = "redline.decided"
EVENT_FINDING_FEEDBACK = "finding.feedback_submitted"

#: Finding validation statuses a User may set via :func:`validate_finding`
#: (Kebutuhan 18.2 — exactly one of accepted/rejected/needs-revision; ``none``
#: is the untouched default and is not a User-settable transition).
_SETTABLE_FINDING_STATUSES: frozenset[FindingValidationStatus] = frozenset(
    {
        FindingValidationStatus.ACCEPTED,
        FindingValidationStatus.REJECTED,
        FindingValidationStatus.NEEDS_REVISION,
    }
)

#: Redline decisions a User may set via :func:`decide_redline` (Kebutuhan 18.3 —
#: exactly one of accepted/rejected; ``none`` is the untouched default).
_SETTABLE_REDLINE_DECISIONS: frozenset[RedlineDecision] = frozenset(
    {RedlineDecision.ACCEPTED, RedlineDecision.REJECTED}
)

#: Finding statuses that count a Finding as "validated" for the document's
#: "penuh" aggregate (Kebutuhan 18.6 — accepted OR rejected only).
_FULLY_VALIDATED_STATUSES: frozenset[str] = frozenset(
    {FindingValidationStatus.ACCEPTED.value, FindingValidationStatus.REJECTED.value}
)


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class ValidationWorkflowError(RuntimeError):
    """Base error for the Task 22.1 validation-workflow services."""


class FindingNotFoundError(ValidationWorkflowError):
    """Raised when an action targets a non-existent Finding."""

    def __init__(self, finding_id: uuid.UUID) -> None:
        super().__init__(f"Finding tidak ditemukan: {finding_id}")
        self.finding_id = finding_id


class RedlineNotFoundError(ValidationWorkflowError):
    """Raised when a decision targets a non-existent Redline."""

    def __init__(self, redline_id: uuid.UUID) -> None:
        super().__init__(f"Redline tidak ditemukan: {redline_id}")
        self.redline_id = redline_id


class InvalidValidationStatusError(ValidationWorkflowError):
    """Raised when a Finding validation status is not an allowed value (18.2)."""

    def __init__(self, status: str) -> None:
        allowed = ", ".join(s.value for s in _SETTABLE_FINDING_STATUSES)
        super().__init__(
            f"Status validasi tidak valid: {status!r}; harus salah satu dari "
            f"{allowed}"
        )
        self.status = status


class InvalidRedlineDecisionError(ValidationWorkflowError):
    """Raised when a Redline decision is not an allowed value (18.3)."""

    def __init__(self, decision: str) -> None:
        allowed = ", ".join(d.value for d in _SETTABLE_REDLINE_DECISIONS)
        super().__init__(
            f"Keputusan Redline tidak valid: {decision!r}; harus salah satu dari "
            f"{allowed}"
        )
        self.decision = decision


class ReasonTooLongError(ValidationWorkflowError):
    """Raised when a validation reason exceeds 2000 characters (18.2)."""

    def __init__(self, length: int) -> None:
        super().__init__(
            f"Alasan validasi melebihi {VALIDATION_REASON_MAX_LEN} karakter: "
            f"{length}"
        )
        self.length = length


class DomainNotPermittedError(ValidationWorkflowError):
    """Raised when the caller's team does not own the clause's domain (→ 403)."""

    def __init__(self, domain: str, allowed: list[str]) -> None:
        team = f"tim {domain}"
        super().__init__(
            f"Klausul ber-domain {domain} hanya dapat divalidasi oleh {team} "
            "atau Legal Officer / Legal Counsel."
        )
        self.domain = domain
        self.allowed = allowed


class FeedbackTooLongError(ValidationWorkflowError):
    """Raised when feedback exceeds 5000 characters (18.4)."""

    def __init__(self, length: int) -> None:
        super().__init__(
            f"Feedback melebihi {FEEDBACK_MAX_LEN} karakter: {length}"
        )
        self.length = length


# ---------------------------------------------------------------------------
# Result DTOs
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class FindingValidationResult:
    """Confirmation returned by :func:`validate_finding` (Kebutuhan 18.2, 18.6)."""

    finding_id: uuid.UUID
    contract_id: uuid.UUID | None
    previous_status: str
    validation_status: str
    validation_reason: str | None
    document_validation_status: str | None


@dataclass(frozen=True, slots=True)
class RedlineDecisionResult:
    """Confirmation returned by :func:`decide_redline` (Kebutuhan 18.3)."""

    redline_id: uuid.UUID
    previous_decision: str
    decision: str


@dataclass(frozen=True, slots=True)
class FeedbackResult:
    """Confirmation returned by :func:`submit_feedback` (Kebutuhan 18.4)."""

    finding_id: uuid.UUID
    feedback: str


# ---------------------------------------------------------------------------
# Lookup seams (injectable so the services stay fake-session friendly)
# ---------------------------------------------------------------------------


class FindingFetcher(Protocol):
    """Resolves a Finding by id (Kebutuhan 18.2, 18.4)."""

    def get(self, finding_id: uuid.UUID) -> Finding | None: ...


class SessionFindingFetcher:
    """Default :class:`FindingFetcher` backed by the caller's DB session."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def get(self, finding_id: uuid.UUID) -> Finding | None:
        return self._session.get(Finding, finding_id)


class RedlineFetcher(Protocol):
    """Resolves a Redline by id (Kebutuhan 18.3)."""

    def get(self, redline_id: uuid.UUID) -> Redline | None: ...


class SessionRedlineFetcher:
    """Default :class:`RedlineFetcher` backed by the caller's DB session."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def get(self, redline_id: uuid.UUID) -> Redline | None:
        return self._session.get(Redline, redline_id)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _ensure_domain_permitted(user: AuthenticatedUser | None, clause: object | None) -> None:
    """Reject a validation outside the caller's team domain (before any write).

    Only applies to a User action; internal calls without a User and records
    whose Clause cannot be resolved (detached test stubs) are not checked.
    """
    if user is None or clause is None:
        return
    domain = clause_domain_of(clause)
    if not can_validate_domain(user, domain):
        raise DomainNotPermittedError(domain, validation_domains(user))


def _clean_optional(raw: str | None) -> str | None:
    """Return a trimmed non-empty string, or ``None`` when absent/blank."""
    if raw is None:
        return None
    value = raw.strip()
    return value or None


def _actor_for(user: AuthenticatedUser | None) -> Actor:
    """Build an Audit_Log :class:`Actor` from the acting User (Kebutuhan 18.5).

    Records the User's id (when parseable as a UUID) and first held role so the
    event captures "identitas User, peran User" (Kebutuhan 18.5); falls back to
    the ``Validation_Workflow`` component so the event is always attributable.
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
    return Actor(user_id=user_uuid, role=role)


def _coerce_finding_status(raw: str) -> FindingValidationStatus:
    """Map a request string to a settable FindingValidationStatus (Kebutuhan 18.2).

    Rejects any value outside {accepted, rejected, needs-revision} (including
    the untouched ``none`` default) with :class:`InvalidValidationStatusError`.
    """
    try:
        status = FindingValidationStatus(raw)
    except ValueError as exc:
        raise InvalidValidationStatusError(raw) from exc
    if status not in _SETTABLE_FINDING_STATUSES:
        raise InvalidValidationStatusError(raw)
    return status


def _coerce_redline_decision(raw: str) -> RedlineDecision:
    """Map a request string to a settable RedlineDecision (Kebutuhan 18.3).

    Rejects any value outside {accepted, rejected} (including the untouched
    ``none`` default) with :class:`InvalidRedlineDecisionError`.
    """
    try:
        decision = RedlineDecision(raw)
    except ValueError as exc:
        raise InvalidRedlineDecisionError(raw) from exc
    if decision not in _SETTABLE_REDLINE_DECISIONS:
        raise InvalidRedlineDecisionError(raw)
    return decision


def _compute_document_validation_status(
    statuses: list[str],
) -> DocumentValidationStatus:
    """Aggregate per-Finding statuses into a document status (Kebutuhan 18.6).

    - ``menunggu`` — no Finding validated yet (all ``none``);
    - ``penuh`` — every Finding is accepted or rejected (needs-revision excluded);
    - ``sebagian`` — otherwise.

    An empty finding set (no findings yet) is treated as ``menunggu``: nothing
    has been validated.
    """
    if not statuses:
        return DocumentValidationStatus.MENUNGGU

    none_value = FindingValidationStatus.NONE.value
    if all(s == none_value for s in statuses):
        return DocumentValidationStatus.MENUNGGU
    if all(s in _FULLY_VALIDATED_STATUSES for s in statuses):
        return DocumentValidationStatus.PENUH
    return DocumentValidationStatus.SEBAGIAN


def _recompute_contract_validation_status(
    contract,  # noqa: ANN001 - ContractDocument (avoid import cycle in typing)
) -> DocumentValidationStatus:
    """Recompute and set ``contract.validation_status`` from its findings (18.6).

    Walks every Clause's Finding on the Contract_Document and derives the
    aggregate status. Clauses without a Finding do not contribute (there is
    nothing to validate for them yet). Returns the new status and sets it on the
    contract in place.
    """
    statuses: list[str] = []
    for clause in contract.clauses:
        finding = getattr(clause, "finding", None)
        if finding is not None:
            statuses.append(finding.validation_status)

    new_status = _compute_document_validation_status(statuses)
    contract.validation_status = new_status.value
    return new_status


# ---------------------------------------------------------------------------
# Kebutuhan 18.2, 18.5, 18.6 — validate a Finding
# ---------------------------------------------------------------------------


def validate_finding(
    session: Session,
    *,
    finding_id: uuid.UUID,
    status: str,
    reason: str | None = None,
    user: AuthenticatedUser | None = None,
    fetcher: FindingFetcher | None = None,
) -> FindingValidationResult:
    """Set a Finding's validation status + audit it, then recompute the doc status.

    Steps, in order:

    1. Validate ``status`` is exactly one of accepted/rejected/needs-revision
       (:class:`InvalidValidationStatusError`, mapped to **422**) and that
       ``reason`` (optional) is ≤2000 chars (:class:`ReasonTooLongError`, **422**)
       — before any read/write (Kebutuhan 18.2).
    2. Fetch the target Finding; raise :class:`FindingNotFoundError` (**404**)
       when absent — no state changes (Kebutuhan 18.7).
    3. Capture the previous ``validation_status`` for the audit snapshot, then
       set the new status + reason on the Finding (Kebutuhan 18.2). This
       transition is driven only by this User action (Kebutuhan 18.8).
    4. Recompute the parent Contract_Document's aggregate ``validation_status``
       from its findings (Kebutuhan 18.6).
    5. Append one Audit_Log entry recording the acting User, role, action,
       previous value, new value, and timestamp (Kebutuhan 18.5), then commit
       the mutation and the audit entry atomically.

    ``fetcher`` injects the by-id lookup; when omitted a
    :class:`SessionFindingFetcher` over ``session`` is used. If any step raises
    the transaction is rolled back and nothing is persisted.
    """
    new_status = _coerce_finding_status(status)

    clean_reason = _clean_optional(reason)
    if clean_reason is not None and len(clean_reason) > VALIDATION_REASON_MAX_LEN:
        raise ReasonTooLongError(len(clean_reason))

    active_fetcher = fetcher or SessionFindingFetcher(session)
    finding = active_fetcher.get(finding_id)
    if finding is None:
        raise FindingNotFoundError(finding_id)
    _ensure_domain_permitted(user, getattr(finding, "clause", None))

    previous_status = finding.validation_status
    previous_reason = finding.validation_reason

    finding.validation_status = new_status.value
    finding.validation_reason = clean_reason
    session.add(finding)

    # Recompute the aggregate document status from the parent contract's
    # findings (Kebutuhan 18.6). The relationship chain Finding → Clause →
    # Contract_Document gives the siblings; when it cannot be resolved (e.g. a
    # detached stub in a unit test) the document status is left unchanged.
    contract = None
    contract_id: uuid.UUID | None = None
    clause = getattr(finding, "clause", None)
    if clause is not None:
        contract = getattr(clause, "contract", None)
        contract_id = getattr(clause, "contract_id", None)

    document_status: str | None = None
    if contract is not None:
        document_status = _recompute_contract_validation_status(contract).value
        contract_id = getattr(contract, "id", contract_id)
        session.add(contract)

    append(
        session,
        AuditLogEntry(
            event_type=EVENT_FINDING_VALIDATED,
            actor=_actor_for(user),
            resource_ref=f"finding:{finding_id}",
            previous_value={
                "validation_status": previous_status,
                "validation_reason": previous_reason,
            },
            new_value={
                "validation_status": new_status.value,
                "validation_reason": clean_reason,
                "document_validation_status": document_status,
            },
        ),
    )
    session.commit()

    return FindingValidationResult(
        finding_id=finding_id,
        contract_id=contract_id,
        previous_status=previous_status,
        validation_status=new_status.value,
        validation_reason=clean_reason,
        document_validation_status=document_status,
    )


# ---------------------------------------------------------------------------
# Kebutuhan 18.3, 18.5 — decide a Redline
# ---------------------------------------------------------------------------


def decide_redline(
    session: Session,
    *,
    redline_id: uuid.UUID,
    decision: str,
    user: AuthenticatedUser | None = None,
    fetcher: RedlineFetcher | None = None,
) -> RedlineDecisionResult:
    """Set a Redline's decision (accepted/rejected) and audit it (18.3, 18.5).

    Steps, in order:

    1. Validate ``decision`` is exactly one of accepted/rejected
       (:class:`InvalidRedlineDecisionError`, **422**) before any read/write
       (Kebutuhan 18.3).
    2. Fetch the target Redline; raise :class:`RedlineNotFoundError` (**404**)
       when absent — no state changes (Kebutuhan 18.7).
    3. Capture the previous decision, set the new one (Kebutuhan 18.3). This
       transition is driven only by this User action (Kebutuhan 18.8).
    4. Append one Audit_Log entry recording the acting User, role, action,
       previous value, new value, and timestamp (Kebutuhan 18.5), then commit
       atomically.

    ``fetcher`` injects the by-id lookup; when omitted a
    :class:`SessionRedlineFetcher` over ``session`` is used. If any step raises
    the transaction is rolled back.
    """
    new_decision = _coerce_redline_decision(decision)

    active_fetcher = fetcher or SessionRedlineFetcher(session)
    redline = active_fetcher.get(redline_id)
    if redline is None:
        raise RedlineNotFoundError(redline_id)
    _ensure_domain_permitted(user, getattr(redline, "clause", None))

    previous_decision = redline.decision
    redline.decision = new_decision.value
    session.add(redline)

    append(
        session,
        AuditLogEntry(
            event_type=EVENT_REDLINE_DECIDED,
            actor=_actor_for(user),
            resource_ref=f"redline:{redline_id}",
            previous_value={"decision": previous_decision},
            new_value={"decision": new_decision.value},
        ),
    )
    session.commit()

    return RedlineDecisionResult(
        redline_id=redline_id,
        previous_decision=previous_decision,
        decision=new_decision.value,
    )


# ---------------------------------------------------------------------------
# Kebutuhan 18.4, 18.5 — submit feedback on a Finding
# ---------------------------------------------------------------------------


def submit_feedback(
    session: Session,
    *,
    finding_id: uuid.UUID,
    text: str,
    user: AuthenticatedUser | None = None,
    fetcher: FindingFetcher | None = None,
) -> FeedbackResult:
    """Persist textual feedback on a Finding and audit it (Kebutuhan 18.4, 18.5).

    Steps, in order:

    1. Validate ``text`` is non-empty and ≤5000 chars
       (:class:`FeedbackTooLongError`, **422**; blank → **422**) before any
       read/write (Kebutuhan 18.4).
    2. Fetch the target Finding; raise :class:`FindingNotFoundError` (**404**)
       when absent — no state changes (Kebutuhan 18.7).
    3. Persist the feedback so it is available as input for review-quality
       improvement (Kebutuhan 18.4).
    4. Append one Audit_Log entry recording the acting User, role, action,
       previous value, new value, and timestamp (Kebutuhan 18.5), then commit
       atomically.

    ``fetcher`` injects the by-id lookup; when omitted a
    :class:`SessionFindingFetcher` over ``session`` is used. If any step raises
    the transaction is rolled back.
    """
    clean_text = _clean_optional(text)
    if clean_text is None:
        raise ValidationWorkflowError("feedback wajib diisi")
    if len(clean_text) > FEEDBACK_MAX_LEN:
        raise FeedbackTooLongError(len(clean_text))

    active_fetcher = fetcher or SessionFindingFetcher(session)
    finding = active_fetcher.get(finding_id)
    if finding is None:
        raise FindingNotFoundError(finding_id)

    previous_feedback = finding.feedback
    finding.feedback = clean_text
    session.add(finding)

    append(
        session,
        AuditLogEntry(
            event_type=EVENT_FINDING_FEEDBACK,
            actor=_actor_for(user),
            resource_ref=f"finding:{finding_id}",
            previous_value={"feedback": previous_feedback},
            new_value={"feedback": clean_text},
        ),
    )
    session.commit()

    return FeedbackResult(finding_id=finding_id, feedback=clean_text)


__all__ = [
    "EVENT_FINDING_FEEDBACK",
    "EVENT_FINDING_VALIDATED",
    "EVENT_REDLINE_DECIDED",
    "DomainNotPermittedError",
    "FeedbackResult",
    "FeedbackTooLongError",
    "FindingFetcher",
    "FindingNotFoundError",
    "FindingValidationResult",
    "InvalidRedlineDecisionError",
    "InvalidValidationStatusError",
    "ReasonTooLongError",
    "RedlineDecisionResult",
    "RedlineFetcher",
    "RedlineNotFoundError",
    "SessionFindingFetcher",
    "SessionRedlineFetcher",
    "ValidationWorkflowError",
    "decide_redline",
    "submit_feedback",
    "validate_finding",
]
