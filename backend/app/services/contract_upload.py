"""Contract_Document upload & validation (Task 11.1).

Implements the *upload and validation* slice of the Contract_Parser component
(design.md §5). Layout-aware parsing + OCR are a separate concern (Task 11.2);
this module only accepts an uploaded Contract_Document, validates it, stores the
original bytes, creates a ``ContractDocument`` record with
``parse_status=pending``, records the upload to the Audit_Log, and returns a
confirmation ``{contract_id, parse_status}``.

Requirements covered (Task 11.1)
--------------------------------
- **Kebutuhan 8.5** — only ``.docx`` is accepted (PDF upload was removed so a
  revised document can always be produced by editing the original ``.docx`` in
  place, preserving its formatting). Any other format is rejected *without
  creating any record*, with a message listing the supported formats.
- **Kebutuhan 8.6** — a zero-byte, over-50 MB (``settings.max_upload_mb``),
  password-protected, or corrupted upload is rejected, each with a message that
  identifies the reason, and *without creating any record*.

Lightweight signature/header validation
----------------------------------------
Detecting "password-protected" / "corrupted" without a heavy parser is done by
:func:`inspect_contract_bytes`, a pure function over the raw bytes and the
resolved format:

- **PDF** — must begin with the ``%PDF`` header (else corrupted). An ``/Encrypt``
  entry in the trailer/body indicates an encrypted (password-protected) PDF.
- **DOCX** — must be a valid ZIP container (the OOXML package). The ZIP local
  file header signature is ``PK\\x03\\x04``. An *encrypted* OOXML document is
  wrapped in an OLE/CFB container (magic ``\\xd0\\xcf\\x11\\xe0``) rather than a
  ZIP, so that magic signals password protection; anything that is neither a
  valid ZIP nor an OLE container is treated as corrupted.

The function is deliberately free of any real parser / file dependency so it is
exercisable with small byte fixtures.

Transaction & audit contract
-----------------------------
A successful upload stores the bytes via the object-storage abstraction,
persists the ``ContractDocument`` as ``parse_status=pending``, appends one
Audit_Log entry, and commits atomically (mirroring the Ingestion_Engine Task 5.1
and Approved_Document Task 9.1 contracts). Every validation rejection raises
*before* any object-store write or DB mutation, so no record and no audit entry
are created (Kebutuhan 8.5, 8.6).
"""

from __future__ import annotations

import io
import uuid
from dataclasses import dataclass

from sqlalchemy.orm import Session

from app.auth.authorization import AuthenticatedUser
from app.config import get_settings
from app.models.contract_document import ContractDocument
from app.models.enums import ContractFormat, ParseStatus, UserRole
from app.services.audit_log import Actor, AuditLogEntry, append
from app.services.object_storage import ObjectStorage

#: Component recorded as the Audit_Log actor when no User is attributable.
_ACTOR_COMPONENT = "Contract_Parser"

#: Audit event type recorded when a Contract_Document is uploaded (Kebutuhan 13.1 later).
EVENT_CONTRACT_UPLOADED = "contract.uploaded"

#: Accepted Contract_Document upload formats. Only ``.docx`` is supported: a
#: revised document is produced by editing the original ``.docx`` in place to
#: preserve its formatting, which is not possible for ``.pdf`` (a PDF cannot be
#: reliably re-flowed/edited), so PDF uploads are no longer accepted. This set
#: is authoritative for the rejection message. The ``.pdf`` ``ContractFormat``
#: remains for already-stored documents, but no new upload produces it.
SUPPORTED_EXTENSIONS: tuple[str, ...] = (".docx",)

#: Map of accepted lowercase extension → the content types a client may send.
#: Used to accept an upload whose extension OR declared content type is
#: recognised; the extension is authoritative for the rejection message.
_CONTENT_TYPE_BY_EXT: dict[str, frozenset[str]] = {
    ".docx": frozenset(
        {
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "application/docx",
        }
    ),
}

#: Extension → canonical :class:`ContractFormat` value stored on the record.
_FORMAT_BY_EXT: dict[str, ContractFormat] = {
    ".docx": ContractFormat.DOCX,
}

# -- Signature / magic bytes -------------------------------------------------
_PDF_HEADER = b"%PDF"
_ZIP_LOCAL_FILE_HEADER = b"PK\x03\x04"
# Empty-archive / spanned-archive ZIP signatures: still a valid ZIP container.
_ZIP_EMPTY_HEADER = b"PK\x05\x06"
_ZIP_SPANNED_HEADER = b"PK\x07\x08"
# OLE/CFB (Compound File Binary) container magic — used to wrap an *encrypted*
# OOXML document, so its presence where a DOCX is expected means encrypted.
_OLE_CFB_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"


# ---------------------------------------------------------------------------
# Errors (Kebutuhan 8.5, 8.6)
# ---------------------------------------------------------------------------


class ContractUploadError(Exception):
    """Base class for Contract_Document upload validation failures."""


