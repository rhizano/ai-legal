"""Tests for the Approval Summary (Task 23.1, Kebutuhan 17).

Covers the service logic (``app.services.approval_summary``) and the HTTP
endpoints (``app.api.approval``) for the **Approval Summary** component
(design.md §14):

Requirements under test
-----------------------
- **17.1** — the summary lists key terms / obligations, the risks naming every
  Red_Flag and Yellow_Flag Clause, deviations from standard practice, and the
  outstanding (unresolved) items.
- **17.2** — the summary lists the Clause count for each of Red/Yellow/Green,
  and those counts conserve the number of evaluated Clauses (Property 17).
- **17.3** — each risk item references its Clause and, where available, its
  Citation.
- **17.4** — the summary lists the proposed Redlines, or an explicit statement
  that there are none.
- **17.5** — an approver's decision is recorded as exactly one of
  disetujui / ditolak / diminta revisi.
- **17.6** — the decision, approver identity, and timestamp are written to the
  append-only Audit_Log.
- **17.7** — every summary carries the advisory notice.

Environment note
----------------
These tests require neither a live PostgreSQL nor any network. The ORM models
use PostgreSQL-specific column types, so the service is exercised with a
lightweight fake ``Session`` plus injectable fake lookup seams, and the shared
:func:`app.services.audit_log.append` write path. The endpoints are driven with
``TestClient`` using FastAPI dependency overrides for the DB session and auth
backend (the Task 22.1 style).
"""

from __future__ import annotations

