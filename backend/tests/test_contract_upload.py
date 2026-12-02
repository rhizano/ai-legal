"""Tests for Contract_Document upload & validation (Task 11.1).

Covers the service logic (``app.services.contract_upload``), the pure
signature/header validation (:func:`inspect_contract_bytes`), and the HTTP
endpoint (``app.api.contracts``) for uploading a Contract_Document.

Requirements under test (Task 11.1 → Kebutuhan 8.5, 8.6)
--------------------------------------------------------
- **8.5** — only ``.docx`` is accepted (PDF upload removed); any other format,
  including ``.pdf``, is rejected *without creating any record*, with a message
  listing the supported formats.
- **8.6** — a zero-byte, over-50 MB, password-protected, or corrupted upload is
  rejected, each with a message identifying the reason, *without creating any
  record*.
- A valid ``.docx`` upload is stored, returns a ``contract_id``, and the
  record's ``parse_status`` is ``pending``.
- Authorization: unauthenticated → 401; unauthorized role → 403.

Environment note
----------------
These tests do NOT require a live PostgreSQL or any network. ``ContractDocument``
uses PostgreSQL-specific column types (native ENUM, ``ARRAY``, ``UUID``,
``TIMESTAMP``), so the service is exercised with a lightweight fake ``Session``
that records add/flush/commit and simulates the server-generated UUID primary
key on flush (the same approach used by ``tests/test_ingestion.py`` and
``tests/test_approved_document.py``). The endpoint is driven with ``TestClient``
using FastAPI dependency overrides for the DB session, object storage, and auth
backend, so no database or S3 is contacted.
"""

from __future__ import annotations

import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.contracts import router as contracts_router
from app.auth import AUTH_REQUIRED_MESSAGE, get_auth_backend
from app.auth.dependencies import StaticTokenAuthBackend, build_authenticated_user
from app.db import get_db
from app.models.audit_log import AuditLog
from app.models.contract_document import ContractDocument
from app.models.enums import ContractFormat, ParseStatus, UserRole
from app.services.contract_upload import (
    EVENT_CONTRACT_UPLOADED,
    CorruptedFileError,
    EmptyFileError,
    FileTooLargeError,
    PasswordProtectedError,
    UnsupportedFormatError,
    inspect_contract_bytes,
    resolve_format,
    upload_contract,
)
from app.services.object_storage import InMemoryObjectStorage, get_object_storage

# ---------------------------------------------------------------------------
# Byte fixtures (small, parser-free)
# ---------------------------------------------------------------------------

# A minimal valid-looking PDF: starts with the %PDF header, no /Encrypt.
VALID_PDF = b"%PDF-1.7\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF"
# An encrypted PDF carries an /Encrypt entry in its trailer.
ENCRYPTED_PDF = b"%PDF-1.7\ntrailer<</Encrypt 5 0 R>>\n%%EOF"
# A corrupted "PDF": no %PDF header anywhere.
CORRUPT_PDF = b"not a pdf at all, just random text bytes"

def _make_docx_bytes(include_document: bool = True) -> bytes:
    """Build a minimal OOXML Word ZIP (optionally missing word/document.xml)."""
    import io
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.'
            'org/package/2006/content-types"></Types>',
        )
        if include_document:
            zf.writestr(
                "word/document.xml",
                '<?xml version="1.0"?><w:document xmlns:w="http://schemas.'
                'openxmlformats.org/wordprocessingml/2006/main"><w:body/>'
                "</w:document>",
            )
    return buf.getvalue()


# A real minimal OOXML Word package (valid ZIP containing word/document.xml).
VALID_DOCX = _make_docx_bytes(include_document=True)
# A valid ZIP that is NOT a Word document (e.g. a renamed .zip / .xlsx):
# passes the ZIP magic check but has no word/document.xml.
RENAMED_ZIP_DOCX = _make_docx_bytes(include_document=False)
# An encrypted OOXML document is wrapped in an OLE/CFB container.
ENCRYPTED_DOCX = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 32
# A corrupted "DOCX": neither a ZIP nor an OLE container.
CORRUPT_DOCX = b"this is definitely not a zip archive"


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

    def records_of(self, cls: type) -> list[object]:
        return [o for o in self.added if isinstance(o, cls)]

    @property
    def audit_entries(self) -> list[AuditLog]:
        return [o for o in self.added if isinstance(o, AuditLog)]