class UnsupportedFormatError(ContractUploadError):
    """Raised when an upload is not ``.docx`` / ``.pdf`` (Kebutuhan 8.5).

    Carries the offending ``format`` and the list of ``supported`` formats so
    the API layer can return a message identifying both; raised before any
    write so no record is created.
    """

    def __init__(self, fmt: str, supported: tuple[str, ...]) -> None:
        self.format = fmt
        self.supported = supported
        super().__init__(
            f"Format tidak didukung: {fmt!r}. "
            f"Format yang didukung: {', '.join(supported)}."
        )


class EmptyFileError(ContractUploadError):
    """Raised when an uploaded Contract_Document is zero bytes (Kebutuhan 8.6)."""

    def __init__(self) -> None:
        super().__init__("File kosong (0 byte) tidak dapat diunggah.")


class FileTooLargeError(ContractUploadError):
    """Raised when an upload exceeds the 50 MB limit (Kebutuhan 8.6)."""

    def __init__(self, size_bytes: int, max_bytes: int) -> None:
        self.size_bytes = size_bytes
        self.max_bytes = max_bytes
        super().__init__(
            f"Ukuran file {size_bytes} byte melebihi batas maksimum "
            f"{max_bytes} byte (50 MB)."
        )


class PasswordProtectedError(ContractUploadError):
    """Raised when an upload appears to be password-protected (Kebutuhan 8.6)."""

    def __init__(self, fmt: str) -> None:
        self.format = fmt
        super().__init__(
            f"File {fmt} terproteksi password dan tidak dapat diproses. "
            "Unggah file tanpa proteksi password."
        )


class CorruptedFileError(ContractUploadError):
    """Raised when an upload is not a valid file of its format (Kebutuhan 8.6)."""

    def __init__(self, fmt: str) -> None:
        self.format = fmt
        super().__init__(
            f"File {fmt} rusak (corrupted) atau bukan file {fmt} yang valid."
        )


# ---------------------------------------------------------------------------
# Results
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ContractUploadResult:
    """Confirmation returned by :func:`upload_contract` (Kebutuhan 8.5, 8.6)."""

    contract_id: uuid.UUID
    parse_status: str
    file_ref: str
    format: str


# ---------------------------------------------------------------------------
# Format resolution + lightweight content validation
# ---------------------------------------------------------------------------


def _extension_of(filename: str) -> str:
    """Return the lowercased extension (including the dot), or ``""`` when none."""
    name = filename.strip().lower()
    dot = name.rfind(".")
    if dot == -1 or dot == len(name) - 1:
        return ""
    return name[dot:]


def resolve_format(filename: str, content_type: str | None) -> ContractFormat:
    """Resolve the upload to a :class:`ContractFormat` or reject it (Kebutuhan 8.5).

    The extension is authoritative; when the name has no recognised extension
    the declared ``content_type`` is used as a fallback. Raises
    :class:`UnsupportedFormatError` — before any write — when neither indicates
    a supported ``.docx`` / ``.pdf`` format.
    """
    ext = _extension_of(filename)
    if ext in _FORMAT_BY_EXT:
        return _FORMAT_BY_EXT[ext]

    if content_type:
        normalized = content_type.split(";", 1)[0].strip().lower()
        for supported_ext, types in _CONTENT_TYPE_BY_EXT.items():
            if normalized in types:
                return _FORMAT_BY_EXT[supported_ext]

    offending = ext or (content_type or "unknown")
    raise UnsupportedFormatError(offending, SUPPORTED_EXTENSIONS)


def _pdf_is_encrypted(data: bytes) -> bool:
    """Return whether a PDF's bytes indicate encryption (``/Encrypt`` present).

    A password-protected PDF carries an ``/Encrypt`` reference in its trailer.
    A lightweight scan of the raw bytes for the ``/Encrypt`` token is sufficient
    to flag the common case without a full PDF parser.
    """
    return b"/Encrypt" in data


