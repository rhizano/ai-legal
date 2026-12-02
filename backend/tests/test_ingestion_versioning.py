"""Tests for the Ingestion_Engine Task 5.2 slice.

Covers duplicate detection, full required/hierarchical metadata completeness,
Status enum validation, and the ``PATCH /regulations/{id}/status`` version
-control endpoint layered on top of the Task 5.1 ingestion service.

Requirements under test (Task 5.2):
- **Kebutuhan 1.5** — a duplicate (same Jenis+Nomor+Tahun) returns a duplicate
  notification identifying the existing record, keeps the old record unchanged,
  and creates no second record.
- **Kebutuhan 2.1 / 2.3** — the full required metadata set (Jenis, Nomor, Tahun,
  Judul, Status, Tanggal Berlaku) is captured; missing required fields are
  reported in ``missing_fields`` and flag the record incomplete. Hierarchical
  locators (Bab/Pasal/Ayat) are recorded when present.
- **Kebutuhan 2.2** — Status is constrained to {Aktif, Diubah, Dicabut}; any
  other value is rejected with an indicative error (no record created).
- **Kebutuhan 2.4** — a Status change records the acting User, previous Status,
  new Status, and timestamp to the Audit_Log.
- **Kebutuhan 2.5 / 2.6** — the grounding-eligibility helper excludes Dicabut
  and includes Aktif.

Environment note
----------------
Like ``tests/test_ingestion.py`` these tests do NOT require a live PostgreSQL.
The Knowledge_Base models use PostgreSQL-specific column types, so the service
is exercised with a lightweight fake ``Session`` plus injectable fake
duplicate-lookup / by-id-fetcher abstractions (``RegulationLookup`` /
``RegulationFetcher``). The endpoints are driven with ``TestClient`` using
FastAPI dependency overrides, so no database or S3 is contacted.
"""

from __future__ import annotations

import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.ingestion import router as ingestion_router
from app.api.regulations import router as regulations_router
from app.auth import AUTH_REQUIRED_MESSAGE, get_auth_backend
from app.auth.dependencies import StaticTokenAuthBackend, build_authenticated_user
from app.db import get_db
from app.models.audit_log import AuditLog
from app.models.enums import JenisPeraturan, RegulationStatus, UserRole
from app.models.regulation_document import RegulationDocument
from app.services.ingestion import (
    InvalidStatusError,
    RegulationMetadataInput,
    RegulationNotFoundError,
    StatusUpdateResult,
    ingest_regulation,
    is_eligible_for_grounding,
    resolve_status,
    update_regulation_status,
)
from app.services.object_storage import InMemoryObjectStorage, get_object_storage

# ---------------------------------------------------------------------------
# Test doubles
# ---------------------------------------------------------------------------


class _FakeSession:
    """Records add/flush/commit, simulates UUID ids, and supports ``get``.

    Extends the fake session from ``test_ingestion.py`` with a ``get`` method so
    the default ``SessionRegulationFetcher`` path can be exercised too, and with
    a seeded-records map so a status update can find an existing record.
    """

    def __init__(self) -> None:
        self.added: list[object] = []
        self.flushed = 0
        self.committed = 0
        self.rolled_back = 0
        self._store: dict[uuid.UUID, object] = {}

    def seed(self, obj: object) -> None:
        """Pre-populate a record so ``get`` can return it (e.g. for updates)."""
        self._store[obj.id] = obj

    def add(self, obj: object) -> None:
        self.added.append(obj)
        if getattr(obj, "id", None) is not None:
            self._store[obj.id] = obj

    def flush(self) -> None:
        self.flushed += 1
        for obj in self.added:
            if getattr(obj, "id", None) is None:
                obj.id = uuid.uuid4()
                self._store[obj.id] = obj

    def commit(self) -> None:
        self.committed += 1

    def rollback(self) -> None:
        self.rolled_back += 1

    def get(self, _cls: type, ident: uuid.UUID) -> object | None:
        return self._store.get(ident)

    # -- Convenience accessors --------------------------------------------

    def records_of(self, cls: type) -> list[object]:
        return [o for o in self.added if isinstance(o, cls)]

    @property
    def audit_entries(self) -> list[AuditLog]:
        return [o for o in self.added if isinstance(o, AuditLog)]


