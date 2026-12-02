"""Tests for the multi-team Validation Workflow (Task 22.1, Kebutuhan 18).

Covers the service logic (``app.services.validation_workflow``) and the HTTP
endpoints (``app.api.validation``) for the write slice of the *Validation
Workflow Multi-Tim* component (design.md §16):

Requirements under test
-----------------------
- **18.2** — a Legal/Finance/Tax User marks a Finding with exactly one of
  accepted/rejected/needs-revision, plus an optional reason ≤2000 chars.
- **18.3** — a User accepts/rejects a proposed Redline (exactly one).
- **18.4** — a User submits feedback ≤5000 chars, persisted for review-quality.
- **18.5** — every action records the User, role, action, previous value, new
  value, and timestamp to the append-only Audit_Log.
- **18.6** — the Contract_Document's aggregate validation status is exactly one
  of menunggu / sebagian / penuh (penuh only when every Finding is accepted or
  rejected).
- **18.7** — an unauthenticated / unassigned User is rejected without changing
  the validation or Redline state.
- **18.8** — status transitions are triggered only by User action; the
  Analysis_Engine never sets a validation status automatically.

Environment note
----------------
These tests require neither a live PostgreSQL nor any network. The ORM models
use PostgreSQL-specific column types, so the services are exercised with a
lightweight fake ``Session`` plus injectable fake lookup seams (the Task 13.2
style), and the shared :func:`app.services.audit_log.append` write path. The
endpoints are driven with ``TestClient`` using FastAPI dependency overrides for
the DB session and auth backend.
"""

from __future__ import annotations

import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.validation import (
    findings_router as validation_findings_router,
)
from app.api.validation import (
    redlines_router as validation_redlines_router,
)
from app.auth import (
    AUTH_REQUIRED_MESSAGE,
    INSUFFICIENT_AUTHORIZATION_MESSAGE,
    get_auth_backend,
)
from app.auth.dependencies import StaticTokenAuthBackend, build_authenticated_user
from app.db import get_db
from app.models.audit_log import AuditLog
from app.models.enums import (
    DocumentValidationStatus,
    FindingValidationStatus,
    RedlineDecision,
    UserRole,
)
from app.services.validation_workflow import (
    EVENT_FINDING_FEEDBACK,
    EVENT_FINDING_VALIDATED,
    EVENT_REDLINE_DECIDED,
    FeedbackTooLongError,
    FindingNotFoundError,
    InvalidRedlineDecisionError,
    InvalidValidationStatusError,
    ReasonTooLongError,
    RedlineNotFoundError,
    ValidationWorkflowError,
    _compute_document_validation_status,
    decide_redline,
    submit_feedback,
    validate_finding,
)

# ---------------------------------------------------------------------------
# Test doubles
# ---------------------------------------------------------------------------


class _FakeSession:
    """Records add/flush/commit and simulates server-generated ids."""

    def __init__(self) -> None:
        self.added: list[object] = []
        self.flushed = 0
        self.committed = 0
        self.rolled_back = 0

    def add(self, obj: object) -> None:
        if obj not in self.added:
            self.added.append(obj)

    def flush(self) -> None:
        self.flushed += 1
        for obj in self.added:
            if getattr(obj, "id", None) is None:
                obj.id = uuid.uuid4()

    def commit(self) -> None:
        self.committed += 1

    def rollback(self) -> None:
        self.rolled_back += 1

    @property
    def audit_entries(self) -> list[AuditLog]:
        return [o for o in self.added if isinstance(o, AuditLog)]


class _FakeContract:
    """Minimal stand-in for a ContractDocument with clauses/findings."""

    def __init__(self, *, contract_id: uuid.UUID | None = None) -> None:
        self.id = contract_id or uuid.uuid4()
        self.validation_status = DocumentValidationStatus.MENUNGGU.value
        self.clauses: list[_FakeClause] = []


class _FakeClause:
    """Minimal stand-in for a Clause linked to its Contract + Finding."""

    def __init__(self, *, contract: _FakeContract) -> None:
        self.id = uuid.uuid4()
        self.contract = contract
        self.contract_id = contract.id
        self.finding: _FakeFinding | None = None
        contract.clauses.append(self)


