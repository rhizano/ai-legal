"""Tests for the Reporting / Dashboard KPI report export (Task 25.2, Kebutuhan 20.6).

Covers the export service (``app.services.dashboard_kpi_export``) and the HTTP
endpoint (``app.api.reports``) for the export slice of the **Reporting /
Dashboard KPI** component (design.md §17):

Requirements under test
-----------------------
- **20.6** — a KPI report is generated in the requested .pdf / .csv format whose
  content is *consistent with the active filters*: exporting with the same
  filters the Dashboard uses reproduces the same metric set.
- **20.7** — the export is recorded to the append-only Audit_Log for
  traceability.
- **20.8** — when no Contract_Document matches the active filters the generated
  file carries the "tidak ada data" statement with no numeric metric values.

Environment note
----------------
These tests need neither a live PostgreSQL nor any network. The service is
exercised with the same lightweight fakes + injectable fetcher seam as the Task
25.1 tests; the endpoint is driven with ``TestClient`` using FastAPI dependency
overrides for the DB session and auth backend.
"""

from __future__ import annotations

import csv
import datetime
import io
import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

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
from app.services.dashboard_kpi import KpiFilters, compute_kpi
from app.services.dashboard_kpi_export import (
    EVENT_KPI_EXPORTED,
    NO_DATA_STATEMENT,
    KpiExportFormat,
    KpiExportGenerationError,
    export_kpi_report,
    render_kpi_report,
)
from app.services.object_storage import InMemoryObjectStorage

_UTC = datetime.UTC


# ---------------------------------------------------------------------------
# Test doubles (mirrors tests/test_dashboard_kpi.py)
# ---------------------------------------------------------------------------


class _FakeSession:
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
    def __init__(self, *, order_index: int, finding: _FakeFinding | None = None) -> None:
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
            _FakeClause(order_index=2, finding=_finding(RiskClassification.GREEN_FLAG)),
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


def _parse_csv(data: bytes) -> list[list[str]]:
    return list(csv.reader(io.StringIO(data.decode("utf-8"))))


# ===========================================================================
# Service — render_kpi_report / export_kpi_report (Kebutuhan 20.6, 20.7, 20.8)
# ===========================================================================


def test_csv_content_consistent_with_active_filters():
    """20.6 — the CSV reproduces the metrics compute_kpi gives for the filters."""
    corpus = _corpus()
    filters = KpiFilters(document_category="NDA")
    kpi = compute_kpi(
        None, filters=filters, fetcher=_FakeKpiFetcher(corpus), audit=False
    )

    data = render_kpi_report(kpi, KpiExportFormat.CSV)
    rows = _parse_csv(data)

    # The matched_document_count in the CSV matches the computed KPI (2 NDA docs).
    summary = [r for r in rows if r[0] == "summary" and r[1] == "matched_document_count"]
    assert summary and summary[0][2] == str(kpi.matched_document_count) == "2"

    # Risk distribution rows reproduce the computed counts.
    risk_rows = {
        r[1]: (int(r[2]), float(r[3]))
        for r in rows
        if r[0] == "risk_distribution" and r[1] != "evaluated_clause_count"
    }
    for item in kpi.risk_distribution:
        count, pct = risk_rows[item.risk_classification.value]
        assert count == item.count
        assert pct == pytest.approx(item.percentage)

    # The active filter is embedded so the file states which filters produced it.
    filter_rows = {r[1]: r[2] for r in rows if r[0] == "filter"}
    assert filter_rows["document_category"] == "NDA"


@pytest.mark.skipif(
    __import__("sys").platform == "win32",
    reason="WeasyPrint requires system dependencies (GObject) not available on Windows"
)
def test_pdf_render_produces_valid_pdf_bytes():
    """20.6 — the PDF renders to valid, non-empty %PDF bytes."""
    kpi = compute_kpi(
        None, filters=KpiFilters.empty(), fetcher=_FakeKpiFetcher(_corpus()), audit=False
    )
    data = render_kpi_report(kpi, KpiExportFormat.PDF)
    assert data.startswith(b"%PDF-")
    assert data.rstrip().endswith(b"%%EOF")
    assert len(data) > 0