class _FakeLookup:
    """Injectable duplicate lookup returning a preset existing id (or None)."""

    def __init__(self, existing: uuid.UUID | None = None) -> None:
        self.existing = existing
        self.calls: list[tuple[str, str, int]] = []

    def find_by_identity(self, *, jenis: str, nomor: str, tahun: int):
        self.calls.append((jenis, nomor, tahun))
        return self.existing


class _FakeFetcher:
    """Injectable by-id fetcher backed by a dict of seeded records."""

    def __init__(self, records: dict[uuid.UUID, RegulationDocument]) -> None:
        self._records = records

    def get(self, regulation_id: uuid.UUID) -> RegulationDocument | None:
        return self._records.get(regulation_id)


def _storage() -> InMemoryObjectStorage:
    return InMemoryObjectStorage()


def _full_metadata(**overrides: str | None) -> RegulationMetadataInput:
    base = dict(
        jenis="UU",
        nomor="11",
        tahun="2008",
        judul="ITE",
        status="Aktif",
        tanggal_berlaku="2008-04-21",
    )
    base.update(overrides)
    return RegulationMetadataInput(**base)  # type: ignore[arg-type]


def _make_regulation(
    *,
    status: str = RegulationStatus.AKTIF.value,
    jenis: str = JenisPeraturan.UU.value,
    nomor: str = "11",
    tahun: int = 2008,
) -> RegulationDocument:
    import datetime

    reg = RegulationDocument(
        jenis_peraturan=jenis,
        nomor=nomor,
        tahun=tahun,
        judul="ITE",
        status=status,
        tanggal_berlaku=datetime.date(2008, 4, 21),
        source="manual",
        file_ref="memory://regulations/seed",
        metadata_incomplete=False,
        missing_fields=[],
    )
    reg.id = uuid.uuid4()
    return reg


# ===========================================================================
# Duplicate detection (Kebutuhan 1.5)
# ===========================================================================


def test_duplicate_returns_notification_and_creates_no_second_record():
    """Same Jenis+Nomor+Tahun → duplicate result, no second record, no file."""
    existing_id = uuid.uuid4()
    session = _FakeSession()
    storage = _storage()
    lookup = _FakeLookup(existing=existing_id)

    result = ingest_regulation(
        session,
        data=b"%PDF-1.7 duplicate",
        filename="UU-11-2008.pdf",
        content_type="application/pdf",
        metadata=_full_metadata(),
        storage=storage,
        lookup=lookup,
    )

    # Duplicate notification identifying the existing record (Kebutuhan 1.5).
    assert result.duplicate is True
    assert result.record_id == existing_id
    assert result.file_ref == ""

    # The old record is kept unchanged and NO second record is created.
    assert session.records_of(RegulationDocument) == []
    # No audit entry and nothing committed/stored for a rejected duplicate.
    assert session.audit_entries == []
    assert session.committed == 0
    assert len(storage._objects) == 0
    # The lookup was consulted with the identity triple.
    assert lookup.calls == [(JenisPeraturan.UU.value, "11", 2008)]


def test_non_duplicate_creates_record():
    """No existing match → a single new record is stored normally."""
    session = _FakeSession()
    storage = _storage()
    lookup = _FakeLookup(existing=None)

    result = ingest_regulation(
        session,
        data=b"%PDF-1.7 fresh",
        filename="UU-11-2008.pdf",
        content_type="application/pdf",
        metadata=_full_metadata(),
        storage=storage,
        lookup=lookup,
    )

    assert result.duplicate is False
    assert isinstance(result.record_id, uuid.UUID)
    assert len(session.records_of(RegulationDocument)) == 1
    assert session.committed == 1
    assert len(storage._objects) == 1