def _storage() -> InMemoryObjectStorage:
    return InMemoryObjectStorage()


# ===========================================================================
# Pure signature/header validation — inspect_contract_bytes + resolve_format
# ===========================================================================


def test_resolve_format_by_extension():
    assert resolve_format("kontrak.docx", None) is ContractFormat.DOCX


def test_resolve_format_pdf_now_rejected():
    # PDF upload is no longer accepted (a PDF cannot be edited in place to
    # produce a formatting-preserving revised document); only .docx is allowed.
    with pytest.raises(UnsupportedFormatError):
        resolve_format("kontrak.pdf", "application/pdf")


def test_resolve_format_by_content_type_when_no_extension():
    assert (
        resolve_format(
            "kontrak-no-ext",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        )
        is ContractFormat.DOCX
    )


def test_resolve_format_unsupported_lists_supported():
    with pytest.raises(UnsupportedFormatError) as excinfo:
        resolve_format("scan.png", "image/png")
    msg = str(excinfo.value)
    assert ".docx" in msg


def test_inspect_valid_pdf_passes():
    # No exception => valid.
    inspect_contract_bytes(VALID_PDF, ContractFormat.PDF)


def test_inspect_valid_docx_passes():
    inspect_contract_bytes(VALID_DOCX, ContractFormat.DOCX)


def test_inspect_empty_file_rejected():
    with pytest.raises(EmptyFileError):
        inspect_contract_bytes(b"", ContractFormat.PDF)
    with pytest.raises(EmptyFileError):
        inspect_contract_bytes(b"", ContractFormat.DOCX)


def test_inspect_oversize_rejected(monkeypatch):
    from app import config
    from app.services import contract_upload as mod

    monkeypatch.setattr(mod, "get_settings", lambda: config.Settings(max_upload_mb=1))
    too_big = b"%PDF-1.7" + b"x" * (1 * 1024 * 1024 + 1)
    with pytest.raises(FileTooLargeError):
        inspect_contract_bytes(too_big, ContractFormat.PDF)


def test_inspect_encrypted_pdf_rejected():
    with pytest.raises(PasswordProtectedError) as excinfo:
        inspect_contract_bytes(ENCRYPTED_PDF, ContractFormat.PDF)
    assert "password" in str(excinfo.value).lower()


def test_inspect_corrupt_pdf_rejected():
    with pytest.raises(CorruptedFileError) as excinfo:
        inspect_contract_bytes(CORRUPT_PDF, ContractFormat.PDF)
    assert "rusak" in str(excinfo.value).lower() or "corrupt" in str(excinfo.value).lower()


def test_inspect_encrypted_docx_rejected():
    with pytest.raises(PasswordProtectedError):
        inspect_contract_bytes(ENCRYPTED_DOCX, ContractFormat.DOCX)


def test_inspect_corrupt_docx_rejected():
    with pytest.raises(CorruptedFileError):
        inspect_contract_bytes(CORRUPT_DOCX, ContractFormat.DOCX)


def test_inspect_valid_zip_without_word_document_rejected():
    # A real ZIP (e.g. a renamed .zip / .xlsx / .doc) that is not a Word
    # package must be rejected as corrupted — it has no word/document.xml.
    with pytest.raises(CorruptedFileError):
        inspect_contract_bytes(RENAMED_ZIP_DOCX, ContractFormat.DOCX)


# ===========================================================================
# Service-level tests — upload_contract
# ===========================================================================