class _FakeFinding:
    """Minimal stand-in for a Finding (the service only touches these fields)."""

    def __init__(
        self,
        *,
        finding_id: uuid.UUID | None = None,
        clause: _FakeClause | None = None,
        validation_status: str = FindingValidationStatus.NONE.value,
        validation_reason: str | None = None,
        feedback: str | None = None,
    ) -> None:
        self.id = finding_id or uuid.uuid4()
        self.clause = clause
        self.validation_status = validation_status
        self.validation_reason = validation_reason
        self.feedback = feedback
        if clause is not None:
            clause.finding = self


class _FakeRedline:
    """Minimal stand-in for a Redline (the service only touches ``decision``)."""

    def __init__(
        self,
        *,
        redline_id: uuid.UUID | None = None,
        decision: str = RedlineDecision.NONE.value,
    ) -> None:
        self.id = redline_id or uuid.uuid4()
        self.decision = decision


class _FakeFindingFetcher:
    def __init__(self, finding: _FakeFinding | None) -> None:
        self._finding = finding

    def get(self, finding_id: uuid.UUID):
        if self._finding is None:
            return None
        return self._finding if self._finding.id == finding_id else None


class _FakeRedlineFetcher:
    def __init__(self, redline: _FakeRedline | None) -> None:
        self._redline = redline

    def get(self, redline_id: uuid.UUID):
        if self._redline is None:
            return None
        return self._redline if self._redline.id == redline_id else None


def _legal_user():
    return build_authenticated_user(
        auth_identity="legal@corp",
        roles=[UserRole.LEGAL_REVIEWER],
        user_id=str(uuid.uuid4()),
    )


def _single_finding_contract():
    """A contract with one clause + one unvalidated finding."""
    contract = _FakeContract()
    clause = _FakeClause(contract=contract)
    finding = _FakeFinding(clause=clause)
    return contract, finding


# ===========================================================================
# Service — validate_finding (Kebutuhan 18.2, 18.5, 18.6)
# ===========================================================================


def test_validate_finding_sets_status_reason_and_audits():
    session = _FakeSession()
    contract, finding = _single_finding_contract()
    user = _legal_user()

    result = validate_finding(
        session,
        finding_id=finding.id,
        status="accepted",
        reason="Sesuai regulasi.",
        user=user,
        fetcher=_FakeFindingFetcher(finding),
    )

    assert result.validation_status == "accepted"
    assert result.validation_reason == "Sesuai regulasi."
    assert result.previous_status == FindingValidationStatus.NONE.value
    assert finding.validation_status == "accepted"
    assert finding.validation_reason == "Sesuai regulasi."

    # The single finding is now accepted → document fully validated (18.6).
    assert result.document_validation_status == DocumentValidationStatus.PENUH.value
    assert contract.validation_status == DocumentValidationStatus.PENUH.value

    # One audit entry with previous/new snapshots and the acting role (18.5).
    entries = [
        e for e in session.audit_entries if e.event_type == EVENT_FINDING_VALIDATED
    ]
    assert len(entries) == 1
    entry = entries[0]
    assert entry.resource_ref == f"finding:{finding.id}"
    assert entry.previous_value["validation_status"] == FindingValidationStatus.NONE.value
    assert entry.new_value["validation_status"] == "accepted"
    assert entry.new_value["document_validation_status"] == DocumentValidationStatus.PENUH.value
    assert entry.actor_role == UserRole.LEGAL_REVIEWER.value
    assert session.committed == 1


@pytest.mark.parametrize("status_value", ["accepted", "rejected", "needs-revision"])
def test_validate_finding_accepts_all_user_settable_statuses(status_value):
    session = _FakeSession()
    _contract, finding = _single_finding_contract()

    result = validate_finding(
        session,
        finding_id=finding.id,
        status=status_value,
        user=_legal_user(),
        fetcher=_FakeFindingFetcher(finding),
    )
    assert result.validation_status == status_value
    assert finding.validation_status == status_value


@pytest.mark.parametrize("bad_status", ["none", "approved", "", "ACCEPTED"])
def test_validate_finding_rejects_invalid_status_no_write(bad_status):
    """Invalid status (incl. the untouched ``none``) → error, nothing persisted."""
    session = _FakeSession()
    _contract, finding = _single_finding_contract()

    with pytest.raises(InvalidValidationStatusError):
        validate_finding(
            session,
            finding_id=finding.id,
            status=bad_status,
            fetcher=_FakeFindingFetcher(finding),
        )
    assert finding.validation_status == FindingValidationStatus.NONE.value
    assert session.audit_entries == []
    assert session.committed == 0


