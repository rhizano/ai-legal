"""Tests for the Ingestion_Engine Task 5.1 slice.

Covers the service logic (``app.services.ingestion``), the object-storage
abstraction (``app.services.object_storage``), and the HTTP endpoints
(``app.api.ingestion``) for manual ingestion of regulations and legal articles.

Requirements under test (Task 5.1):
- Kebutuhan 1.1/1.2 — a supported file up to 50 MB is stored and a confirmation
  with the record id is returned.
- Kebutuhan 1.3 — basic metadata (Jenis/Nomor/Tahun) is extracted; when it
  cannot be determined the record is flagged incomplete with the missing fields.
- Kebutuhan 1.4 — an unsupported format is rejected *without creating any
  record*, with a message listing the supported formats.

Environment note
----------------
These tests do NOT require a live PostgreSQL instance. The Knowledge_Base models
use PostgreSQL-specific column types (native ENUM, ``ARRAY``, ``UUID``, ``JSONB``)
that SQLite cannot host, so the service is exercised with a lightweight fake
``Session`` that records ``add``/``flush``/``commit`` and simulates the
server-generated UUID primary key on flush (the same approach used by
``tests/test_audit_log.py``). The endpoints are driven with ``TestClient`` using
FastAPI dependency overrides for the DB session, object storage, and auth
backend, so no database or S3 is contacted.
"""

from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient

from app.api.ingestion import router as ingestion_router
from app.auth import AUTH_REQUIRED_MESSAGE, get_auth_backend
from app.auth.dependencies import StaticTokenAuthBackend, build_authenticated_user
from app.db import get_db
from app.models.audit_log import AuditLog
from app.models.enums import JenisPeraturan, RecordSource, UserRole
from app.models.legal_article import LegalArticle
from app.models.regulation_document import RegulationDocument
from app.services.ingestion import (
    ArticleMetadataInput,
    EmptyFileError,
    FileTooLargeError,
    RegulationMetadataInput,
    UnsupportedFormatError,
    ingest_article,
    ingest_regulation,
)
from app.services.object_storage import (
    InMemoryObjectStorage,
    get_object_storage,
)

# ---------------------------------------------------------------------------
# Test doubles
# ---------------------------------------------------------------------------


class _EmptyScalars:
    """Scalar result wrapper that yields no rows (``first()`` → None)."""

    def first(self) -> None:
        return None


class _EmptyResult:
    """Minimal stand-in for a SQLAlchemy ``Result`` with no matching rows."""

    def scalars(self) -> _EmptyScalars:
        return _EmptyScalars()


class _FakeSession:
    """Records add/flush/commit and simulates server-generated UUID ids.

    Mirrors the fake session used in test_audit_log but also tracks commit and
    rollback so the transactional contract can be asserted.
    """

    def __init__(self, *, fail_on_flush: bool = False) -> None:
        self.added: list[object] = []
        self.flushed = 0
        self.committed = 0
        self.rolled_back = 0
        self._fail_on_flush = fail_on_flush
        # Records fetchable by ``get(cls, id)`` — populated via ``seed`` so the
        # download endpoints (which load by primary key) can be exercised.
        self._store: dict[object, object] = {}

    def add(self, obj: object) -> None:
        self.added.append(obj)

    def seed(self, obj: object) -> object:
        """Register ``obj`` so ``get(type(obj), obj.id)`` returns it."""
        self._store[obj.id] = obj
        return obj

    def get(self, _cls: type, ident: object) -> object | None:
        return self._store.get(ident)

    def flush(self) -> None:
        self.flushed += 1
        if self._fail_on_flush:
            raise RuntimeError("simulated write failure")
        for obj in self.added:
            if getattr(obj, "id", None) is None:
                obj.id = uuid.uuid4()

    def commit(self) -> None:
        self.committed += 1

    def rollback(self) -> None:
        self.rolled_back += 1

    def execute(self, _stmt: object) -> _EmptyResult:
        """Stand in for the duplicate-detection SELECT with an empty result.

        Task 5.2 added a duplicate lookup via ``SessionRegulationLookup`` which
        issues ``session.execute(select(...))``. These Task 5.1 tests never
        seed an existing record, so the lookup should always miss; returning an
        empty result keeps ingestion on the normal store path.
        """
        return _EmptyResult()

    # -- Convenience accessors for assertions ------------------------------

    def records_of(self, cls: type) -> list[object]:
        return [o for o in self.added if isinstance(o, cls)]

    @property
    def audit_entries(self) -> list[AuditLog]:
        return [o for o in self.added if isinstance(o, AuditLog)]


def _storage() -> InMemoryObjectStorage:
    return InMemoryObjectStorage()