def test_upload_pdf_rejected_creates_no_record():
    # PDF is no longer an accepted upload format: it is rejected before any
    # write, so no record / audit / stored bytes are produced.
    session = _FakeSession()
    storage = _storage()

    with pytest.raises(UnsupportedFormatError):
        upload_contract(
            session,
            data=VALID_PDF,
            filename="kontrak.pdf",
            content_type="application/pdf",
            storage=storage,
        )

    assert session.records_of(ContractDocument) == []
    assert session.added == []
    assert session.audit_entries == []
    assert session.committed == 0


def test_upload_docx_success_stores_and_returns_pending():
    session = _FakeSession()
    storage = _storage()

    result = upload_contract(
        session,
        data=VALID_DOCX,
        filename="kontrak.docx",
        content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        storage=storage,
    )
    assert result.format == ContractFormat.DOCX.value
    assert result.parse_status == ParseStatus.PENDING.value
    assert len(session.records_of(ContractDocument)) == 1
    assert storage.get(result.file_ref) == VALID_DOCX


def test_upload_unsupported_format_creates_no_record():
    session = _FakeSession()
    storage = _storage()
    with pytest.raises(UnsupportedFormatError) as excinfo:
        upload_contract(
            session,
            data=b"\x89PNG\r\n",
            filename="scan.png",
            content_type="image/png",
            storage=storage,
        )
    msg = str(excinfo.value)
    assert ".docx" in msg
    # No record, no audit entry, nothing stored, no commit (Kebutuhan 8.5).
    assert session.added == []
    assert session.committed == 0
    assert len(storage._objects) == 0


def test_upload_empty_file_creates_no_record():
    session = _FakeSession()
    storage = _storage()
    with pytest.raises(EmptyFileError):
        upload_contract(
            session,
            data=b"",
            filename="empty.docx",
            content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            storage=storage,
        )
    assert session.added == []
    assert len(storage._objects) == 0


def test_upload_oversize_creates_no_record(monkeypatch):
    from app import config
    from app.services import contract_upload as mod

    monkeypatch.setattr(mod, "get_settings", lambda: config.Settings(max_upload_mb=1))
    session = _FakeSession()
    storage = _storage()
    too_big = b"PK\x03\x04" + b"x" * (1 * 1024 * 1024 + 1)
    with pytest.raises(FileTooLargeError):
        upload_contract(
            session,
            data=too_big,
            filename="big.docx",
            content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            storage=storage,
        )
    assert session.added == []
    assert len(storage._objects) == 0


def test_upload_encrypted_docx_creates_no_record():
    session = _FakeSession()
    storage = _storage()
    with pytest.raises(PasswordProtectedError):
        upload_contract(
            session,
            data=ENCRYPTED_DOCX,
            filename="locked.docx",
            content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            storage=storage,
        )
    assert session.added == []
    assert len(storage._objects) == 0


def test_upload_corrupt_docx_creates_no_record():
    session = _FakeSession()
    storage = _storage()
    with pytest.raises(CorruptedFileError):
        upload_contract(
            session,
            data=CORRUPT_DOCX,
            filename="broken.docx",
            content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            storage=storage,
        )
    assert session.added == []
    assert len(storage._objects) == 0


# ===========================================================================
# Endpoint tests (TestClient + dependency overrides)
# ===========================================================================


@pytest.fixture
def api():
    """A minimal app mounting only the contracts router with overridden deps."""
    session = _FakeSession()
    storage = InMemoryObjectStorage()

    backend = StaticTokenAuthBackend()
    backend.register(
        "legal-token",
        build_authenticated_user(
            auth_identity="legal@corp",
            roles=[UserRole.LEGAL_REVIEWER],
            user_id=str(uuid.uuid4()),
        ),
    )
    backend.register(
        "unauthorized-token",
        build_authenticated_user(
            auth_identity="finance@corp",
            roles=[UserRole.FINANCE_REVIEWER],  # Finance cannot UPLOAD_CONTRACT.
        ),
    )

    app = FastAPI()
    app.include_router(contracts_router)
    app.dependency_overrides[get_db] = lambda: session
    app.dependency_overrides[get_object_storage] = lambda: storage
    app.dependency_overrides[get_auth_backend] = lambda: backend

    client = TestClient(app)
    return client, session, storage


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_endpoint_pdf_upload_rejected_415_no_record(api):
    # PDF upload is no longer accepted; the endpoint rejects it with 415 and
    # creates no record / stores nothing.
    client, session, storage = api
    resp = client.post(
        "/contracts",
        headers=_auth("legal-token"),
        files={"file": ("kontrak.pdf", VALID_PDF, "application/pdf")},
    )
    assert resp.status_code == 415, resp.text
    assert session.records_of(ContractDocument) == []
    assert len(storage._objects) == 0