def test_validate_finding_rejects_over_length_reason():
    session = _FakeSession()
    _contract, finding = _single_finding_contract()

    with pytest.raises(ReasonTooLongError):
        validate_finding(
            session,
            finding_id=finding.id,
            status="accepted",
            reason="x" * 2001,
            fetcher=_FakeFindingFetcher(finding),
        )
    assert finding.validation_status == FindingValidationStatus.NONE.value
    assert session.committed == 0


def test_validate_finding_unknown_finding_raises_no_write():
    session = _FakeSession()
    with pytest.raises(FindingNotFoundError):
        validate_finding(
            session,
            finding_id=uuid.uuid4(),
            status="accepted",
            fetcher=_FakeFindingFetcher(None),
        )
    assert session.audit_entries == []
    assert session.committed == 0


def test_validate_finding_partial_then_full_document_status():
    """Two findings: validating one → sebagian; both accepted/rejected → penuh (18.6)."""
    session = _FakeSession()
    contract = _FakeContract()
    clause_a = _FakeClause(contract=contract)
    clause_b = _FakeClause(contract=contract)
    finding_a = _FakeFinding(clause=clause_a)
    finding_b = _FakeFinding(clause=clause_b)

    r1 = validate_finding(
        session,
        finding_id=finding_a.id,
        status="accepted",
        fetcher=_FakeFindingFetcher(finding_a),
    )
    assert r1.document_validation_status == DocumentValidationStatus.SEBAGIAN.value
    assert contract.validation_status == DocumentValidationStatus.SEBAGIAN.value

    r2 = validate_finding(
        session,
        finding_id=finding_b.id,
        status="rejected",
        fetcher=_FakeFindingFetcher(finding_b),
    )
    assert r2.document_validation_status == DocumentValidationStatus.PENUH.value
    assert contract.validation_status == DocumentValidationStatus.PENUH.value


def test_needs_revision_does_not_count_as_fully_validated():
    """needs-revision keeps the document at sebagian, never penuh (18.6)."""
    session = _FakeSession()
    _contract, finding = _single_finding_contract()

    result = validate_finding(
        session,
        finding_id=finding.id,
        status="needs-revision",
        fetcher=_FakeFindingFetcher(finding),
    )
    assert result.document_validation_status == DocumentValidationStatus.SEBAGIAN.value


# ===========================================================================
# Service — _compute_document_validation_status (Kebutuhan 18.6)
# ===========================================================================


def test_compute_document_status_aggregation_rules():
    none = FindingValidationStatus.NONE.value
    acc = FindingValidationStatus.ACCEPTED.value
    rej = FindingValidationStatus.REJECTED.value
    rev = FindingValidationStatus.NEEDS_REVISION.value

    # No findings or all untouched → menunggu.
    assert _compute_document_validation_status([]) is DocumentValidationStatus.MENUNGGU
    assert (
        _compute_document_validation_status([none, none])
        is DocumentValidationStatus.MENUNGGU
    )
    # Every finding accepted/rejected → penuh.
    assert (
        _compute_document_validation_status([acc, rej])
        is DocumentValidationStatus.PENUH
    )
    # A needs-revision in the mix is never penuh → sebagian.
    assert (
        _compute_document_validation_status([acc, rev])
        is DocumentValidationStatus.SEBAGIAN
    )
    # Some validated, some untouched → sebagian.
    assert (
        _compute_document_validation_status([acc, none])
        is DocumentValidationStatus.SEBAGIAN
    )


# ===========================================================================
# Service — decide_redline (Kebutuhan 18.3, 18.5)
# ===========================================================================