# ===========================================================================
# Service-level tests — ingest_regulation
# ===========================================================================


def test_ingest_regulation_success_returns_id_and_stores(monkeypatch):
    """Supported file + complete basic metadata → stored record + audit + file."""
    session = _FakeSession()
    storage = _storage()
    data = b"%PDF-1.7 regulation bytes"

    result = ingest_regulation(
        session,
        data=data,
        filename="UU-11-2008.pdf",
        content_type="application/pdf",
        metadata=RegulationMetadataInput(
            jenis="UU",
            nomor="11",
            tahun="2008",
            judul="ITE",
            status="Aktif",
            tanggal_berlaku="2008-04-21",
        ),
        storage=storage,
    )

    # A confirmation identifying the stored record is returned (Kebutuhan 1.1).
    assert isinstance(result.record_id, uuid.UUID)
    assert result.metadata_incomplete is False
    assert result.missing_fields == []

    # Exactly one Regulation_Document persisted as a manual upload.
    regs = session.records_of(RegulationDocument)
    assert len(regs) == 1
    reg = regs[0]
    assert reg.jenis_peraturan == JenisPeraturan.UU.value
    assert reg.nomor == "11"
    assert reg.tahun == 2008
    assert reg.judul == "ITE"
    assert reg.source == RecordSource.MANUAL.value
    assert reg.metadata_incomplete is False
    assert reg.missing_fields == []

    # Original bytes stored in object storage under the returned file_ref.
    assert reg.file_ref == result.file_ref
    assert storage.exists(result.file_ref)
    assert storage.get(result.file_ref) == data

    # One Audit_Log entry written in the same transaction, then committed.
    assert len(session.audit_entries) == 1
    assert session.audit_entries[0].event_type == "regulation.ingested"
    assert session.committed == 1


def test_ingest_regulation_incomplete_metadata_flags_missing_fields():
    """Undeterminable required fields → incomplete flag + missing fields.

    Task 5.2 (Kebutuhan 2.1/2.3) widened the required set from the Task 5.1
    Jenis/Nomor/Tahun basis to the full required metadata: Jenis, Nomor, Tahun,
    Judul, Status, and Tanggal Berlaku. With nothing supplied every required
    field except Judul (which falls back to the filename) is missing.
    """
    session = _FakeSession()
    storage = _storage()

    result = ingest_regulation(
        session,
        data=b"plain regulation text",
        filename="draft.txt",
        content_type="text/plain",
        metadata=RegulationMetadataInput(),  # nothing supplied
        storage=storage,
    )

    assert result.metadata_incomplete is True
    assert set(result.missing_fields) == {
        "jenis_peraturan",
        "nomor",
        "tahun",
        "judul",
        "status",
        "tanggal_berlaku",
    }

    reg = session.records_of(RegulationDocument)[0]
    assert reg.metadata_incomplete is True
    assert set(reg.missing_fields) == set(result.missing_fields)
    # Judul falls back to filename when not provided so the record is readable.
    assert reg.judul == "draft.txt"
    # The record is still stored (metadata can be completed later).
    assert session.committed == 1


def test_ingest_regulation_partial_metadata_flags_only_missing():
    """Only the undeterminable required fields are listed.

    Jenis is unknown ("NotAType"); Judul/Status/Tanggal Berlaku are supplied, so
    only ``jenis_peraturan`` is reported as missing (Kebutuhan 2.3).
    """
    session = _FakeSession()
    result = ingest_regulation(
        session,
        data=b"bytes",
        filename="reg.docx",
        content_type=None,
        metadata=RegulationMetadataInput(
            jenis="NotAType",
            nomor="5",
            tahun="2020",
            judul="Judul",
            status="Aktif",
            tanggal_berlaku="2020-01-01",
        ),
        storage=_storage(),
    )
    assert result.metadata_incomplete is True
    assert result.missing_fields == ["jenis_peraturan"]


def test_ingest_regulation_unsupported_format_creates_no_record():
    """Unsupported format → raise, no record, no audit entry, no commit (Kebutuhan 1.4)."""
    session = _FakeSession()
    storage = _storage()

    with pytest.raises(UnsupportedFormatError) as excinfo:
        ingest_regulation(
            session,
            data=b"an image, not a document",
            filename="scan.png",
            content_type="image/png",
            metadata=RegulationMetadataInput(jenis="UU", nomor="1", tahun="2020"),
            storage=storage,
        )

    # Message identifies the unsupported format and lists supported formats.
    msg = str(excinfo.value)
    assert ".png" in msg or "png" in msg
    for ext in (".pdf", ".docx", ".txt", ".html"):
        assert ext in msg

    # No record, no audit entry, nothing stored, no commit.
    assert session.added == []
    assert session.committed == 0
    assert len(storage._objects) == 0