def test_endpoint_docx_upload_success(api):
    client, session, _ = api
    resp = client.post(
        "/contracts",
        headers=_auth("legal-token"),
        files={
            "file": (
                "kontrak.docx",
                VALID_DOCX,
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        },
    )
    assert resp.status_code == 201, resp.text
    assert resp.json()["format"] == ContractFormat.DOCX.value
    assert len(session.records_of(ContractDocument)) == 1


def test_endpoint_unsupported_format_415_no_record(api):
    client, session, storage = api
    resp = client.post(
        "/contracts",
        headers=_auth("legal-token"),
        files={"file": ("scan.png", b"\x89PNG", "image/png")},
    )
    assert resp.status_code == 415, resp.text
    detail = resp.json()["detail"]
    assert ".docx" in detail
    assert session.records_of(ContractDocument) == []
    assert len(storage._objects) == 0


def test_endpoint_empty_file_400(api):
    client, session, storage = api
    resp = client.post(
        "/contracts",
        headers=_auth("legal-token"),
        files={
            "file": (
                "empty.docx",
                b"",
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        },
    )
    assert resp.status_code == 400, resp.text
    assert session.records_of(ContractDocument) == []
    assert len(storage._objects) == 0


def test_endpoint_oversize_413(api, monkeypatch):
    from app import config
    from app.services import contract_upload as mod

    monkeypatch.setattr(mod, "get_settings", lambda: config.Settings(max_upload_mb=1))
    client, session, storage = api
    too_big = b"PK\x03\x04" + b"x" * (1 * 1024 * 1024 + 1)
    resp = client.post(
        "/contracts",
        headers=_auth("legal-token"),
        files={
            "file": (
                "big.docx",
                too_big,
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        },
    )
    assert resp.status_code == 413, resp.text
    assert session.records_of(ContractDocument) == []
    assert len(storage._objects) == 0


def test_endpoint_encrypted_docx_400_with_reason(api):
    client, session, storage = api
    resp = client.post(
        "/contracts",
        headers=_auth("legal-token"),
        files={
            "file": (
                "locked.docx",
                ENCRYPTED_DOCX,
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        },
    )
    assert resp.status_code == 400, resp.text
    assert "password" in resp.json()["detail"].lower()
    assert session.records_of(ContractDocument) == []
    assert len(storage._objects) == 0


def test_endpoint_corrupt_docx_400_with_reason(api):
    client, session, storage = api
    resp = client.post(
        "/contracts",
        headers=_auth("legal-token"),
        files={
            "file": (
                "broken.docx",
                CORRUPT_DOCX,
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        },
    )
    assert resp.status_code == 400, resp.text
    detail = resp.json()["detail"].lower()
    assert "rusak" in detail or "corrupt" in detail
    assert session.records_of(ContractDocument) == []
    assert len(storage._objects) == 0


def test_endpoint_requires_authentication(api):
    client, session, _ = api
    resp = client.post(
        "/contracts",
        files={
            "file": (
                "kontrak.docx",
                VALID_DOCX,
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        },
    )
    assert resp.status_code == 401
    assert resp.json()["detail"] == AUTH_REQUIRED_MESSAGE
    assert session.records_of(ContractDocument) == []


def test_endpoint_rejects_unauthorized_role_403(api):
    client, session, _ = api
    resp = client.post(
        "/contracts",
        headers=_auth("unauthorized-token"),
        files={
            "file": (
                "kontrak.docx",
                VALID_DOCX,
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        },
    )
    assert resp.status_code == 403
    assert session.records_of(ContractDocument) == []