import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.approval import router as approval_router
from app.auth import (
    AUTH_REQUIRED_MESSAGE,
    INSUFFICIENT_AUTHORIZATION_MESSAGE,
    get_auth_backend,
)
from app.auth.dependencies import StaticTokenAuthBackend, build_authenticated_user
from app.db import get_db
from app.models.audit_log import AuditLog
from app.models.enums import (
    ClauseType,
    FindingValidationStatus,
    RiskClassification,
    UserRole,
)
from app.services.approval_summary import (
    ADVISORY_NOTICE,
    EVENT_APPROVAL_DECISION,
    NO_REDLINES_STATEMENT,
    ApprovalDecision,
    ApprovalIncompleteError,
    ContractNotAnalyzedError,
    ContractNotFoundError,
    build_approval_summary,
    record_decision,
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
    def get(self, model, key):
        # Endpoint reads the Contract_Document name for the response.
        return self.contract if getattr(self, "contract", None) is not None and self.contract.id == key else None

    @property
    def audit_entries(self) -> list[AuditLog]:
        return [o for o in self.added if isinstance(o, AuditLog)]


class _FakeCitation:
    def __init__(
        self,
        *,
        redline_id: uuid.UUID | None = None,
        jenis_peraturan: str = "UU",
        nomor: str = "11",
        tahun: int = 2020,
        pasal: str = "5",
        ayat: str | None = "1",
        status_flag: str | None = None,
    ) -> None:
        self.id = uuid.uuid4()
        self.redline_id = redline_id
        self.jenis_peraturan = jenis_peraturan
        self.nomor = nomor
        self.tahun = tahun
        self.pasal = pasal
        self.ayat = ayat
        self.status_flag = status_flag


class _FakeRedline:
    def __init__(
        self,
        *,
        original_text: str = "teks asli",
        proposed_text: str = "teks usulan",
        no_legal_basis: bool = False,
        decision: str = "none",
        citations: list[_FakeCitation] | None = None,
    ) -> None:
        self.id = uuid.uuid4()
        self.original_text = original_text
        self.proposed_text = proposed_text
        self.no_legal_basis = no_legal_basis
        self.decision = decision
        self.citations = citations or []


class _FakeFinding:
    def __init__(
        self,
        *,
        risk_classification: str,
        no_legal_basis: bool = False,
        evaluation_error: bool = False,
        validation_status: str = FindingValidationStatus.NONE.value,
        citations: list[_FakeCitation] | None = None,
    ) -> None:
        self.id = uuid.uuid4()
        self.risk_classification = risk_classification
        self.no_legal_basis = no_legal_basis
        self.evaluation_error = evaluation_error
        self.validation_status = validation_status
        self.citations = citations or []


class _FakeClause:
    def __init__(
        self,
        *,
        order_index: int,
        clause_type: str,
        text: str = "isi clause",
        finding: _FakeFinding | None = None,
        redlines: list[_FakeRedline] | None = None,
    ) -> None:
        self.id = uuid.uuid4()
        self.order_index = order_index
        self.clause_type = clause_type
        self.node_path = f"/body/clause[{order_index}]"
        self.text = text
        self.finding = finding
        self.redlines = redlines or []


class _FakeContract:
    def __init__(self, *, clauses: list[_FakeClause] | None = None) -> None:
        self.id = uuid.uuid4()
        self.nama_file = "kontrak.docx"
        self.clauses = clauses or []
        self.completed_timestamp = None
        self.review_status = None


class _FakeContractFetcher:
    def __init__(self, contract: _FakeContract | None) -> None:
        self._contract = contract

    def get(self, contract_id: uuid.UUID):
        if self._contract is None:
            return None
        return self._contract if self._contract.id == contract_id else None


# ---------------------------------------------------------------------------
# Builders
# ---------------------------------------------------------------------------


def _analysed_contract() -> _FakeContract:
    """A contract with a Red, a Yellow and a Green clause, plus one Redline.

    - clause 0: Confidentiality, Red_Flag, grounded (one Citation), unvalidated
      → risk item + outstanding; its Redline carries a Citation.
    - clause 1: Unclassified, Yellow_Flag, no legal basis, accepted
      → risk item + deviation (non-standard type), not outstanding.
    - clause 2: Termination, Green_Flag → neither risk nor outstanding; key term.
    """
    red_finding = _FakeFinding(
        risk_classification=RiskClassification.RED_FLAG.value,
        citations=[_FakeCitation(pasal="7")],
    )
    red_redline = _FakeRedline(citations=[_FakeCitation(redline_id=None, pasal="7")])
    clause_red = _FakeClause(
        order_index=0,
        clause_type=ClauseType.CONFIDENTIALITY.value,
        finding=red_finding,
        redlines=[red_redline],
    )

    yellow_finding = _FakeFinding(
        risk_classification=RiskClassification.YELLOW_FLAG.value,
        no_legal_basis=True,
        validation_status=FindingValidationStatus.ACCEPTED.value,
    )
    clause_yellow = _FakeClause(
        order_index=1,
        clause_type=ClauseType.UNCLASSIFIED.value,
        finding=yellow_finding,
    )

    green_finding = _FakeFinding(
        risk_classification=RiskClassification.GREEN_FLAG.value,
    )
    clause_green = _FakeClause(
        order_index=2,
        clause_type=ClauseType.TERMINATION.value,
        finding=green_finding,
    )

    return _FakeContract(clauses=[clause_red, clause_yellow, clause_green])


def _settled_contract() -> _FakeContract:
    """Same shape as :func:`_analysed_contract`, with every Finding and Redline
    accepted or rejected, so the review is complete and approval is allowed."""
    contract = _analysed_contract()
    for clause in contract.clauses:
        clause.finding.validation_status = FindingValidationStatus.ACCEPTED.value
        for redline in clause.redlines:
            redline.decision = "accepted"
    return contract


def _approver_user():
    return build_authenticated_user(
        auth_identity="counsel@corp",
        roles=[UserRole.LEGAL_COUNSEL],
        user_id=str(uuid.uuid4()),
    )


# ===========================================================================
# Service — build_approval_summary (Kebutuhan 17.1–17.4, 17.7)
# ===========================================================================


def test_build_summary_lists_risks_deviations_outstanding_and_counts():
    contract = _analysed_contract()
    summary = build_approval_summary(
        None,
        contract_id=contract.id,
        fetcher=_FakeContractFetcher(contract),
    )

    # 17.1 — risks name every Red_Flag and Yellow_Flag clause (two), not Green.
    risk_flags = {r.risk_classification for r in summary.risks}
    assert risk_flags == {
        RiskClassification.RED_FLAG,
        RiskClassification.YELLOW_FLAG,
    }
    assert len(summary.risks) == 2

    # 17.1 — a flagged clause outside the standard categories is a deviation
    # (the Yellow/Unclassified clause); the Red/Confidentiality one is not.
    assert len(summary.deviations) == 1
    assert summary.deviations[0].clause_type == ClauseType.UNCLASSIFIED.value

    # 17.1 — outstanding = flagged + unvalidated/errored. The Red clause is
    # unvalidated (outstanding); the Yellow one is accepted (not outstanding).
    assert len(summary.outstanding_items) == 1
    assert summary.outstanding_items[0].reason == "belum divalidasi"

    # 17.1 — key terms drawn from standard-category clauses (Confidentiality,
    # Termination); the Unclassified clause contributes none.
    key_types = {k.clause_type for k in summary.key_terms}
    assert key_types == {
        ClauseType.CONFIDENTIALITY.value,
        ClauseType.TERMINATION.value,
    }

    # 17.2 — per-flag counts and their conservation.
    assert summary.flag_counts.red == 1
    assert summary.flag_counts.yellow == 1
    assert summary.flag_counts.green == 1
    assert summary.flag_counts.total == 3

    # 17.7 — advisory notice always present.
    assert summary.advisory_notice == ADVISORY_NOTICE


def test_build_summary_risk_item_references_clause_and_citation():
    """17.3 — a grounded risk item references its Clause and carries the Citation."""
    contract = _analysed_contract()
    summary = build_approval_summary(
        None,
        contract_id=contract.id,
        fetcher=_FakeContractFetcher(contract),
    )

    red = next(
        r for r in summary.risks if r.risk_classification is RiskClassification.RED_FLAG
    )
    assert red.clause_id is not None
    assert red.order_index == 0
    assert red.no_legal_basis is False
    assert len(red.citations) == 1
    assert red.citations[0].pasal == "7"

    # A no-legal-basis Finding carries no Citation (Kebutuhan 13.5, 14.2).
    yellow = next(
        r
        for r in summary.risks
        if r.risk_classification is RiskClassification.YELLOW_FLAG
    )
    assert yellow.no_legal_basis is True
    assert yellow.citations == []


def test_build_summary_lists_redlines():
    """17.4 — proposed Redlines are listed; the no-Redlines statement is unset."""
    contract = _analysed_contract()
    summary = build_approval_summary(
        None,
        contract_id=contract.id,
        fetcher=_FakeContractFetcher(contract),
    )
    assert len(summary.redlines) == 1
    assert summary.redlines[0].original_text == "teks asli"
    assert summary.redlines_statement is None


def test_build_summary_states_no_redlines_when_absent():
    """17.4 — with no Redlines, the explicit statement is set and the list empty."""
    finding = _FakeFinding(risk_classification=RiskClassification.GREEN_FLAG.value)
    clause = _FakeClause(
        order_index=0,
        clause_type=ClauseType.TERMINATION.value,
        finding=finding,
    )
    contract = _FakeContract(clauses=[clause])

    summary = build_approval_summary(
        None,
        contract_id=contract.id,
        fetcher=_FakeContractFetcher(contract),
    )
    assert summary.redlines == []
    assert summary.redlines_statement == NO_REDLINES_STATEMENT


def test_build_summary_counts_conserve_total_over_evaluated_clauses():
    """17.2 / Property 17 — red+yellow+green == number of evaluated clauses.

    An unanalysed clause (no Finding) is counted in neither the per-flag buckets
    nor the total, so conservation holds over the evaluated set.
    """
    clauses = [
        _FakeClause(
            order_index=0,
            clause_type=ClauseType.TERMINATION.value,
            finding=_FakeFinding(
                risk_classification=RiskClassification.RED_FLAG.value
            ),
        ),
        _FakeClause(
            order_index=1,
            clause_type=ClauseType.CONFIDENTIALITY.value,
            finding=_FakeFinding(
                risk_classification=RiskClassification.GREEN_FLAG.value
            ),
        ),
        # Not analysed — no finding; excluded from the counts and total.
        _FakeClause(
            order_index=2,
            clause_type=ClauseType.DISPUTE_RESOLUTION.value,
            finding=None,
        ),
    ]
    contract = _FakeContract(clauses=clauses)

    summary = build_approval_summary(
        None,
        contract_id=contract.id,
        fetcher=_FakeContractFetcher(contract),
    )
    counts = summary.flag_counts
    assert counts.red + counts.yellow + counts.green == counts.total
    assert counts.total == 2  # only the two clauses carrying a Finding


def test_build_summary_unknown_contract_raises():
    with pytest.raises(ContractNotFoundError):
        build_approval_summary(
            None,
            contract_id=uuid.uuid4(),
            fetcher=_FakeContractFetcher(None),
        )


def test_build_summary_unanalysed_contract_raises():
    """A contract with no Finding on any clause has nothing to summarise."""
    clause = _FakeClause(
        order_index=0, clause_type=ClauseType.TERMINATION.value, finding=None
    )
    contract = _FakeContract(clauses=[clause])
    with pytest.raises(ContractNotAnalyzedError):
        build_approval_summary(
            None,
            contract_id=contract.id,
            fetcher=_FakeContractFetcher(contract),
        )


# ===========================================================================
# Service — record_decision (Kebutuhan 17.5, 17.6)
# ===========================================================================


@pytest.mark.parametrize(
    "decision",
    [
        ApprovalDecision.DISETUJUI,
        ApprovalDecision.DITOLAK,
        ApprovalDecision.DIMINTA_REVISI,
    ],
)
def test_record_decision_writes_audit_with_decision_approver(decision):
    session = _FakeSession()
    contract = _settled_contract()
    user = _approver_user()

    result = record_decision(
        session,
        contract_id=contract.id,
        decision=decision,
        user=user,
        fetcher=_FakeContractFetcher(contract),
        reason="Tidak sesuai kebijakan",
    )

    # 17.5 — exactly the chosen decision is recorded.
    assert result.decision is decision
    assert result.approver == "counsel@corp"

    # 17.6 — one audit entry carries the decision + approver (timestamp is the
    # Audit_Log server default).
    entries = [
        e for e in session.audit_entries if e.event_type == EVENT_APPROVAL_DECISION
    ]
    assert len(entries) == 1
    entry = entries[0]
    assert entry.resource_ref == f"contract_document:{contract.id}"
    assert entry.new_value["decision"] == decision.value
    assert entry.new_value["approver"] == "counsel@corp"
    assert entry.actor_role == UserRole.LEGAL_COUNSEL.value
    assert session.committed == 1


def test_record_decision_disetujui_blocked_while_findings_pending():
    """Approval is refused while Findings lack an accept/reject (Kebutuhan 18.6).
    
    Green flags are excluded from this check since they don't require validation.
    """
    session = _FakeSession()
    contract = _analysed_contract()  # Red (pending) + Yellow (accepted) + Green (excluded)

    with pytest.raises(ApprovalIncompleteError) as exc_info:
        record_decision(
            session,
            contract_id=contract.id,
            decision=ApprovalDecision.DISETUJUI,
            user=_approver_user(),
            fetcher=_FakeContractFetcher(contract),
        )

    # Only Red_Flag (unvalidated) counts; Yellow is accepted, Green is excluded
    assert exc_info.value.pending_findings == 1
    assert exc_info.value.pending_redlines == 1
    # Refused before any write: no audit entry, no commit.
    assert session.audit_entries == []
    assert session.committed == 0


def test_record_decision_disetujui_blocked_while_redline_pending():
    session = _FakeSession()
    contract = _settled_contract()
    contract.clauses[0].redlines[0].decision = "none"

    with pytest.raises(ApprovalIncompleteError) as exc_info:
        record_decision(
            session,
            contract_id=contract.id,
            decision=ApprovalDecision.DISETUJUI,
            user=_approver_user(),
            fetcher=_FakeContractFetcher(contract),
        )

    assert exc_info.value.pending_findings == 0
    assert exc_info.value.pending_redlines == 1
    assert session.audit_entries == []


def test_record_decision_needs_revision_is_settled():
    """needs-revision is now treated as settled (doesn't block approval).
    
    This allows findings stuck in the old needs-revision state to not block
    approval. The UI no longer offers this status, so old findings in this
    state should not prevent approval.
    """
    session = _FakeSession()
    contract = _settled_contract()
    contract.clauses[0].finding.validation_status = "needs-revision"

    # Should NOT raise - needs-revision is now settled
    result = record_decision(
        session,
        contract_id=contract.id,
        decision=ApprovalDecision.DISETUJUI,
        user=_approver_user(),
        fetcher=_FakeContractFetcher(contract),
    )
    
    assert result.decision == ApprovalDecision.DISETUJUI
    assert session.committed == 1


def test_record_decision_disetujui_sets_completed_timestamp():
    """When decision is DISETUJUI, completed_timestamp must be set."""
    import datetime
    
    session = _FakeSession()
    contract = _settled_contract()
    user = _approver_user()
    
    before = datetime.datetime.now(datetime.UTC)
    result = record_decision(
        session,
        contract_id=contract.id,
        decision=ApprovalDecision.DISETUJUI,
        user=user,
        fetcher=_FakeContractFetcher(contract),
    )
    after = datetime.datetime.now(datetime.UTC)
    
    assert result.decision == ApprovalDecision.DISETUJUI
    assert contract.completed_timestamp is not None
    assert before <= contract.completed_timestamp <= after


@pytest.mark.parametrize(
    "decision",
    [ApprovalDecision.DITOLAK, ApprovalDecision.DIMINTA_REVISI],
)
def test_record_decision_non_approval_allowed_while_pending(decision):
    session = _FakeSession()
    contract = _analysed_contract()

    result = record_decision(
        session,
        contract_id=contract.id,
        decision=decision,
        user=_approver_user(),
        fetcher=_FakeContractFetcher(contract),
        reason="Tidak sesuai kebijakan",
    )

    assert result.decision is decision
    assert session.committed == 1


def test_build_summary_reports_pending_counts():
    contract = _analysed_contract()
    summary = build_approval_summary(
        None,
        contract_id=contract.id,
        fetcher=_FakeContractFetcher(contract),
    )
    # Only the unvalidated Red_Flag (clause 0) is pending. The Yellow (clause 1)
    # is accepted, and the Green (clause 2) needs no validation so it never
    # counts as pending (Kebutuhan 17.5, 18.6) — a Green Clause must not block
    # approval of an otherwise fully-validated document.
    assert summary.pending_findings == 1
    assert summary.pending_redlines == 1

    settled_contract = _settled_contract()
    settled = build_approval_summary(
        None,
        contract_id=settled_contract.id,
        fetcher=_FakeContractFetcher(settled_contract),
    )
    assert settled.pending_findings == 0
    assert settled.pending_redlines == 0


def test_record_decision_unknown_contract_raises_no_write():
    session = _FakeSession()
    with pytest.raises(ContractNotFoundError):
        record_decision(
            session,
            contract_id=uuid.uuid4(),
            decision=ApprovalDecision.DISETUJUI,
            user=_approver_user(),
            fetcher=_FakeContractFetcher(None),
        )
    assert session.audit_entries == []
    assert session.committed == 0


# ===========================================================================
# HTTP endpoints (app.api.approval)
# ===========================================================================


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def approval_api():
    """Wire the approval router with fake service seams + auth/db overrides.

    Monkeypatches the endpoint module's ``build_approval_summary`` /
    ``record_decision`` so the fake contract is served through the injectable
    fetcher without a live database.
    """
    import app.api.approval as endpoint_mod

    session = _FakeSession()
    contract = _settled_contract()
    session.contract = contract
    fetcher = _FakeContractFetcher(contract)

    real_build = endpoint_mod.build_approval_summary
    real_record = endpoint_mod.record_decision

    def _build(db, *, contract_id):
        return real_build(db, contract_id=contract_id, fetcher=fetcher)

    def _record(db, *, contract_id, decision, user=None, reason=None):
        return real_record(
            db,
            contract_id=contract_id,
            decision=decision,
            user=user,
            fetcher=fetcher,
            reason=reason,
        )

    endpoint_mod.build_approval_summary = _build
    endpoint_mod.record_decision = _record

    backend = StaticTokenAuthBackend()
    backend.register(
        "counsel-token",
        build_authenticated_user(
            auth_identity="counsel@corp",
            roles=[UserRole.LEGAL_COUNSEL],
            user_id=str(uuid.uuid4()),
        ),
    )
    backend.register(
        "reviewer-token",
        build_authenticated_user(
            auth_identity="legal@corp",
            roles=[UserRole.LEGAL_REVIEWER],
            user_id=str(uuid.uuid4()),
        ),
    )
    backend.register(
        "biz-token",
        build_authenticated_user(
            auth_identity="biz@corp",
            roles=[UserRole.BUSINESS_PROCUREMENT],
        ),
    )

    app = FastAPI()
    app.include_router(approval_router)
    app.dependency_overrides[get_db] = lambda: session
    app.dependency_overrides[get_auth_backend] = lambda: backend

    client = TestClient(app)
    try:
        yield client, session, contract
    finally:
        endpoint_mod.build_approval_summary = real_build
        endpoint_mod.record_decision = real_record


# -- GET /contracts/{id}/approval-summary ----------------------------------


def test_endpoint_summary_success(approval_api):
    client, _session, contract = approval_api
    resp = client.get(
        f"/contracts/{contract.id}/approval-summary",
        headers=_auth("reviewer-token"),
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["flag_counts"]["total"] == 3
    assert (
        body["flag_counts"]["red"]
        + body["flag_counts"]["yellow"]
        + body["flag_counts"]["green"]
        == body["flag_counts"]["total"]
    )
    assert len(body["risks"]) == 2
    assert len(body["redlines"]) == 1
    assert body["nama_file"] == contract.nama_file
    assert body["advisory_notice"] == ADVISORY_NOTICE


def test_endpoint_summary_requires_authentication(approval_api):
    client, _session, contract = approval_api
    resp = client.get(f"/contracts/{contract.id}/approval-summary")
    assert resp.status_code == 401
    assert resp.json()["detail"] == AUTH_REQUIRED_MESSAGE


def test_endpoint_summary_forbidden_for_unauthorized_role(approval_api):
    """Business/Procurement lacks REVIEW_DOCUMENT → 403, no content."""
    client, _session, contract = approval_api
    resp = client.get(
        f"/contracts/{contract.id}/approval-summary",
        headers=_auth("biz-token"),
    )
    assert resp.status_code == 403
    assert resp.json()["detail"] == INSUFFICIENT_AUTHORIZATION_MESSAGE


def test_endpoint_summary_unknown_contract_404(approval_api):
    client, _session, _contract = approval_api
    resp = client.get(
        f"/contracts/{uuid.uuid4()}/approval-summary",
        headers=_auth("reviewer-token"),
    )
    assert resp.status_code == 404


# -- POST /contracts/{id}/approval-decision --------------------------------


def test_endpoint_decision_success(approval_api):
    client, session, contract = approval_api
    resp = client.post(
        f"/contracts/{contract.id}/approval-decision",
        headers=_auth("counsel-token"),
        json={"decision": "disetujui"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["decision"] == "disetujui"
    assert body["approver"] == "counsel@corp"
    assert body["audit_entry_id"]
    assert any(
        e.event_type == EVENT_APPROVAL_DECISION for e in session.audit_entries
    )


def test_endpoint_decision_disetujui_incomplete_review_409(approval_api):
    """Approving with pending Findings returns 409 and writes nothing."""
    client, session, contract = approval_api
    contract.clauses[0].finding.validation_status = "none"

    resp = client.post(
        f"/contracts/{contract.id}/approval-decision",
        headers=_auth("counsel-token"),
        json={"decision": "disetujui"},
    )
    assert resp.status_code == 409, resp.text
    assert "belum bisa disetujui" in resp.json()["detail"]
    assert [e for e in session.audit_entries if e.event_type == EVENT_APPROVAL_DECISION] == []


@pytest.mark.parametrize("decision", ["disetujui", "ditolak", "diminta revisi"])
def test_endpoint_decision_accepts_all_three_values(approval_api, decision):
    client, _session, contract = approval_api
    resp = client.post(
        f"/contracts/{contract.id}/approval-decision",
        headers=_auth("counsel-token"),
        json={"decision": decision, "reason": "Tidak sesuai kebijakan"},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["decision"] == decision


def test_endpoint_decision_invalid_value_422_no_write(approval_api):
    client, session, contract = approval_api
    resp = client.post(
        f"/contracts/{contract.id}/approval-decision",
        headers=_auth("counsel-token"),
        json={"decision": "approved"},
    )
    assert resp.status_code == 422
    assert session.committed == 0
    assert session.audit_entries == []


def test_endpoint_decision_requires_authentication(approval_api):
    client, session, contract = approval_api
    resp = client.post(
        f"/contracts/{contract.id}/approval-decision",
        json={"decision": "disetujui"},
    )
    assert resp.status_code == 401
    assert session.audit_entries == []


def test_endpoint_decision_forbidden_for_non_approver(approval_api):
    """A plain reviewer (Legal) is not an approver role → 403, no write."""
    client, session, contract = approval_api
    resp = client.post(
        f"/contracts/{contract.id}/approval-decision",
        headers=_auth("reviewer-token"),
        json={"decision": "disetujui"},
    )
    assert resp.status_code == 403
    assert resp.json()["detail"] == INSUFFICIENT_AUTHORIZATION_MESSAGE
    assert session.audit_entries == []


def test_reject_requires_reason_and_writes_nothing():
    from app.services.approval_summary import RejectionReasonRequiredError

    session = _FakeSession()
    contract = _settled_contract()
    with pytest.raises(RejectionReasonRequiredError):
        record_decision(
            session,
            contract_id=contract.id,
            decision=ApprovalDecision.DITOLAK,
            user=_approver_user(),
            fetcher=_FakeContractFetcher(contract),
            reason="   ",
        )
    assert session.audit_entries == []
    assert session.committed == 0


def test_reject_completes_document_and_stores_reason():
    session = _FakeSession()
    contract = _analysed_contract()
    record_decision(
        session,
        contract_id=contract.id,
        decision=ApprovalDecision.DITOLAK,
        user=_approver_user(),
        fetcher=_FakeContractFetcher(contract),
        reason="  Pasal 5 bertentangan dengan UU  ",
    )
    assert contract.review_status == "Selesai"
    assert contract.approval_decision == "ditolak"
    assert contract.approval_reason == "Pasal 5 bertentangan dengan UU"
    entry = [e for e in session.audit_entries if e.event_type == EVENT_APPROVAL_DECISION][0]
    assert entry.new_value["reason"] == "Pasal 5 bertentangan dengan UU"


def test_decided_document_cannot_be_decided_again():
    from app.services.approval_summary import ApprovalAlreadyDecidedError

    session = _FakeSession()
    contract = _settled_contract()
    fetcher = _FakeContractFetcher(contract)
    record_decision(
        session, contract_id=contract.id, decision=ApprovalDecision.DISETUJUI,
        user=_approver_user(), fetcher=fetcher,
    )
    assert contract.approval_decision == "disetujui"
    with pytest.raises(ApprovalAlreadyDecidedError):
        record_decision(
            session, contract_id=contract.id, decision=ApprovalDecision.DITOLAK,
            user=_approver_user(), fetcher=fetcher, reason="x",
        )


def test_endpoint_reject_without_reason_422(approval_api):
    client, session, contract = approval_api
    resp = client.post(
        f"/contracts/{contract.id}/approval-decision",
        headers=_auth("counsel-token"),
        json={"decision": "ditolak"},
    )
    assert resp.status_code == 422
    assert session.audit_entries == []