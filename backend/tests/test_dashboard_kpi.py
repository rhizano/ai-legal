"""Tests for the Reporting / Dashboard KPI (Task 25.1, Kebutuhan 20).

Covers the service logic (``app.services.dashboard_kpi``) and the HTTP endpoint
(``app.api.dashboard``) for the aggregate-metrics slice of the **Reporting /
Dashboard KPI** component (design.md §17):

Requirements under test
-----------------------
- **20.1** — the review-status breakdown reports exactly one of Belum Dimulai /
  Sedang Berjalan / Selesai per Contract_Document, with a count per status.
- **20.2** — the risk distribution reports a count *and* percentage per
  Red/Yellow/Green, the percentages totalling 100% (Property 18).
- **20.3** — the turnaround metric is the average upload→Selesai duration in
  hours over completed documents.
- **20.4** — the open compliance issues list every unresolved Red/Yellow Finding
  identified by its Contract_Document and Clause.
- **20.5** — applying a filter recomputes every metric over only the matching
  Contract_Documents (Property 19).
- **20.7** — the computation is recorded to the append-only Audit_Log for
  traceability.
- **20.8** — when no Contract_Document matches, the Dashboard states "tidak ada
  data" and returns no numeric metric values.

Environment note
----------------
These tests need neither a live PostgreSQL nor any network. The ORM models use
PostgreSQL-specific column types, so the service is exercised with lightweight
fakes plus an injectable fake fetcher seam and the shared
:func:`app.services.audit_log.append` write path. The endpoint is driven with
``TestClient`` using FastAPI dependency overrides for the DB session and auth
backend (the Task 23.1 style).
"""

from __future__ import annotations

import datetime
import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.dashboard import NO_DATA_MESSAGE
from app.api.dashboard import router as dashboard_router
from app.auth import (
    AUTH_REQUIRED_MESSAGE,
    INSUFFICIENT_AUTHORIZATION_MESSAGE,
    get_auth_backend,
)
from app.auth.dependencies import StaticTokenAuthBackend, build_authenticated_user
from app.db import get_db
from app.models.audit_log import AuditLog
from app.models.enums import (
    FindingValidationStatus,
    ReviewStatus,
    RiskClassification,
    UserRole,
)
from app.services.dashboard_kpi import (
    EVENT_KPI_COMPUTED,
    KpiFilters,
    compute_kpi,
)

_UTC = datetime.UTC


# ---------------------------------------------------------------------------
# Test doubles
# ---------------------------------------------------------------------------


class _FakeSession:
    """Records add/flush/commit and simulates server-generated ids."""

    def __init__(self) -> None:
        self.added: list[object] = []
        self.flushed = 0
        self.committed = 0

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

    @property
    def audit_entries(self) -> list[AuditLog]:
        return [o for o in self.added if isinstance(o, AuditLog)]


class _FakeFinding:
    def __init__(
        self,
        *,
        risk_classification: str,
        validation_status: str = FindingValidationStatus.NONE.value,
    ) -> None:
        self.id = uuid.uuid4()
        self.risk_classification = risk_classification
        self.validation_status = validation_status


class _FakeClause:
    def __init__(
        self,
        *,
        order_index: int,
        finding: _FakeFinding | None = None,
    ) -> None:
        self.id = uuid.uuid4()
        self.order_index = order_index
        self.node_path = f"/body/clause[{order_index}]"
        self.finding = finding


class _FakeContract:
    def __init__(
        self,
        *,
        review_status: str,
        clauses: list[_FakeClause] | None = None,
        document_category: str | None = None,
        upload_timestamp: datetime.datetime | None = None,
        completed_timestamp: datetime.datetime | None = None,
        nama_file: str = "kontrak.docx",
    ) -> None:
        self.id = uuid.uuid4()
        self.nama_file = nama_file
        self.review_status = review_status
        self.document_category = document_category
        self.clauses = clauses or []
        self.upload_timestamp = upload_timestamp or datetime.datetime(
            2024, 1, 1, tzinfo=_UTC
        )
        self.completed_timestamp = completed_timestamp


class _FakeKpiFetcher:
    def __init__(self, contracts: list[_FakeContract]) -> None:
        self._contracts = contracts

    def all_contracts(self):
        return self._contracts


# ---------------------------------------------------------------------------
# Builders
# ---------------------------------------------------------------------------


def _finding(flag: RiskClassification, *, validated: bool = False) -> _FakeFinding:
    return _FakeFinding(
        risk_classification=flag.value,
        validation_status=(
            FindingValidationStatus.ACCEPTED.value
            if validated
            else FindingValidationStatus.NONE.value
        ),
    )