def test_ingest_regulation_oversize_rejected_no_record(monkeypatch):
    """A file over the 50 MB limit is rejected before any write (Kebutuhan 1.1)."""
    from app import config
    from app.services import ingestion as ingestion_mod

    # Shrink the limit to keep the test fast while exercising the same code path.
    monkeypatch.setattr(
        ingestion_mod,
        "get_settings",
        lambda: config.Settings(max_upload_mb=1),
    )
    session = _FakeSession()
    storage = _storage()
    too_big = b"x" * (1 * 1024 * 1024 + 1)

    with pytest.raises(FileTooLargeError):
        ingest_regulation(
            session,
            data=too_big,
            filename="big.pdf",
            content_type="application/pdf",
            metadata=RegulationMetadataInput(jenis="UU", nomor="1", tahun="2020"),
            storage=storage,
        )
    assert session.added == []
    assert len(storage._objects) == 0


def test_ingest_regulation_empty_file_rejected():
    session = _FakeSession()
    with pytest.raises(EmptyFileError):
        ingest_regulation(
            session,
            data=b"",
            filename="empty.pdf",
            content_type="application/pdf",
            metadata=RegulationMetadataInput(),
            storage=_storage(),
        )
    assert session.added == []


def test_ingest_regulation_accepts_format_by_content_type_when_no_extension():
    """An extensionless name is accepted when the content type is supported."""
    session = _FakeSession()
    result = ingest_regulation(
        session,
        data=b"bytes",
        filename="regulation-no-ext",
        content_type="application/pdf",
        metadata=RegulationMetadataInput(
            jenis="PP",
            nomor="7",
            tahun="2019",
            judul="PP 7/2019",
            status="Aktif",
            tanggal_berlaku="2019-02-01",
        ),
        storage=_storage(),
    )
    assert result.metadata_incomplete is False


# ===========================================================================
# Service-level tests — ingest_article
# ===========================================================================


def test_ingest_article_success_returns_id():
    session = _FakeSession()
    storage = _storage()
    result = ingest_article(
        session,
        data=b"<html>legal analysis</html>",
        filename="analysis.html",
        content_type="text/html",
        metadata=ArticleMetadataInput(
            judul="Analisis UU ITE", sumber="Hukumonline", tahun="2021"
        ),
        storage=storage,
    )
    assert isinstance(result.record_id, uuid.UUID)
    assert result.metadata_incomplete is False

    art = session.records_of(LegalArticle)[0]
    assert art.judul == "Analisis UU ITE"
    assert art.sumber == "Hukumonline"
    assert art.tahun == 2021
    assert art.source == RecordSource.MANUAL.value
    assert storage.get(result.file_ref) == b"<html>legal analysis</html>"
    assert session.audit_entries[0].event_type == "article.ingested"
    assert session.committed == 1


def test_ingest_article_incomplete_metadata_flags_missing():
    session = _FakeSession()
    result = ingest_article(
        session,
        data=b"text",
        filename="note.txt",
        content_type="text/plain",
        metadata=ArticleMetadataInput(),
        storage=_storage(),
    )
    assert result.metadata_incomplete is True
    assert set(result.missing_fields) == {"judul", "sumber", "tahun"}


def test_ingest_article_unsupported_format_creates_no_record():
    session = _FakeSession()
    storage = _storage()
    with pytest.raises(UnsupportedFormatError):
        ingest_article(
            session,
            data=b"data",
            filename="archive.zip",
            content_type="application/zip",
            metadata=ArticleMetadataInput(judul="x", sumber="y", tahun="2020"),
            storage=storage,
        )
    assert session.added == []
    assert len(storage._objects) == 0


# ===========================================================================
# Object storage abstraction
# ===========================================================================


def test_in_memory_storage_roundtrip_and_unique_refs():
    storage = InMemoryObjectStorage()
    ref1 = storage.put(data=b"a", filename="x.pdf", category="regulations")
    ref2 = storage.put(data=b"b", filename="x.pdf", category="regulations")
    assert ref1 != ref2  # unique per object even with the same filename
    assert storage.get(ref1) == b"a"
    assert storage.get(ref2) == b"b"
    assert storage.exists(ref1)
    assert not storage.exists("memory://regulations/does-not-exist")
    with pytest.raises(KeyError):
        storage.get("memory://regulations/missing")


# ===========================================================================
# Endpoint tests (TestClient + dependency overrides)
# ===========================================================================