@pytest.mark.parametrize("decision", ["accepted", "rejected"])
def test_decide_redline_sets_decision_and_audits(decision):
    session = _FakeSession()
    redline = _FakeRedline()

    result = decide_redline(
        session,
        redline_id=redline.id,
        decision=decision,
        user=_legal_user(),
        fetcher=_FakeRedlineFetcher(redline),
    )

    assert result.decision == decision
    assert result.previous_decision == RedlineDecision.NONE.value
    assert redline.decision == decision

    entries = [
        e for e in session.audit_entries if e.event_type == EVENT_REDLINE_DECIDED
    ]
    assert len(entries) == 1
    assert entries[0].resource_ref == f"redline:{redline.id}"
    assert entries[0].new_value["decision"] == decision
    assert session.committed == 1


@pytest.mark.parametrize("bad_decision", ["none", "maybe", "", "ACCEPTED"])
def test_decide_redline_rejects_invalid_decision_no_write(bad_decision):
    session = _FakeSession()
    redline = _FakeRedline()

    with pytest.raises(InvalidRedlineDecisionError):
        decide_redline(
            session,
            redline_id=redline.id,
            decision=bad_decision,
            fetcher=_FakeRedlineFetcher(redline),
        )
    assert redline.decision == RedlineDecision.NONE.value
    assert session.committed == 0


def test_decide_redline_unknown_raises_no_write():
    session = _FakeSession()
    with pytest.raises(RedlineNotFoundError):
        decide_redline(
            session,
            redline_id=uuid.uuid4(),
            decision="accepted",
            fetcher=_FakeRedlineFetcher(None),
        )
    assert session.committed == 0


# ===========================================================================
# Service — submit_feedback (Kebutuhan 18.4, 18.5)
# ===========================================================================


def test_submit_feedback_persists_and_audits():
    session = _FakeSession()
    _contract, finding = _single_finding_contract()

    result = submit_feedback(
        session,
        finding_id=finding.id,
        text="Perlu klarifikasi definisi pihak.",
        user=_legal_user(),
        fetcher=_FakeFindingFetcher(finding),
    )

    assert result.feedback == "Perlu klarifikasi definisi pihak."
    assert finding.feedback == "Perlu klarifikasi definisi pihak."

    entries = [
        e for e in session.audit_entries if e.event_type == EVENT_FINDING_FEEDBACK
    ]
    assert len(entries) == 1
    assert entries[0].resource_ref == f"finding:{finding.id}"
    assert entries[0].new_value["feedback"] == "Perlu klarifikasi definisi pihak."
    assert session.committed == 1


def test_submit_feedback_rejects_over_length_no_write():
    session = _FakeSession()
    _contract, finding = _single_finding_contract()

    with pytest.raises(FeedbackTooLongError):
        submit_feedback(
            session,
            finding_id=finding.id,
            text="x" * 5001,
            fetcher=_FakeFindingFetcher(finding),
        )
    assert finding.feedback is None
    assert session.committed == 0


def test_submit_feedback_rejects_blank_no_write():
    session = _FakeSession()
    _contract, finding = _single_finding_contract()

    with pytest.raises(ValidationWorkflowError):
        submit_feedback(
            session,
            finding_id=finding.id,
            text="   ",
            fetcher=_FakeFindingFetcher(finding),
        )
    assert finding.feedback is None
    assert session.committed == 0


def test_submit_feedback_unknown_finding_raises_no_write():
    session = _FakeSession()
    with pytest.raises(FindingNotFoundError):
        submit_feedback(
            session,
            finding_id=uuid.uuid4(),
            text="halo",
            fetcher=_FakeFindingFetcher(None),
        )
    assert session.committed == 0


