"""Tests for Approved_Document storage & indexing (Task 9.1).

Covers the service logic (``app.services.approved_document``) and the HTTP
endpoint (``app.api.approved_documents``) for storing a finalised
Contract_Document as an Approved_Document (accepted-pattern reference).

Requirements under test (Task 9.1 → Kebutuhan 4.1, 4.2, 4.3, 4.4, 4.10)
-----------------------------------------------------------------------
- **4.1** — an authorised User's request stores the Approved_Document with its
  metadata (Judul, Document_Category, Tanggal Approval, Pihak when available).
- **4.2** — a missing required metadata field flags the record
  ``metadata_incomplete=True`` and lists the missing fields by name.
- **4.3** — an unauthenticated (401) or unauthorized (403) caller is rejected
  and the Knowledge_Base is left unchanged (no record created).
- **4.4** — the stored content is forwarded to the Indexer with
  ``source_type=APPROVED_DOCUMENT`` so it is a distinguished ``approved_pattern``
  entry; the stored record carries ``index_type="approved_pattern"``.
- **4.10** — the storage action is recorded to the Audit_Log.

Environment note
----------------
These tests do NOT require a live PostgreSQL or any network. The Knowledge_Base
models use PostgreSQL-specific column types and the Indexer needs a database, so
the service is exercised with a lightweight fake ``Session`` plus an injectable
fake ``DocumentIndexer`` — mirroring the Task 5.2 / 6.2 / 7.3 test style. The
endpoint is driven with ``TestClient`` using FastAPI dependency overrides for
the DB session and auth backend.
"""

from __future__ import annotations

import datetime
import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.approved_documents import router as approved_documents_router
from app.auth import AUTH_REQUIRED_MESSAGE, get_auth_backend
from app.auth.dependencies import (
    StaticTokenAuthBackend,
    build_authenticated_user,
)
from app.db import get_db
from app.models.approved_document import (
    APPROVED_PATTERN_INDEX_TYPE,
    ApprovedDocument,
)
from app.models.audit_log import AuditLog
from app.models.enums import IndexSourceType, UserRole
from app.services.approved_document import (
    EVENT_APPROVED_DOCUMENT_STORED,
    ApprovedDocumentInput,
    store_approved_document,
)

# ---------------------------------------------------------------------------
# Test doubles
# ---------------------------------------------------------------------------


class _FakeSession:
    """Records add/flush/commit and simulates server-generated UUID ids."""

    def __init__(self) -> None:
        self.added: list[object] = []
        self.flushed = 0
        self.committed = 0

    def add(self, obj: object) -> None:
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

    @property
    def approved_documents(self) -> list[ApprovedDocument]:
        return [o for o in self.added if isinstance(o, ApprovedDocument)]


class _FakeIndexer:
    """Records every index() call so a test can assert what was forwarded."""

    def __init__(self) -> None:
        self.calls: list[dict] = []

    def index(self, *, text, source_id, source_type):
        self.calls.append(
            {"text": text, "source_id": source_id, "source_type": source_type}
        )


# ===========================================================================
# Service-level tests
# ===========================================================================