def inspect_contract_bytes(data: bytes, fmt: ContractFormat) -> None:
    """Validate upload bytes against size + signature rules (Kebutuhan 8.6).

    Pure, parser-free validation over the raw bytes and the resolved format so
    it is exercisable with small byte fixtures. Raises, in priority order:

    1. :class:`EmptyFileError` — zero bytes.
    2. :class:`FileTooLargeError` — larger than ``settings.max_upload_mb``.
    3. :class:`PasswordProtectedError` — an encrypted PDF (``/Encrypt``) or an
       OLE/CFB-wrapped (encrypted) OOXML document.
    4. :class:`CorruptedFileError` — bytes that are not a valid file of their
       format (missing ``%PDF`` header for PDF; for DOCX: not a ZIP container,
       or a ZIP that is not an OOXML Word package — i.e. it lacks
       ``word/document.xml``, as a renamed ``.doc`` / ``.zip`` or an ``.xlsx`` /
       ``.pptx`` would).

    Returns ``None`` when the bytes pass all checks.
    """
    size = len(data)
    if size == 0:
        raise EmptyFileError()

    max_bytes = get_settings().max_upload_mb * 1024 * 1024
    if size > max_bytes:
        raise FileTooLargeError(size, max_bytes)

    if fmt is ContractFormat.PDF:
        # A valid PDF must start with the %PDF header (it may be preceded by a
        # few stray bytes in the wild, so scan the first bytes rather than
        # requiring it at offset 0 strictly — but the header must be present).
        if not data.startswith(_PDF_HEADER) and _PDF_HEADER not in data[:1024]:
            raise CorruptedFileError("pdf")
        if _pdf_is_encrypted(data):
            raise PasswordProtectedError("pdf")
        return

    # DOCX — a valid OOXML Word package is a ZIP container that holds the Word
    # main document part. Checking the ZIP magic alone would let a plain .zip,
    # a renamed image, or any non-Word archive through, so we also open the
    # container and require ``word/document.xml`` to be present.
    if data.startswith(_OLE_CFB_MAGIC):
        # OLE/CFB where a ZIP was expected → encrypted OOXML or a legacy .doc
        # (binary Word) renamed to .docx. Either way it cannot be processed.
        raise PasswordProtectedError("docx")
    if not (
        data.startswith(_ZIP_LOCAL_FILE_HEADER)
        or data.startswith(_ZIP_EMPTY_HEADER)
        or data.startswith(_ZIP_SPANNED_HEADER)
    ):
        raise CorruptedFileError("docx")
    if not _is_ooxml_word_package(data):
        # A valid ZIP, but not a Word document (e.g. a renamed .zip/.doc or a
        # different OOXML type like .xlsx/.pptx).
        raise CorruptedFileError("docx")


def _is_ooxml_word_package(data: bytes) -> bool:
    """Return whether ``data`` is a ZIP that contains the Word main part.

    A ``.docx`` is an Open Packaging Convention ZIP whose main part is
    ``word/document.xml`` (declared via ``[Content_Types].xml``). Requiring both
    the ZIP to open cleanly and that part to exist rejects renamed ``.doc`` /
    ``.zip`` files and other OOXML types (``.xlsx`` / ``.pptx``) without a Word
    parser. Uses only the stdlib :mod:`zipfile`.
    """
    import zipfile

    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            names = set(zf.namelist())
    except (zipfile.BadZipFile, OSError):
        return False
    if "[Content_Types].xml" not in names:
        return False
    return any(
        name == "word/document.xml" or name.startswith("word/document")
        for name in names
    )


# ---------------------------------------------------------------------------
# Upload orchestration
# ---------------------------------------------------------------------------


def _actor_for(user: AuthenticatedUser | None) -> Actor:
    """Build an Audit_Log :class:`Actor` from the acting user.

    Uses the user's id (when parseable as a UUID) and first held role; falls
    back to a component actor so the upload event is always attributable.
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


def upload_contract(
    session: Session,
    *,
    data: bytes,
    filename: str,
    content_type: str | None,
    storage: ObjectStorage,
    user: AuthenticatedUser | None = None,
) -> ContractUploadResult:
    """Validate, store, and record a Contract_Document upload (Kebutuhan 8.5, 8.6).

    Steps, in order:

    1. Resolve the format; reject anything but ``.docx`` / ``.pdf`` with
       :class:`UnsupportedFormatError` *before* any write (Kebutuhan 8.5).
    2. Validate the bytes (empty / >50 MB / password-protected / corrupted) via
       :func:`inspect_contract_bytes`; each failure raises *before* any write so
       no record is created (Kebutuhan 8.6).
    3. Store the original bytes via ``storage`` and persist a
       :class:`ContractDocument` with ``parse_status=pending``.
    4. Append one Audit_Log entry recording the upload and commit atomically.

    Returns a :class:`ContractUploadResult` carrying the new ``contract_id`` and
    ``parse_status`` (``pending``). Raises a :class:`ContractUploadError`
    subclass on any validation failure, in which case nothing is persisted.
    """
    fmt = resolve_format(filename, content_type)
    inspect_contract_bytes(data, fmt)

    file_ref = storage.put(data=data, filename=filename, category="contracts")

    record = ContractDocument(
        nama_file=filename.strip() or "kontrak",
        format=fmt.value,
        file_ref=file_ref,
        parse_status=ParseStatus.PENDING.value,
    )
    session.add(record)
    session.flush()  # obtain record.id for the audit resource_ref

    append(
        session,
        AuditLogEntry(
            event_type=EVENT_CONTRACT_UPLOADED,
            actor=_actor_for(user),
            resource_ref=f"contract_document:{record.id}",
            new_value={
                "nama_file": record.nama_file,
                "format": record.format,
                "parse_status": record.parse_status,
                "file_ref": file_ref,
            },
        ),
    )
    session.commit()

    return ContractUploadResult(
        contract_id=record.id,
        parse_status=record.parse_status,
        file_ref=file_ref,
        format=record.format,
    )


__all__ = [
    "EVENT_CONTRACT_UPLOADED",
    "SUPPORTED_EXTENSIONS",
    "ContractUploadError",
    "ContractUploadResult",
    "CorruptedFileError",
    "EmptyFileError",
    "FileTooLargeError",
    "PasswordProtectedError",
    "UnsupportedFormatError",
    "inspect_contract_bytes",
    "resolve_format",
    "upload_contract",
]