def test_export_persists_file_and_returns_bytes():
    """20.6 — export stores the rendered bytes and returns the same bytes."""
    session = _FakeSession()
    storage = InMemoryObjectStorage()
    result = export_kpi_report(
        session,
        export_format=KpiExportFormat.CSV,
        filters=KpiFilters.empty(),
        fetcher=_FakeKpiFetcher(_corpus()),
        user=_dashboard_user(),
        storage=storage,
        audit=True,
    )
    assert result.format is KpiExportFormat.CSV
    assert result.size_bytes == len(result.data)
    # The stored object matches the returned bytes.
    assert storage.get(result.file_ref) == result.data


@pytest.mark.skipif(
    __import__("sys").platform == "win32",
    reason="WeasyPrint requires system dependencies (GObject) not available on Windows"
)
def test_no_matching_documents_states_no_data_without_numeric_values():
    """20.8 — an empty match yields the "tidak ada data" statement, no numbers."""
    kpi = compute_kpi(
        None,
        filters=KpiFilters(document_category="DoesNotExist"),
        fetcher=_FakeKpiFetcher(_corpus()),
        audit=False,
    )
    rows = _parse_csv(render_kpi_report(kpi, KpiExportFormat.CSV))
    assert any(r[0] == "message" and r[2] == NO_DATA_STATEMENT for r in rows)
    # No numeric metric sections are present.
    assert not any(r[0] == "status_count" for r in rows)
    assert not any(r[0] == "risk_distribution" for r in rows)

    pdf = render_kpi_report(kpi, KpiExportFormat.PDF)
    assert NO_DATA_STATEMENT.encode("latin-1", "replace") in pdf


@pytest.mark.skipif(
    __import__("sys").platform == "win32",
    reason="WeasyPrint requires system dependencies (GObject) not available on Windows"
)
def test_export_records_audit_entry_for_traceability():
    """20.7 — the export is recorded to the append-only Audit_Log."""
    session = _FakeSession()
    export_kpi_report(
        session,
        export_format=KpiExportFormat.PDF,
        filters=KpiFilters(document_category="NDA"),
        fetcher=_FakeKpiFetcher(_corpus()),
        user=_dashboard_user(),
        storage=InMemoryObjectStorage(),
        audit=True,
    )
    entries = [e for e in session.audit_entries if e.event_type == EVENT_KPI_EXPORTED]
    assert len(entries) == 1
    entry = entries[0]
    assert entry.resource_ref == "dashboard:kpi"
    assert entry.new_value["format"] == "pdf"
    assert entry.new_value["filters"]["document_category"] == "NDA"
    assert entry.new_value["matched_document_count"] == 2


def test_export_generation_failure_wraps_error():
    """20.6 — a storage failure surfaces as KpiExportGenerationError."""

    class _BrokenStorage(InMemoryObjectStorage):
        def put(self, *, data: bytes, filename: str, category: str) -> str:
            raise RuntimeError("disk full")

    session = _FakeSession()
    with pytest.raises(KpiExportGenerationError):
        export_kpi_report(
            session,
            export_format=KpiExportFormat.CSV,
            filters=KpiFilters.empty(),
            fetcher=_FakeKpiFetcher(_corpus()),
            user=_dashboard_user(),
            storage=_BrokenStorage(),
            audit=True,
        )


# ===========================================================================
# HTTP endpoint (app.api.reports)
# ===========================================================================


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def reports_api():
    """Wire the reports router with a fake fetcher seam + auth/db overrides."""
    import app.api.reports as endpoint_mod

    session = _FakeSession()
    corpus = _corpus()
    fetcher = _FakeKpiFetcher(corpus)
    storage = InMemoryObjectStorage()

    real_export = endpoint_mod.export_kpi_report

    def _export(db, *, export_format, filters, user=None, storage=None, audit=True):
        return real_export(
            db,
            export_format=export_format,
            filters=filters,
            fetcher=fetcher,
            user=user,
            storage=storage,
            audit=audit,
        )

    endpoint_mod.export_kpi_report = _export

    backend = StaticTokenAuthBackend()
    backend.register("officer-token", _dashboard_user())
    backend.register(
        "norole-token",
        build_authenticated_user(auth_identity="nobody@corp", roles=[]),
    )

    app = FastAPI()
    app.include_router(endpoint_mod.router)
    app.dependency_overrides[get_db] = lambda: session

    from app.services.object_storage import get_object_storage

    app.dependency_overrides[get_auth_backend] = lambda: backend
    app.dependency_overrides[get_object_storage] = lambda: storage

    client = TestClient(app)
    try:
        yield client, session
    finally:
        endpoint_mod.export_kpi_report = real_export