def test_incomplete_identity_skips_duplicate_check_and_stores():
    """When Jenis/Nomor/Tahun aren't all determinable, store (no dup lookup)."""
    session = _FakeSession()
    lookup = _FakeLookup(existing=uuid.uuid4())  # would match if consulted

    result = ingest_regulation(
        session,
        data=b"bytes",
        filename="draft.pdf",
        content_type="application/pdf",
        metadata=RegulationMetadataInput(nomor="11", tahun="2008"),  # no jenis
        storage=_storage(),
        lookup=lookup,
    )

    # Lookup never consulted (identity incomplete) and a record is created.
    assert lookup.calls == []
    assert result.duplicate is False
    assert len(session.records_of(RegulationDocument)) == 1


# ===========================================================================
# Required + hierarchical metadata & completeness (Kebutuhan 2.1, 2.3)
# ===========================================================================


def test_full_required_metadata_marks_complete_and_records_hierarchy():
    """All required fields + hierarchical locators → complete, locators stored."""
    session = _FakeSession()
    result = ingest_regulation(
        session,
        data=b"bytes",
        filename="UU-11-2008.pdf",
        content_type="application/pdf",
        metadata=_full_metadata(bab="Bab I", pasal="Pasal 1", ayat="Ayat 2"),
        storage=_storage(),
        lookup=_FakeLookup(),
    )

    assert result.metadata_incomplete is False
    assert result.missing_fields == []

    reg = session.records_of(RegulationDocument)[0]
    assert reg.status == RegulationStatus.AKTIF.value
    assert str(reg.tanggal_berlaku) == "2008-04-21"
    assert reg.bab == "Bab I"
    assert reg.pasal == "Pasal 1"
    assert reg.ayat == "Ayat 2"


def test_missing_required_fields_listed_in_full():
    """Missing Status + Tanggal Berlaku are reported (Judul falls back to name)."""
    session = _FakeSession()
    result = ingest_regulation(
        session,
        data=b"bytes",
        filename="UU-11-2008.pdf",
        content_type="application/pdf",
        # Supply identity so the record stores; omit status + tanggal_berlaku.
        metadata=RegulationMetadataInput(
            jenis="UU", nomor="11", tahun="2008", judul="ITE"
        ),
        storage=_storage(),
        lookup=_FakeLookup(),
    )

    assert result.metadata_incomplete is True
    assert set(result.missing_fields) == {"status", "tanggal_berlaku"}
    # A sensible default Status is stored while the record stays flagged.
    reg = session.records_of(RegulationDocument)[0]
    assert reg.status == RegulationStatus.AKTIF.value


def test_all_required_missing_when_nothing_supplied():
    """Nothing supplied → every required field is reported missing.

    Judul falls back to the filename for a readable record but is still listed
    as missing since no real title was provided (Kebutuhan 2.3).
    """
    session = _FakeSession()
    result = ingest_regulation(
        session,
        data=b"bytes",
        filename="unknown.pdf",
        content_type="application/pdf",
        metadata=RegulationMetadataInput(),
        storage=_storage(),
        lookup=_FakeLookup(),
    )
    assert set(result.missing_fields) == {
        "jenis_peraturan",
        "nomor",
        "tahun",
        "judul",
        "status",
        "tanggal_berlaku",
    }
    # Judul still falls back to the filename on the stored record.
    reg = session.records_of(RegulationDocument)[0]
    assert reg.judul == "unknown.pdf"


# ===========================================================================
# Status enum validation (Kebutuhan 2.2)
# ===========================================================================