def test_store_success_persists_indexes_and_audits():
    """Complete metadata → stored (index_type approved_pattern) + indexed + audited."""
    session = _FakeSession()
    indexer = _FakeIndexer()
    user = build_authenticated_user(
        auth_identity="counsel@corp",
        roles=[UserRole.LEGAL_COUNSEL],
        user_id=str(uuid.uuid4()),
    )

    result = store_approved_document(
        session,
        data=ApprovedDocumentInput(
            judul="NDA Final 2023",
            document_category="NDA",
            tanggal_approval="2023-06-15",
            pihak=["PT A", "PT B"],
            text="Pasal 1 Kerahasiaan ... isi dokumen ...",
        ),
        user=user,
        indexer=indexer,
    )

    assert isinstance(result.record_id, uuid.UUID)
    assert result.metadata_incomplete is False
    assert result.missing_fields == []
    assert result.indexed is True

    # Exactly one ApprovedDocument persisted with the distinguishing marker.
    assert len(session.approved_documents) == 1
    doc = session.approved_documents[0]
    assert doc.judul == "NDA Final 2023"
    assert doc.document_category == "NDA"
    assert doc.tanggal_approval == datetime.date(2023, 6, 15)
    assert doc.pihak == ["PT A", "PT B"]
    assert doc.index_type == APPROVED_PATTERN_INDEX_TYPE
    assert doc.metadata_incomplete is False
    assert doc.missing_fields == []

    # Forwarded to the Indexer as a distinguished approved_pattern entry (4.4).
    assert len(indexer.calls) == 1
    call = indexer.calls[0]
    assert call["source_id"] == doc.id
    assert call["source_type"] is IndexSourceType.APPROVED_DOCUMENT
    assert call["text"] == "Pasal 1 Kerahasiaan ... isi dokumen ..."

    # One storage audit entry recorded (Kebutuhan 4.10), committed atomically.
    stored_entries = [
        e for e in session.audit_entries if e.event_type == EVENT_APPROVED_DOCUMENT_STORED
    ]
    assert len(stored_entries) == 1
    assert stored_entries[0].resource_ref == f"approved_document:{doc.id}"
    assert stored_entries[0].new_value["index_type"] == APPROVED_PATTERN_INDEX_TYPE
    assert session.committed == 1


def test_store_without_pihak_keeps_optional_null():
    """Pihak is optional (Kebutuhan 4.1) → absent parties leave the column null."""
    session = _FakeSession()
    indexer = _FakeIndexer()

    result = store_approved_document(
        session,
        data=ApprovedDocumentInput(
            judul="Perjanjian Sewa Final",
            document_category="Perjanjian Sewa",
            tanggal_approval="2022-01-10",
            text="isi",
        ),
        indexer=indexer,
    )

    assert result.metadata_incomplete is False
    doc = session.approved_documents[0]
    assert doc.pihak is None


def test_store_missing_required_metadata_flags_incomplete():
    """Missing Judul / Document_Category / Tanggal Approval → incomplete + listed (4.2)."""
    session = _FakeSession()
    indexer = _FakeIndexer()

    result = store_approved_document(
        session,
        data=ApprovedDocumentInput(text="isi tanpa metadata"),
        indexer=indexer,
    )

    assert result.metadata_incomplete is True
    assert set(result.missing_fields) == {
        "judul",
        "document_category",
        "tanggal_approval",
    }

    doc = session.approved_documents[0]
    assert doc.metadata_incomplete is True
    assert set(doc.missing_fields) == set(result.missing_fields)
    # The record is still stored + indexed so it can be completed later.
    assert session.committed == 1
    assert len(indexer.calls) == 1
    assert indexer.calls[0]["source_type"] is IndexSourceType.APPROVED_DOCUMENT


def test_store_partial_metadata_lists_only_missing():
    """Only the undeterminable required fields are reported (Kebutuhan 4.2)."""
    session = _FakeSession()

    result = store_approved_document(
        session,
        # Judul + Document_Category supplied; Tanggal Approval unparseable.
        data=ApprovedDocumentInput(
            judul="Kontrak X",
            document_category="Perjanjian Kerja Sama",
            tanggal_approval="not-a-date",
            text="isi",
        ),
        indexer=_FakeIndexer(),
    )

    assert result.metadata_incomplete is True
    assert result.missing_fields == ["tanggal_approval"]


def test_store_accepts_date_object_for_tanggal():
    """A ``date`` value for Tanggal Approval is accepted as complete."""
    session = _FakeSession()
    result = store_approved_document(
        session,
        data=ApprovedDocumentInput(
            judul="Kontrak",
            document_category="NDA",
            tanggal_approval=datetime.date(2021, 3, 1),
            text="isi",
        ),
        indexer=_FakeIndexer(),
    )
    assert result.metadata_incomplete is False
    assert session.approved_documents[0].tanggal_approval == datetime.date(2021, 3, 1)


# ===========================================================================
# Endpoint tests (TestClient + dependency overrides)
# ===========================================================================