def _corpus() -> list[_FakeContract]:
    """Three documents spanning every status / flag / turnaround shape.

    - doc A: Selesai, category NDA, uploaded 2024-01-01, completed +10h.
      Clauses: Red (unvalidated), Yellow (validated), Green.
    - doc B: Sedang Berjalan, category NDA. Clauses: Red (unvalidated).
    - doc C: Belum Dimulai, category Sewa, uploaded 2024-03-01. No clauses.
    """
    doc_a = _FakeContract(
        review_status=ReviewStatus.SELESAI.value,
        document_category="NDA",
        upload_timestamp=datetime.datetime(2024, 1, 1, 0, 0, tzinfo=_UTC),
        completed_timestamp=datetime.datetime(2024, 1, 1, 10, 0, tzinfo=_UTC),
        clauses=[
            _FakeClause(order_index=0, finding=_finding(RiskClassification.RED_FLAG)),
            _FakeClause(
                order_index=1,
                finding=_finding(RiskClassification.YELLOW_FLAG, validated=True),
            ),
            _FakeClause(
                order_index=2, finding=_finding(RiskClassification.GREEN_FLAG)
            ),
        ],
    )
    doc_b = _FakeContract(
        review_status=ReviewStatus.SEDANG_BERJALAN.value,
        document_category="NDA",
        upload_timestamp=datetime.datetime(2024, 2, 1, tzinfo=_UTC),
        clauses=[
            _FakeClause(order_index=0, finding=_finding(RiskClassification.RED_FLAG)),
        ],
    )
    doc_c = _FakeContract(
        review_status=ReviewStatus.BELUM_DIMULAI.value,
        document_category="Sewa",
        upload_timestamp=datetime.datetime(2024, 3, 1, tzinfo=_UTC),
    )
    return [doc_a, doc_b, doc_c]


def _dashboard_user():
    return build_authenticated_user(
        auth_identity="officer@corp",
        roles=[UserRole.LEGAL_OFFICER],
        user_id=str(uuid.uuid4()),
    )


# ===========================================================================
# Service — compute_kpi (Kebutuhan 20.1–20.5, 20.7, 20.8)
# ===========================================================================


def test_status_counts_partition_documents():
    """20.1 — one count per status, summing to the matched document count."""
    kpi = compute_kpi(
        None,
        filters=KpiFilters.empty(),
        fetcher=_FakeKpiFetcher(_corpus()),
        audit=False,
    )
    assert kpi.has_data is True
    by_status = {s.status: s.count for s in kpi.status_counts}
    assert by_status[ReviewStatus.SELESAI] == 1
    assert by_status[ReviewStatus.SEDANG_BERJALAN] == 1
    assert by_status[ReviewStatus.BELUM_DIMULAI] == 1
    assert sum(s.count for s in kpi.status_counts) == kpi.matched_document_count == 3


def test_risk_distribution_counts_and_percentages_total_100():
    """20.2 / Property 18 — counts partition evaluated clauses; percentages = 100."""
    kpi = compute_kpi(
        None,
        filters=KpiFilters.empty(),
        fetcher=_FakeKpiFetcher(_corpus()),
        audit=False,
    )
    by_flag = {r.risk_classification: r for r in kpi.risk_distribution}
    # doc A: Red, Yellow, Green; doc B: Red → Red=2, Yellow=1, Green=1.
    assert by_flag[RiskClassification.RED_FLAG].count == 2
    assert by_flag[RiskClassification.YELLOW_FLAG].count == 1
    assert by_flag[RiskClassification.GREEN_FLAG].count == 1
    assert kpi.evaluated_clause_count == 4
    assert sum(r.count for r in kpi.risk_distribution) == 4

    total_pct = sum(r.percentage for r in kpi.risk_distribution)
    assert total_pct == pytest.approx(100.0)


def test_risk_distribution_percentages_total_100_with_rounding():
    """Property 18 — thirds (33.33 each) still sum to exactly 100.0."""
    thirds = [
        _FakeContract(
            review_status=ReviewStatus.SELESAI.value,
            clauses=[
                _FakeClause(order_index=0, finding=_finding(RiskClassification.RED_FLAG)),
                _FakeClause(
                    order_index=1, finding=_finding(RiskClassification.YELLOW_FLAG)
                ),
                _FakeClause(
                    order_index=2, finding=_finding(RiskClassification.GREEN_FLAG)
                ),
            ],
        )
    ]
    kpi = compute_kpi(
        None, filters=KpiFilters.empty(), fetcher=_FakeKpiFetcher(thirds), audit=False
    )
    total = sum(r.percentage for r in kpi.risk_distribution)
    assert total == pytest.approx(100.0)
    # Largest-remainder: one bucket absorbs the extra 0.01.
    assert sorted(round(r.percentage, 2) for r in kpi.risk_distribution) == [
        33.33,
        33.33,
        33.34,
    ]