def test_invalid_status_on_ingest_rejected_no_record():
    """A Status outside the enum is rejected before any write (Kebutuhan 2.2)."""
    session = _FakeSession()
    storage = _storage()

    with pytest.raises(InvalidStatusError) as excinfo:
        ingest_regulation(
            session,
            data=b"bytes",
            filename="UU-11-2008.pdf",
            content_type="application/pdf",
            metadata=_full_metadata(status="Berlaku"),  # not in the enum
            storage=storage,
            lookup=_FakeLookup(),
        )

    msg = str(excinfo.value)
    assert "Berlaku" in msg
    for allowed in ("Aktif", "Diubah", "Dicabut"):
        assert allowed in msg
    # No record created, nothing stored, nothing committed.
    assert session.records_of(RegulationDocument) == []
    assert session.committed == 0
    assert len(storage._objects) == 0


@pytest.mark.parametrize("value", ["Aktif", "diubah", "DICABUT"])
def test_resolve_status_accepts_enum_case_insensitively(value):
    resolved = resolve_status(value)
    assert resolved is not None
    assert resolved.value in {"Aktif", "Diubah", "Dicabut"}


def test_resolve_status_none_for_absent():
    assert resolve_status(None) is None
    assert resolve_status("  ") is None


# ===========================================================================
# PATCH status — service level (Kebutuhan 2.4)
# ===========================================================================


def test_update_status_changes_value_and_writes_audit():
    """Status change updates the record and audits previous/new (Kebutuhan 2.4)."""
    reg = _make_regulation(status=RegulationStatus.AKTIF.value)
    session = _FakeSession()
    fetcher = _FakeFetcher({reg.id: reg})
    user = build_authenticated_user(
        auth_identity="co@corp",
        roles=[UserRole.LEGAL_OFFICER],
        user_id=str(uuid.uuid4()),
    )

    result = update_regulation_status(
        session,
        regulation_id=reg.id,
        new_status="Dicabut",
        user=user,
        fetcher=fetcher,
    )

    assert isinstance(result, StatusUpdateResult)
    assert result.previous_status == RegulationStatus.AKTIF.value
    assert result.new_status == RegulationStatus.DICABUT.value
    # The record's Status was actually changed.
    assert reg.status == RegulationStatus.DICABUT.value

    # Exactly one Audit_Log entry capturing previous + new status, committed.
    assert len(session.audit_entries) == 1
    entry = session.audit_entries[0]
    assert entry.event_type == "regulation.status_changed"
    assert entry.previous_value == {"status": "Aktif"}
    assert entry.new_value == {"status": "Dicabut"}
    assert session.committed == 1


def test_update_status_invalid_value_rejected():
    reg = _make_regulation()
    session = _FakeSession()
    fetcher = _FakeFetcher({reg.id: reg})

    with pytest.raises(InvalidStatusError):
        update_regulation_status(
            session,
            regulation_id=reg.id,
            new_status="Pending",
            fetcher=fetcher,
        )
    # Record unchanged, nothing audited or committed.
    assert reg.status == RegulationStatus.AKTIF.value
    assert session.audit_entries == []
    assert session.committed == 0


def test_update_status_unknown_record_raises_not_found():
    session = _FakeSession()
    fetcher = _FakeFetcher({})
    with pytest.raises(RegulationNotFoundError):
        update_regulation_status(
            session,
            regulation_id=uuid.uuid4(),
            new_status="Diubah",
            fetcher=fetcher,
        )
    assert session.committed == 0


# ===========================================================================
# Grounding eligibility helper (Kebutuhan 2.5, 2.6)
# ===========================================================================


def test_grounding_eligibility_excludes_dicabut_includes_aktif():
    assert is_eligible_for_grounding(RegulationStatus.AKTIF.value) is True
    assert is_eligible_for_grounding(RegulationStatus.DIUBAH.value) is True
    assert is_eligible_for_grounding(RegulationStatus.DICABUT.value) is False


# ===========================================================================
# Endpoint tests — PATCH /regulations/{id}/status & duplicate ingestion
# ===========================================================================