# ===========================================================================
# Endpoint tests — mount the validation routers with fakes
# ===========================================================================


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def validation_api():
    """Mount the validation routers, routing the services through fake fetchers.

    A Legal User assigned to ``finding:<fid>`` and ``redline:<rid>`` is
    registered so scoped authorization (Kebutuhan 18.1) allows the actions; an
    unassigned Legal User and an unprivileged Business/Procurement user are
    registered to exercise the 403 paths (Kebutuhan 18.7).
    """
    import app.api.validation as endpoint_mod

    session = _FakeSession()
    contract, finding = _single_finding_contract()
    redline = _FakeRedline()

    real_validate = endpoint_mod.validate_finding
    real_feedback = endpoint_mod.submit_feedback
    real_decide = endpoint_mod.decide_redline

    def _validate(db, *, finding_id, status, reason=None, user=None):
        fetcher = _FakeFindingFetcher(finding if finding_id == finding.id else None)
        return real_validate(
            db,
            finding_id=finding_id,
            status=status,
            reason=reason,
            user=user,
            fetcher=fetcher,
        )

    def _feedback(db, *, finding_id, text, user=None):
        fetcher = _FakeFindingFetcher(finding if finding_id == finding.id else None)
        return real_feedback(
            db, finding_id=finding_id, text=text, user=user, fetcher=fetcher
        )

    def _decide(db, *, redline_id, decision, user=None):
        fetcher = _FakeRedlineFetcher(redline if redline_id == redline.id else None)
        return real_decide(
            db, redline_id=redline_id, decision=decision, user=user, fetcher=fetcher
        )

    endpoint_mod.validate_finding = _validate
    endpoint_mod.submit_feedback = _feedback
    endpoint_mod.decide_redline = _decide

    backend = StaticTokenAuthBackend()
    backend.register(
        "legal-token",
        build_authenticated_user(
            auth_identity="legal@corp",
            roles=[UserRole.LEGAL_REVIEWER],
            assignments=[f"finding:{finding.id}", f"redline:{redline.id}"],
            user_id=str(uuid.uuid4()),
        ),
    )
    backend.register(
        "legal-unassigned-token",
        build_authenticated_user(
            auth_identity="legal2@corp",
            roles=[UserRole.LEGAL_REVIEWER],
            user_id=str(uuid.uuid4()),
        ),
    )
    backend.register(
        "biz-token",
        build_authenticated_user(
            auth_identity="biz@corp", roles=[UserRole.BUSINESS_PROCUREMENT]
        ),
    )

    app = FastAPI()
    app.include_router(validation_findings_router)
    app.include_router(validation_redlines_router)
    app.dependency_overrides[get_db] = lambda: session
    app.dependency_overrides[get_auth_backend] = lambda: backend

    client = TestClient(app)
    try:
        yield client, session, contract, finding, redline
    finally:
        endpoint_mod.validate_finding = real_validate
        endpoint_mod.submit_feedback = real_feedback
        endpoint_mod.decide_redline = real_decide


# -- POST /findings/{id}/validation ----------------------------------------