def test_turnaround_average_hours_over_completed():
    """20.3 — mean upload→Selesai hours; only completed docs contribute."""
    kpi = compute_kpi(
        None,
        filters=KpiFilters.empty(),
        fetcher=_FakeKpiFetcher(_corpus()),
        audit=False,
    )
    # Only doc A is Selesai with both timestamps: 10 hours.
    assert kpi.completed_document_count == 1
    assert kpi.average_turnaround_hours == pytest.approx(10.0)


def test_turnaround_none_when_no_completed_documents():
    """20.3 — with no completed document the average is None."""
    only_running = [
        _FakeContract(review_status=ReviewStatus.SEDANG_BERJALAN.value)
    ]
    kpi = compute_kpi(
        None,
        filters=KpiFilters.empty(),
        fetcher=_FakeKpiFetcher(only_running),
        audit=False,
    )
    assert kpi.average_turnaround_hours is None
    assert kpi.completed_document_count == 0


def test_open_compliance_issues_only_unresolved_red_yellow():
    """20.4 — list unresolved Red/Yellow issues by document + clause only."""
    kpi = compute_kpi(
        None,
        filters=KpiFilters.empty(),
        fetcher=_FakeKpiFetcher(_corpus()),
        audit=False,
    )
    # doc A Red (unvalidated) + doc B Red (unvalidated) are open. doc A Yellow is
    # validated (resolved); Green never counts.
    flags = sorted(i.risk_classification for i in kpi.open_compliance_issues)
    assert flags == [RiskClassification.RED_FLAG, RiskClassification.RED_FLAG]
    assert len(kpi.open_compliance_issues) == 2
    for issue in kpi.open_compliance_issues:
        assert issue.contract_id is not None
        assert issue.clause_id is not None
        assert issue.contract_name == "kontrak.docx"


def test_filter_by_category_recomputes_over_subset():
    """20.5 / Property 19 — a category filter restricts every metric to the subset."""
    corpus = _corpus()
    kpi = compute_kpi(
        None,
        filters=KpiFilters(document_category="NDA"),
        fetcher=_FakeKpiFetcher(corpus),
        audit=False,
    )
    # Only doc A + doc B are NDA; the Sewa doc C is excluded.
    assert kpi.matched_document_count == 2
    # Evaluated clauses now only from A (3) + B (1) = 4; Sewa contributed none.
    assert kpi.evaluated_clause_count == 4
    by_status = {s.status: s.count for s in kpi.status_counts}
    assert by_status[ReviewStatus.BELUM_DIMULAI] == 0  # doc C filtered out


def test_filter_by_date_range_recomputes_over_subset():
    """20.5 — a date-range filter on upload_timestamp restricts the corpus."""
    corpus = _corpus()
    kpi = compute_kpi(
        None,
        filters=KpiFilters(
            date_from=datetime.datetime(2024, 1, 15, tzinfo=_UTC),
            date_to=datetime.datetime(2024, 2, 15, tzinfo=_UTC),
        ),
        fetcher=_FakeKpiFetcher(corpus),
        audit=False,
    )
    # Only doc B (uploaded 2024-02-01) falls in the window.
    assert kpi.matched_document_count == 1
    by_status = {s.status: s.count for s in kpi.status_counts}
    assert by_status[ReviewStatus.SEDANG_BERJALAN] == 1


def test_filter_by_status_recomputes_over_subset():
    """20.5 — a review-status filter restricts to the matching documents."""
    corpus = _corpus()
    kpi = compute_kpi(
        None,
        filters=KpiFilters(review_status=ReviewStatus.SELESAI),
        fetcher=_FakeKpiFetcher(corpus),
        audit=False,
    )
    assert kpi.matched_document_count == 1
    assert kpi.average_turnaround_hours == pytest.approx(10.0)


def test_no_matching_documents_states_no_data_without_numeric_values():
    """20.8 — empty match → has_data False, no numeric metrics."""
    corpus = _corpus()
    kpi = compute_kpi(
        None,
        filters=KpiFilters(document_category="DoesNotExist"),
        fetcher=_FakeKpiFetcher(corpus),
        audit=False,
    )
    assert kpi.has_data is False
    assert kpi.matched_document_count == 0
    assert kpi.status_counts == []
    assert kpi.risk_distribution == []
    assert kpi.evaluated_clause_count == 0
    assert kpi.average_turnaround_hours is None
    assert kpi.open_compliance_issues == []


def test_compute_records_audit_entry_for_traceability():
    """20.7 — the computation is recorded to the append-only Audit_Log."""
    session = _FakeSession()
    user = _dashboard_user()
    compute_kpi(
        session,
        filters=KpiFilters(document_category="NDA"),
        fetcher=_FakeKpiFetcher(_corpus()),
        user=user,
        audit=True,
    )
    entries = [e for e in session.audit_entries if e.event_type == EVENT_KPI_COMPUTED]
    assert len(entries) == 1
    entry = entries[0]
    assert entry.resource_ref == "dashboard:kpi"
    assert entry.new_value["filters"]["document_category"] == "NDA"
    assert entry.new_value["matched_document_count"] == 2
    assert entry.actor_role == UserRole.LEGAL_OFFICER.value