@pytest.fixture
def api():
    """Minimal app mounting ingestion + regulations routers with overrides.

    The duplicate-lookup / fetcher are injected through the service's default
    session-backed path, so the fake session's ``get`` plus a seeded record
    drive the status endpoint, and a dependency-overridden lookup is not needed
    for the duplicate ingestion path (handled at the service level above). Here
    the endpoint tests focus on HTTP status mapping and authorization.
    """
    session = _FakeSession()
    storage = InMemoryObjectStorage()

    backend = StaticTokenAuthBackend()
    backend.register(
        "co-token",
        build_authenticated_user(
            auth_identity="co@corp",
            roles=[UserRole.LEGAL_OFFICER],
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
    app.include_router(ingestion_router)
    app.include_router(regulations_router)
    app.dependency_overrides[get_db] = lambda: session
    app.dependency_overrides[get_object_storage] = lambda: storage
    app.dependency_overrides[get_auth_backend] = lambda: backend

    client = TestClient(app)
    return client, session, storage


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_endpoint_patch_status_success(api):
    client, session, _ = api
    reg = _make_regulation(status=RegulationStatus.AKTIF.value)
    session.seed(reg)

    resp = client.patch(
        f"/regulations/{reg.id}/status",
        headers=_auth("co-token"),
        json={"status": "Diubah"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["regulation_id"] == str(reg.id)
    assert body["previous_status"] == "Aktif"
    assert body["new_status"] == "Diubah"
    assert reg.status == "Diubah"
    # The change is recorded to the Audit_Log (Kebutuhan 2.4).
    assert any(
        e.event_type == "regulation.status_changed" for e in session.audit_entries
    )


def test_endpoint_patch_status_invalid_value_422(api):
    client, session, _ = api
    reg = _make_regulation()
    session.seed(reg)

    resp = client.patch(
        f"/regulations/{reg.id}/status",
        headers=_auth("co-token"),
        json={"status": "Berlaku"},
    )
    assert resp.status_code == 422, resp.text
    detail = resp.json()["detail"]
    for allowed in ("Aktif", "Diubah", "Dicabut"):
        assert allowed in detail
    # Record unchanged.
    assert reg.status == RegulationStatus.AKTIF.value


def test_endpoint_patch_status_unknown_record_404(api):
    client, _, _ = api
    resp = client.patch(
        f"/regulations/{uuid.uuid4()}/status",
        headers=_auth("co-token"),
        json={"status": "Dicabut"},
    )
    assert resp.status_code == 404, resp.text


def test_endpoint_patch_status_requires_authentication(api):
    client, session, _ = api
    reg = _make_regulation()
    session.seed(reg)
    resp = client.patch(
        f"/regulations/{reg.id}/status",
        json={"status": "Dicabut"},
    )
    assert resp.status_code == 401
    assert resp.json()["detail"] == AUTH_REQUIRED_MESSAGE
    # Status untouched.
    assert reg.status == RegulationStatus.AKTIF.value


def test_endpoint_patch_status_unauthorized_role_403(api):
    client, session, _ = api
    reg = _make_regulation()
    session.seed(reg)
    resp = client.patch(
        f"/regulations/{reg.id}/status",
        headers=_auth("unauthorized-token"),
        json={"status": "Dicabut"},
    )
    assert resp.status_code == 403
    assert reg.status == RegulationStatus.AKTIF.value


def test_endpoint_ingest_invalid_status_422_no_record(api):
    """An invalid Status on ingestion is rejected with 422 and creates no record."""
    client, session, storage = api
    resp = client.post(
        "/ingestion/regulations",
        headers=_auth("co-token"),
        data={
            "jenis": "UU",
            "nomor": "11",
            "tahun": "2008",
            "judul": "ITE",
            "status": "Berlaku",
            "tanggal_berlaku": "2008-04-21",
        },
        files={"file": ("UU-11-2008.pdf", b"%PDF-1.7", "application/pdf")},
    )
    assert resp.status_code == 422, resp.text
    assert session.records_of(RegulationDocument) == []
    assert len(storage._objects) == 0