@pytest.fixture
def api():
    """A minimal app mounting only the approved-documents router with deps overridden.

    The real service's Indexer path needs a database, so a fake indexer is
    installed by overriding the service's default via monkeypatch-free injection:
    the endpoint calls ``store_approved_document(db, ..., user=user)`` without an
    explicit indexer, so we instead override ``get_db`` with a fake session and
    rely on the service's ``IndexerAdapter`` — which, with the fake session,
    would hit ``index_document``. To keep the endpoint test DB/network-free we
    patch the service's indexer factory via a module-level override.
    """
    import app.api.approved_documents as endpoint_mod

    session = _FakeSession()
    indexer = _FakeIndexer()

    # Wrap the service call so the endpoint uses the recording fake indexer
    # without contacting a database.
    real_store = endpoint_mod.store_approved_document

    def _store_with_fake_indexer(db, *, data, user=None):
        return real_store(db, data=data, user=user, indexer=indexer)

    endpoint_mod.store_approved_document = _store_with_fake_indexer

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
        "unauthorized-token",
        build_authenticated_user(
            auth_identity="biz@corp",
            roles=[UserRole.BUSINESS_PROCUREMENT],
        ),
    )

    app = FastAPI()
    app.include_router(approved_documents_router)
    app.dependency_overrides[get_db] = lambda: session
    app.dependency_overrides[get_auth_backend] = lambda: backend

    client = TestClient(app)
    try:
        yield client, session, indexer
    finally:
        endpoint_mod.store_approved_document = real_store


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_endpoint_store_success_returns_id(api):
    client, session, indexer = api
    resp = client.post(
        "/approved-documents",
        headers=_auth("counsel-token"),
        json={
            "judul": "NDA Final",
            "document_category": "NDA",
            "tanggal_approval": "2023-06-15",
            "pihak": ["PT A", "PT B"],
            "text": "Pasal 1 ... isi ...",
        },
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["status"] == "stored"
    assert body["metadata_incomplete"] is False
    assert body["missing_fields"] == []
    assert body["indexed"] is True
    uuid.UUID(body["approved_document_id"])

    assert len(session.approved_documents) == 1
    assert session.approved_documents[0].index_type == APPROVED_PATTERN_INDEX_TYPE
    assert indexer.calls[0]["source_type"] is IndexSourceType.APPROVED_DOCUMENT


def test_endpoint_store_incomplete_metadata(api):
    client, session, _ = api
    resp = client.post(
        "/approved-documents",
        headers=_auth("counsel-token"),
        json={"text": "isi tanpa metadata"},
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["status"] == "stored_incomplete"
    assert body["metadata_incomplete"] is True
    assert set(body["missing_fields"]) == {
        "judul",
        "document_category",
        "tanggal_approval",
    }


def test_endpoint_requires_authentication_leaves_kb_unchanged(api):
    """Unauthenticated → 401; no record created (Kebutuhan 4.3)."""
    client, session, indexer = api
    resp = client.post(
        "/approved-documents",
        json={
            "judul": "NDA",
            "document_category": "NDA",
            "tanggal_approval": "2023-01-01",
        },
    )
    assert resp.status_code == 401
    assert resp.json()["detail"] == AUTH_REQUIRED_MESSAGE
    # Knowledge_Base unchanged: no record, no index, no audit, no commit.
    assert session.approved_documents == []
    assert indexer.calls == []
    assert session.committed == 0


def test_endpoint_rejects_unauthorized_role_leaves_kb_unchanged(api):
    """Authenticated but unauthorized → 403; no record created (Kebutuhan 4.3)."""
    client, session, indexer = api
    resp = client.post(
        "/approved-documents",
        headers=_auth("unauthorized-token"),
        json={
            "judul": "NDA",
            "document_category": "NDA",
            "tanggal_approval": "2023-01-01",
        },
    )
    assert resp.status_code == 403
    # Knowledge_Base unchanged for an unauthorized caller.
    assert session.approved_documents == []
    assert indexer.calls == []
    assert session.committed == 0