def test_compute_audits_even_when_no_data():
    """20.7/20.8 — the empty-result read is also traceable."""
    session = _FakeSession()
    compute_kpi(
        session,
        filters=KpiFilters(document_category="DoesNotExist"),
        fetcher=_FakeKpiFetcher(_corpus()),
        user=_dashboard_user(),
        audit=True,
    )
    entries = [e for e in session.audit_entries if e.event_type == EVENT_KPI_COMPUTED]
    assert len(entries) == 1
    assert entries[0].new_value["has_data"] is False


# ===========================================================================
# HTTP endpoint (app.api.dashboard)
# ===========================================================================


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def dashboard_api():
    """Wire the dashboard router with a fake fetcher seam + auth/db overrides."""
    import app.api.dashboard as endpoint_mod

    session = _FakeSession()
    corpus = _corpus()
    fetcher = _FakeKpiFetcher(corpus)

    real_compute = endpoint_mod.compute_kpi

    def _compute(db, *, filters, user=None, audit=True):
        return real_compute(
            db, filters=filters, fetcher=fetcher, user=user, audit=audit
        )

    endpoint_mod.compute_kpi = _compute

    backend = StaticTokenAuthBackend()
    backend.register(
        "officer-token",
        build_authenticated_user(
            auth_identity="officer@corp",
            roles=[UserRole.LEGAL_OFFICER],
            user_id=str(uuid.uuid4()),
        ),
    )
    # A role with no VIEW_DASHBOARD grant is not available in the matrix; use an
    # unregistered token to exercise the 401 path. For 403, register a user with
    # an empty role set (authenticated but unauthorized).
    backend.register(
        "norole-token",
        build_authenticated_user(auth_identity="nobody@corp", roles=[]),
    )

    app = FastAPI()
    app.include_router(dashboard_router)
    app.dependency_overrides[get_db] = lambda: session
    app.dependency_overrides[get_auth_backend] = lambda: backend

    client = TestClient(app)
    try:
        yield client, session, corpus
    finally:
        endpoint_mod.compute_kpi = real_compute


def test_endpoint_kpi_success(dashboard_api):
    client, session, _corpus = dashboard_api
    resp = client.get("/dashboard/kpi", headers=_auth("officer-token"))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["has_data"] is True
    assert body["matched_document_count"] == 3
    total_pct = sum(r["percentage"] for r in body["risk_distribution"])
    assert total_pct == pytest.approx(100.0)
    assert body["average_turnaround_hours"] == pytest.approx(10.0)
    assert len(body["open_compliance_issues"]) == 2
    # 20.7 — the read was audited and committed.
    assert session.committed == 1
    assert any(e.event_type == EVENT_KPI_COMPUTED for e in session.audit_entries)


def test_endpoint_kpi_filter_recomputes(dashboard_api):
    client, _session, _corpus = dashboard_api
    resp = client.get(
        "/dashboard/kpi",
        params={"document_category": "NDA"},
        headers=_auth("officer-token"),
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["matched_document_count"] == 2


def test_endpoint_kpi_no_data_message(dashboard_api):
    client, _session, _corpus = dashboard_api
    resp = client.get(
        "/dashboard/kpi",
        params={"document_category": "DoesNotExist"},
        headers=_auth("officer-token"),
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["has_data"] is False
    assert body["message"] == NO_DATA_MESSAGE
    # 20.8 — no numeric metric values.
    assert body["status_counts"] == []
    assert body["risk_distribution"] == []
    assert body["average_turnaround_hours"] is None


def test_endpoint_kpi_invalid_status_filter_422(dashboard_api):
    client, _session, _corpus = dashboard_api
    resp = client.get(
        "/dashboard/kpi",
        params={"review_status": "Selesai Banget"},
        headers=_auth("officer-token"),
    )
    assert resp.status_code == 422


def test_endpoint_kpi_requires_authentication(dashboard_api):
    client, session, _corpus = dashboard_api
    resp = client.get("/dashboard/kpi")
    assert resp.status_code == 401
    assert resp.json()["detail"] == AUTH_REQUIRED_MESSAGE
    assert session.audit_entries == []


def test_endpoint_kpi_forbidden_for_unauthorized_role(dashboard_api):
    client, session, _corpus = dashboard_api
    resp = client.get("/dashboard/kpi", headers=_auth("norole-token"))
    assert resp.status_code == 403
    assert resp.json()["detail"] == INSUFFICIENT_AUTHORIZATION_MESSAGE
    assert session.audit_entries == []