def test_endpoint_export_csv_success(reports_api):
    client, session = reports_api
    resp = client.post(
        "/reports/kpi/export",
        json={"format": "csv"},
        headers=_auth("officer-token"),
    )
    assert resp.status_code == 200, resp.text
    assert resp.headers["content-type"].startswith("text/csv")
    assert "attachment" in resp.headers["content-disposition"]
    rows = _parse_csv(resp.content)
    assert any(r[0] == "summary" and r[2] == "3" for r in rows)
    # 20.7 — the read + export were audited and committed.
    assert session.committed == 1
    assert any(e.event_type == EVENT_KPI_EXPORTED for e in session.audit_entries)


@pytest.mark.skipif(
    __import__("sys").platform == "win32",
    reason="WeasyPrint requires system dependencies (GObject) not available on Windows"
)
def test_endpoint_export_pdf_success(reports_api):
    client, _session = reports_api
    resp = client.post(
        "/reports/kpi/export",
        json={"format": "pdf"},
        headers=_auth("officer-token"),
    )
    assert resp.status_code == 200, resp.text
    assert resp.headers["content-type"] == "application/pdf"
    assert resp.content.startswith(b"%PDF-")


def test_endpoint_export_filter_recomputes(reports_api):
    """20.6 — the exported content is consistent with the active filter."""
    client, _session = reports_api
    resp = client.post(
        "/reports/kpi/export",
        json={"format": "csv", "document_category": "NDA"},
        headers=_auth("officer-token"),
    )
    assert resp.status_code == 200, resp.text
    rows = _parse_csv(resp.content)
    summary = [
        r for r in rows if r[0] == "summary" and r[1] == "matched_document_count"
    ]
    assert summary and summary[0][2] == "2"


def test_endpoint_export_no_data(reports_api):
    """20.8 — an empty filter match states "tidak ada data", no numbers."""
    client, _session = reports_api
    resp = client.post(
        "/reports/kpi/export",
        json={"format": "csv", "document_category": "DoesNotExist"},
        headers=_auth("officer-token"),
    )
    assert resp.status_code == 200, resp.text
    rows = _parse_csv(resp.content)
    assert any(r[0] == "message" and r[2] == NO_DATA_STATEMENT for r in rows)
    assert not any(r[0] == "risk_distribution" for r in rows)


def test_endpoint_export_invalid_format_422(reports_api):
    client, session = reports_api
    resp = client.post(
        "/reports/kpi/export",
        json={"format": "xlsx"},
        headers=_auth("officer-token"),
    )
    assert resp.status_code == 422
    assert session.audit_entries == []


def test_endpoint_export_invalid_status_filter_422(reports_api):
    client, _session = reports_api
    resp = client.post(
        "/reports/kpi/export",
        json={"format": "csv", "review_status": "Selesai Banget"},
        headers=_auth("officer-token"),
    )
    assert resp.status_code == 422


def test_endpoint_export_requires_authentication(reports_api):
    client, session = reports_api
    resp = client.post("/reports/kpi/export", json={"format": "csv"})
    assert resp.status_code == 401
    assert resp.json()["detail"] == AUTH_REQUIRED_MESSAGE
    assert session.audit_entries == []


def test_endpoint_export_forbidden_for_unauthorized_role(reports_api):
    client, session = reports_api
    resp = client.post(
        "/reports/kpi/export",
        json={"format": "csv"},
        headers=_auth("norole-token"),
    )
    assert resp.status_code == 403
    assert resp.json()["detail"] == INSUFFICIENT_AUTHORIZATION_MESSAGE
    assert session.audit_entries == []