def test_endpoint_validate_success(validation_api):
    client, session, contract, finding, _ = validation_api
    resp = client.post(
        f"/findings/{finding.id}/validation",
        headers=_auth("legal-token"),
        json={"status": "accepted", "reason": "ok"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["validation_status"] == "accepted"
    assert body["document_validation_status"] == DocumentValidationStatus.PENUH.value
    assert finding.validation_status == "accepted"
    assert any(
        e.event_type == EVENT_FINDING_VALIDATED for e in session.audit_entries
    )


def test_endpoint_validate_invalid_status_422(validation_api):
    client, session, _c, finding, _ = validation_api
    resp = client.post(
        f"/findings/{finding.id}/validation",
        headers=_auth("legal-token"),
        json={"status": "approved"},
    )
    assert resp.status_code == 422
    assert session.committed == 0


def test_endpoint_validate_unknown_finding_404(validation_api):
    """A caller assigned to an id that has no backing Finding → 404 (not 403)."""
    client, session, *_ = validation_api
    app = client.app
    backend = app.dependency_overrides[get_auth_backend]()
    missing_id = uuid.uuid4()
    backend.register(
        "legal-missing-token",
        build_authenticated_user(
            auth_identity="legal3@corp",
            roles=[UserRole.LEGAL_REVIEWER],
            assignments=[f"finding:{missing_id}"],
            user_id=str(uuid.uuid4()),
        ),
    )
    resp = client.post(
        f"/findings/{missing_id}/validation",
        headers=_auth("legal-missing-token"),
        json={"status": "accepted"},
    )
    assert resp.status_code == 404
    assert session.committed == 0


def test_endpoint_validate_unauthenticated_401_state_unchanged(validation_api):
    client, session, _c, finding, _ = validation_api
    resp = client.post(
        f"/findings/{finding.id}/validation",
        json={"status": "accepted"},
    )
    assert resp.status_code == 401
    assert resp.json()["detail"] == AUTH_REQUIRED_MESSAGE
    assert finding.validation_status == FindingValidationStatus.NONE.value
    assert session.committed == 0


def test_endpoint_validate_unassigned_403_state_unchanged(validation_api):
    """A Legal user not assigned to this finding → 403, no state change (18.7)."""
    client, session, _c, finding, _ = validation_api
    resp = client.post(
        f"/findings/{finding.id}/validation",
        headers=_auth("legal-unassigned-token"),
        json={"status": "accepted"},
    )
    assert resp.status_code == 403
    assert resp.json()["detail"] == INSUFFICIENT_AUTHORIZATION_MESSAGE
    assert finding.validation_status == FindingValidationStatus.NONE.value
    assert session.committed == 0


def test_endpoint_validate_unprivileged_role_403(validation_api):
    client, session, _c, finding, _ = validation_api
    resp = client.post(
        f"/findings/{finding.id}/validation",
        headers=_auth("biz-token"),
        json={"status": "accepted"},
    )
    assert resp.status_code == 403
    assert finding.validation_status == FindingValidationStatus.NONE.value
    assert session.committed == 0


# -- POST /findings/{id}/feedback ------------------------------------------


def test_endpoint_feedback_success(validation_api):
    client, session, _c, finding, _ = validation_api
    resp = client.post(
        f"/findings/{finding.id}/feedback",
        headers=_auth("legal-token"),
        json={"text": "mohon tinjau ulang"},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["feedback"] == "mohon tinjau ulang"
    assert finding.feedback == "mohon tinjau ulang"
    assert any(
        e.event_type == EVENT_FINDING_FEEDBACK for e in session.audit_entries
    )


def test_endpoint_feedback_blank_422(validation_api):
    client, session, _c, finding, _ = validation_api
    resp = client.post(
        f"/findings/{finding.id}/feedback",
        headers=_auth("legal-token"),
        json={"text": "   "},
    )
    assert resp.status_code == 422
    assert finding.feedback is None
    assert session.committed == 0


def test_endpoint_feedback_unassigned_403(validation_api):
    client, session, _c, finding, _ = validation_api
    resp = client.post(
        f"/findings/{finding.id}/feedback",
        headers=_auth("legal-unassigned-token"),
        json={"text": "hi"},
    )
    assert resp.status_code == 403
    assert finding.feedback is None
    assert session.committed == 0


# -- POST /redlines/{id}/decision ------------------------------------------


def test_endpoint_decide_success(validation_api):
    client, session, _c, _f, redline = validation_api
    resp = client.post(
        f"/redlines/{redline.id}/decision",
        headers=_auth("legal-token"),
        json={"decision": "rejected"},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["decision"] == "rejected"
    assert redline.decision == "rejected"
    assert any(
        e.event_type == EVENT_REDLINE_DECIDED for e in session.audit_entries
    )


def test_endpoint_decide_invalid_422(validation_api):
    client, session, _c, _f, redline = validation_api
    resp = client.post(
        f"/redlines/{redline.id}/decision",
        headers=_auth("legal-token"),
        json={"decision": "needs-revision"},
    )
    assert resp.status_code == 422
    assert redline.decision == RedlineDecision.NONE.value
    assert session.committed == 0


def test_endpoint_decide_unknown_404(validation_api):
    """A caller assigned to an id that has no backing Redline → 404 (not 403)."""
    client, session, *_ = validation_api
    app = client.app
    backend = app.dependency_overrides[get_auth_backend]()
    missing_id = uuid.uuid4()
    backend.register(
        "legal-missing-redline-token",
        build_authenticated_user(
            auth_identity="legal4@corp",
            roles=[UserRole.LEGAL_REVIEWER],
            assignments=[f"redline:{missing_id}"],
            user_id=str(uuid.uuid4()),
        ),
    )
    resp = client.post(
        f"/redlines/{missing_id}/decision",
        headers=_auth("legal-missing-redline-token"),
        json={"decision": "accepted"},
    )
    assert resp.status_code == 404
    assert session.committed == 0


def test_endpoint_decide_unassigned_403_state_unchanged(validation_api):
    client, session, _c, _f, redline = validation_api
    resp = client.post(
        f"/redlines/{redline.id}/decision",
        headers=_auth("legal-unassigned-token"),
        json={"decision": "accepted"},
    )
    assert resp.status_code == 403
    assert redline.decision == RedlineDecision.NONE.value
    assert session.committed == 0