@pytest.fixture
def api():
    """A minimal app mounting only the ingestion router with overridden deps."""
    from fastapi import FastAPI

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
    app.dependency_overrides[get_db] = lambda: session
    app.dependency_overrides[get_object_storage] = lambda: storage
    app.dependency_overrides[get_auth_backend] = lambda: backend

    client = TestClient(app)
    return client, session, storage


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_endpoint_regulation_upload_success_returns_id(api):
    client, session, storage = api
    resp = client.post(
        "/ingestion/regulations",
        headers=_auth("co-token"),
        data={
            "jenis": "UU",
            "nomor": "11",
            "tahun": "2008",
            "judul": "ITE",
            "status": "Aktif",
            "tanggal_berlaku": "2008-04-21",
        },
        files={"file": ("UU-11-2008.pdf", b"%PDF-1.7 data", "application/pdf")},
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["status"] == "stored"
    assert body["metadata_incomplete"] is False
    assert body["missing_fields"] == []
    # The returned id identifies the stored record.
    uuid.UUID(body["regulation_id"])
    assert len(session.records_of(RegulationDocument)) == 1
    assert storage.exists(body["file_ref"])


def test_endpoint_regulation_incomplete_metadata(api):
    client, session, _ = api
    resp = client.post(
        "/ingestion/regulations",
        headers=_auth("co-token"),
        files={"file": ("draft.txt", b"text", "text/plain")},
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["status"] == "stored_incomplete"
    assert body["metadata_incomplete"] is True
    # Judul falls back to the filename for storage but is still reported missing
    # since no real title was supplied (Kebutuhan 2.3).
    assert set(body["missing_fields"]) == {
        "jenis_peraturan",
        "nomor",
        "tahun",
        "judul",
        "status",
        "tanggal_berlaku",
    }


def test_endpoint_regulation_unsupported_format_415_no_record(api):
    client, session, storage = api
    resp = client.post(
        "/ingestion/regulations",
        headers=_auth("co-token"),
        files={"file": ("scan.png", b"\x89PNG", "image/png")},
    )
    assert resp.status_code == 415, resp.text
    # Message lists the supported formats (Kebutuhan 1.4).
    detail = resp.json()["detail"]
    for ext in (".pdf", ".docx", ".txt", ".html"):
        assert ext in detail
    # No record created and nothing stored.
    assert session.records_of(RegulationDocument) == []
    assert len(storage._objects) == 0


def test_endpoint_regulation_oversize_413(api, monkeypatch):
    from app import config
    from app.services import ingestion as ingestion_mod

    monkeypatch.setattr(
        ingestion_mod,
        "get_settings",
        lambda: config.Settings(max_upload_mb=1),
    )
    client, session, storage = api
    resp = client.post(
        "/ingestion/regulations",
        headers=_auth("co-token"),
        data={"jenis": "UU", "nomor": "1", "tahun": "2020"},
        files={
            "file": ("big.pdf", b"x" * (1 * 1024 * 1024 + 1), "application/pdf")
        },
    )
    assert resp.status_code == 413, resp.text
    assert session.records_of(RegulationDocument) == []
    assert len(storage._objects) == 0


def test_endpoint_article_upload_success(api):
    client, session, storage = api
    resp = client.post(
        "/ingestion/articles",
        headers=_auth("co-token"),
        data={"judul": "Analisis", "sumber": "Hukumonline", "tahun": "2021"},
        files={"file": ("a.html", b"<html></html>", "text/html")},
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["status"] == "stored"
    uuid.UUID(body["article_id"])
    assert len(session.records_of(LegalArticle)) == 1


def test_endpoint_requires_authentication(api):
    client, _, _ = api
    resp = client.post(
        "/ingestion/regulations",
        files={"file": ("x.pdf", b"data", "application/pdf")},
    )
    assert resp.status_code == 401
    assert resp.json()["detail"] == AUTH_REQUIRED_MESSAGE


def test_endpoint_rejects_unauthorized_role_403(api):
    client, session, _ = api
    resp = client.post(
        "/ingestion/regulations",
        headers=_auth("unauthorized-token"),
        files={"file": ("x.pdf", b"data", "application/pdf")},
    )
    assert resp.status_code == 403
    # No record created for an unauthorized caller.
    assert session.records_of(RegulationDocument) == []


# ===========================================================================
# Original-file download endpoints (Repository UI "File Ref")
# ===========================================================================


import datetime

from app.models.enums import JenisPeraturan, RegulationStatus


def _seed_regulation(session, *, file_ref: str, pasal: str | None = None):
    reg = RegulationDocument(
        jenis_peraturan=JenisPeraturan.UU.value,
        nomor="11",
        tahun=2008,
        judul="ITE",
        status=RegulationStatus.AKTIF.value,
        tanggal_berlaku=datetime.date(2008, 4, 21),
        pasal=pasal,
        source="manual",
        file_ref=file_ref,
        metadata_incomplete=False,
        missing_fields=[],
    )
    reg.id = uuid.uuid4()
    return session.seed(reg)


def _seed_article(session, *, file_ref: str, judul: str = "Analisis UU ITE"):
    art = LegalArticle(
        judul=judul,
        sumber="Hukumonline",
        tahun=2021,
        status=None,
        source="manual",
        file_ref=file_ref,
        metadata_incomplete=False,
        missing_fields=[],
    )
    art.id = uuid.uuid4()
    return session.seed(art)


def test_download_regulation_file_success(api):
    client, session, storage = api
    data = b"%PDF-1.7 regulation bytes"
    file_ref = storage.put(
        data=data, filename="UU-11-2008.pdf", category="regulations"
    )
    reg = _seed_regulation(session, file_ref=file_ref, pasal="18")

    resp = client.get(
        f"/ingestion/regulations/{reg.id}/file", headers=_auth("co-token")
    )
    assert resp.status_code == 200, resp.text
    assert resp.content == data
    assert resp.headers["content-type"].startswith("application/pdf")
    disposition = resp.headers["content-disposition"]
    assert "attachment" in disposition
    assert "filename*=UTF-8''" in disposition
    # Human-friendly name derived from metadata, incl. the Pasal + extension.
    assert "UU-11-2008-Pasal-18.pdf" in disposition


def test_download_regulation_file_url_ref_404(api):
    client, session, _ = api
    reg = _seed_regulation(
        session, file_ref="https://aturan.org/uu/11/2008/pasal-18"
    )
    resp = client.get(
        f"/ingestion/regulations/{reg.id}/file", headers=_auth("co-token")
    )
    assert resp.status_code == 404, resp.text


def test_download_regulation_file_empty_ref_404(api):
    client, session, _ = api
    reg = _seed_regulation(session, file_ref="")
    resp = client.get(
        f"/ingestion/regulations/{reg.id}/file", headers=_auth("co-token")
    )
    assert resp.status_code == 404, resp.text


def test_download_regulation_file_unknown_id_404(api):
    client, _, _ = api
    resp = client.get(
        f"/ingestion/regulations/{uuid.uuid4()}/file", headers=_auth("co-token")
    )
    assert resp.status_code == 404, resp.text


def test_download_regulation_file_missing_bytes_404(api):
    client, session, _ = api
    # Well-formed but never-stored ref → storage.get raises KeyError → 404.
    reg = _seed_regulation(
        session,
        file_ref="memory://regulations/00000000-0000-0000-0000-000000000000-x.pdf",
    )
    resp = client.get(
        f"/ingestion/regulations/{reg.id}/file", headers=_auth("co-token")
    )
    assert resp.status_code == 404, resp.text


def test_download_regulation_file_requires_auth(api):
    client, session, storage = api
    file_ref = storage.put(data=b"x", filename="a.pdf", category="regulations")
    reg = _seed_regulation(session, file_ref=file_ref)
    resp = client.get(f"/ingestion/regulations/{reg.id}/file")
    assert resp.status_code == 401
    assert resp.json()["detail"] == AUTH_REQUIRED_MESSAGE


def test_download_regulation_file_unauthorized_role_403(api):
    client, session, storage = api
    file_ref = storage.put(data=b"x", filename="a.pdf", category="regulations")
    reg = _seed_regulation(session, file_ref=file_ref)
    resp = client.get(
        f"/ingestion/regulations/{reg.id}/file",
        headers=_auth("unauthorized-token"),
    )
    assert resp.status_code == 403


def test_download_article_file_success(api):
    client, session, storage = api
    data = b"<html>legal analysis</html>"
    file_ref = storage.put(data=data, filename="a.html", category="articles")
    art = _seed_article(session, file_ref=file_ref)

    resp = client.get(
        f"/ingestion/articles/{art.id}/file", headers=_auth("co-token")
    )
    assert resp.status_code == 200, resp.text
    assert resp.content == data
    assert resp.headers["content-type"].startswith("text/html")
    disposition = resp.headers["content-disposition"]
    assert "attachment" in disposition
    assert "filename*=UTF-8''" in disposition
    assert ".html" in disposition


def test_download_article_file_unknown_id_404(api):
    client, _, _ = api
    resp = client.get(
        f"/ingestion/articles/{uuid.uuid4()}/file", headers=_auth("co-token")
    )
    assert resp.status_code == 404, resp.text
