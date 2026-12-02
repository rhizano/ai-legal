"""Ingestion_Engine — manual ingestion of regulations and legal articles.

Implements the Task 5.1 slice of the Ingestion_Engine component (design.md §2):
validate an uploaded file's format and size, extract the basic legal metadata
(Jenis / Nomor / Tahun), flag a record as needing completion when that metadata
cannot be determined, store the original bytes via the object storage
abstraction, persist the record to the Knowledge_Base as a ``manual`` upload,
and record the ingestion event to the append-only Audit_Log in the same
transaction.

Requirements covered (Task 5.1)
-------------------------------
- **Kebutuhan 1.1 / 1.2** — a supported regulation / legal-article file up to
  50 MB is stored in the Knowledge_Base and a confirmation identifying the
  stored record is returned (``id``, ``status``, ``missing_fields``).
- **Kebutuhan 1.3** — Jenis, Nomor, and Tahun are captured from the provided
  metadata; if any cannot be determined the record is flagged
  ``metadata_incomplete=True`` with the missing field names.
- **Kebutuhan 1.4** — an unsupported format is rejected *without creating any
  record* (and without writing an audit entry); the error identifies the
  unsupported format and lists the supported formats.

Task 5.2 additions (built on top of Task 5.1)
---------------------------------------------
- **Kebutuhan 1.5** — duplicate detection via Jenis+Nomor+Tahun. Before
  persisting a new Regulation_Document the service looks up an existing record
  with the same (jenis, nomor, tahun) through a small, fakeable
  :class:`RegulationLookup` abstraction. On a match it returns a *duplicate*
  result identifying the existing record, keeps the old record unchanged, and
  does **not** create a second record (and writes no audit entry / stores no
  file).
- **Kebutuhan 2.1 / 2.3** — the full required metadata set (Jenis Peraturan,
  Nomor, Tahun, Judul, Status, Tanggal Berlaku) plus the hierarchical locators
  (Bab, Pasal, Ayat when present) are captured; any missing *required* field is
  reported in ``missing_fields`` and flags the record incomplete.
- **Kebutuhan 2.2** — a supplied Status is validated against
  {Aktif, Diubah, Dicabut}; any other value is rejected with an indicative
  error (:class:`InvalidStatusError`).
- **Kebutuhan 2.4** — :func:`update_regulation_status` changes a record's Status
  and records the acting User, previous Status, new Status, and timestamp to the
  Audit_Log.
- **Kebutuhan 2.5 / 2.6** — :func:`eligible_for_grounding` is a small helper the
  Analysis_Engine (Task 15/16) can use to exclude ``Dicabut`` records from
  grounding for new analyses while treating ``Aktif`` records as eligible. The
  Status field itself is kept accurate here.

Transaction & audit contract
-----------------------------
A successful ingestion persists the record and appends one Audit_Log entry in
the caller's session and commits both atomically (per the ``append`` contract in
``app.services.audit_log``). If the audit write fails, the transaction is rolled
back and no record is persisted. An unsupported-format rejection raises
:class:`UnsupportedFormatError` *before* any object-store write or DB mutation,
so no record and no audit entry are created (Kebutuhan 1.4).
"""

from __future__ import annotations

import datetime
import re
import uuid
from dataclasses import dataclass, field
from typing import Protocol

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth.authorization import AuthenticatedUser
from app.config import get_settings
from app.models.enums import (
    JenisPeraturan,
    RecordSource,
    RegulationStatus,
    UserRole,
)
from app.models.legal_article import LegalArticle
from app.models.regulation_document import RegulationDocument
from app.services.audit_log import Actor, AuditLogEntry, append
from app.services.object_storage import ObjectStorage

# ---------------------------------------------------------------------------
# Supported upload formats (Kebutuhan 1.4)
# ---------------------------------------------------------------------------
#
# Manual ingestion accepts the common machine-readable legal/text document
# formats. PDF and DOCX are the primary regulation/article carriers; plain text
# and HTML are accepted for already-extracted / web-sourced legal text. This set
# is deliberately explicit and documented so Kebutuhan 1.4's "supported formats"
# message is authoritative. (Automatic ingestion via Legal_Knowledge_API —
# design §3 — is a separate path handled in Task 7.)
SUPPORTED_EXTENSIONS: tuple[str, ...] = (".pdf", ".docx", ".txt", ".html")

#: Map of accepted lowercase extension → the canonical content types a client
#: may send for it. Used to accept an upload whose extension OR declared content
#: type is recognised; the extension is authoritative for the rejection message.
_CONTENT_TYPE_BY_EXT: dict[str, frozenset[str]] = {
    ".pdf": frozenset({"application/pdf"}),
    ".docx": frozenset(
        {
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "application/docx",
        }
    ),
    ".txt": frozenset({"text/plain"}),
    ".html": frozenset({"text/html"}),
}

# Basic Jenis label → enum resolution for metadata extraction (Kebutuhan 1.3).
# Keys are compared case-insensitively against the provided ``jenis`` string.
_JENIS_ALIASES: dict[str, JenisPeraturan] = {
    "uu": JenisPeraturan.UU,
    "undang-undang": JenisPeraturan.UU,
    "pp": JenisPeraturan.PP,
    "peraturan pemerintah": JenisPeraturan.PP,
    "permen": JenisPeraturan.PERMEN,
    "peraturan menteri": JenisPeraturan.PERMEN,
    "perda": JenisPeraturan.PERDA,
    "peraturan daerah": JenisPeraturan.PERDA,
    "perppu": JenisPeraturan.PERPPU,
    "perpu": JenisPeraturan.PERPPU,
    "peraturan pemerintah pengganti undang-undang": JenisPeraturan.PERPPU,
    "perpres": JenisPeraturan.PERPRES,
    "peraturan presiden": JenisPeraturan.PERPRES,
    "keppres": JenisPeraturan.KEPPRES,
    "keputusan presiden": JenisPeraturan.KEPPRES,
    "pojk": JenisPeraturan.POJK,
    "peraturan otoritas jasa keuangan": JenisPeraturan.POJK,
    "pbi": JenisPeraturan.PBI,
    "peraturan bank indonesia": JenisPeraturan.PBI,
    "kuhperdata": JenisPeraturan.KUHPERDATA,
    "kuh perdata": JenisPeraturan.KUHPERDATA,
    "kuhper": JenisPeraturan.KUHPERDATA,
    "kitab undang-undang hukum perdata": JenisPeraturan.KUHPERDATA,
    "burgerlijk wetboek": JenisPeraturan.KUHPERDATA,
}

# A plausible range for a regulation/article year, used to reject obviously
# non-year integers when extracting Tahun from free-form metadata.
_MIN_YEAR = 1900
_MAX_YEAR = 2200

# The full set of required Regulation_Document metadata fields (Kebutuhan 2.1).
# Absence of any of these marks the record incomplete and lists the field by
# name in ``missing_fields`` (Kebutuhan 2.3). Hierarchical locators (Bab, Pasal,
# Ayat) are optional and therefore never appear in ``missing_fields``.
REQUIRED_REGULATION_FIELDS: tuple[str, ...] = (
    "jenis_peraturan",
    "nomor",
    "tahun",
    "judul",
    "status",
    "tanggal_berlaku",
)

# Default Status applied when none is supplied. A newly ingested regulation is
# assumed Aktif unless stated otherwise; the record is still flagged incomplete
# (via missing "status") only when the caller supplied no value AND we record
# the default — see ``_resolve_status`` which distinguishes "absent" from
# "invalid". A supplied-but-invalid value is a hard error (Kebutuhan 2.2).
_DEFAULT_STATUS = RegulationStatus.AKTIF


class IngestionError(Exception):
    """Base class for ingestion failures."""


class UnsupportedFormatError(IngestionError):
    """Raised when an uploaded file's format is not supported (Kebutuhan 1.4).

    Carries the offending ``format`` and the list of ``supported`` formats so
    the API layer can return a message that identifies both, and so that *no*
    record or audit entry is created (the error is raised before any write).
    """

    def __init__(self, fmt: str, supported: tuple[str, ...]) -> None:
        self.format = fmt
        self.supported = supported
        super().__init__(
            f"Format tidak didukung: {fmt!r}. "
            f"Format yang didukung: {', '.join(supported)}."
        )


class FileTooLargeError(IngestionError):
    """Raised when an uploaded file exceeds the configured maximum size.

    Although the strict 50 MB rejection is primarily the Contract_Parser's
    concern (Kebutuhan 8.6), regulation/article ingestion also validates the
    ≤50 MB bound (Kebutuhan 1.1/1.2 upload up to 50 MB). Carries the actual and
    maximum sizes in bytes for a precise message.
    """

    def __init__(self, size_bytes: int, max_bytes: int) -> None:
        self.size_bytes = size_bytes
        self.max_bytes = max_bytes
        super().__init__(
            f"Ukuran file {size_bytes} byte melebihi batas maksimum "
            f"{max_bytes} byte (50 MB)."
        )


class EmptyFileError(IngestionError):
    """Raised when an uploaded file is zero bytes."""

    def __init__(self) -> None:
        super().__init__("File kosong (0 byte) tidak dapat di-ingest.")


class InvalidStatusError(IngestionError):
    """Raised when a supplied Status is outside {Aktif, Diubah, Dicabut}.

    The System constrains a Regulation_Document's Status to exactly one of the
    recognised values and rejects any other value with an indicative error
    (Kebutuhan 2.2). Carries the offending value and the allowed set so the API
    layer can return a precise message.
    """

    def __init__(self, value: str) -> None:
        self.value = value
        self.allowed = tuple(s.value for s in RegulationStatus)
        super().__init__(
            f"Status tidak valid: {value!r}. "
            f"Nilai Status yang diizinkan: {', '.join(self.allowed)}."
        )


class RegulationNotFoundError(IngestionError):
    """Raised when a status update targets a non-existent Regulation_Document."""

    def __init__(self, regulation_id: uuid.UUID) -> None:
        self.regulation_id = regulation_id
        super().__init__(f"Regulation_Document tidak ditemukan: {regulation_id}.")


@dataclass(frozen=True, slots=True)
class RegulationMetadataInput:
    """Form-supplied metadata for a regulation ingestion.

    All fields are optional strings as received from a multipart form; the
    service resolves and validates them. The required legal metadata is
    Jenis/Nomor/Tahun/Judul/Status/Tanggal Berlaku (Kebutuhan 2.1); the
    hierarchical locators Bab/Pasal/Ayat are optional (Kebutuhan 2.1 "jika
    ada"). A supplied Status is validated against {Aktif, Diubah, Dicabut}
    (Kebutuhan 2.2).
    """

    jenis: str | None = None
    nomor: str | None = None
    tahun: str | None = None
    judul: str | None = None
    status: str | None = None
    tanggal_berlaku: str | None = None
    # Optional hierarchical locators (Kebutuhan 2.1 — recorded when present).
    bab: str | None = None
    pasal: str | None = None
    ayat: str | None = None


@dataclass(frozen=True, slots=True)
class ArticleMetadataInput:
    """Form-supplied metadata for a legal-article ingestion (Task 5.1 basics).

    An article's own data model is lighter (``judul``, ``sumber``, optional
    ``tahun``). For the Kebutuhan 1.3 basic-metadata flag we treat Judul, Sumber,
    and Tahun as the fields whose absence marks the record incomplete.
    """

    judul: str | None = None
    sumber: str | None = None
    tahun: str | None = None


@dataclass(frozen=True, slots=True)
class IngestionResult:
    """Confirmation returned by an ingestion attempt (Kebutuhan 1.1–1.3, 1.5).

    - ``record_id`` — the stored record's id (Regulation_Document or
      Legal_Article). For a *duplicate* this is the id of the **existing**
      record that was kept unchanged (Kebutuhan 1.5).
    - ``metadata_incomplete`` / ``missing_fields`` — the completeness flag and
      the names of required fields that could not be determined (Kebutuhan 1.3,
      2.3).
    - ``file_ref`` — the object-storage reference of the stored original. Empty
      for a duplicate (no file is stored for a rejected duplicate).
    - ``duplicate`` — True when the upload duplicated an existing
      Regulation_Document identified by Jenis+Nomor+Tahun; no second record was
      created (Kebutuhan 1.5).
    """

    record_id: uuid.UUID
    metadata_incomplete: bool
    missing_fields: list[str] = field(default_factory=list)
    file_ref: str = ""
    duplicate: bool = False


@dataclass(frozen=True, slots=True)
class StatusUpdateResult:
    """Confirmation returned by :func:`update_regulation_status` (Kebutuhan 2.4)."""

    regulation_id: uuid.UUID
    previous_status: str
    new_status: str


# ---------------------------------------------------------------------------
# Duplicate-detection abstraction (Kebutuhan 1.5)
# ---------------------------------------------------------------------------
#
# Duplicate detection needs to query the Knowledge_Base for an existing
# Regulation_Document with the same Jenis+Nomor+Tahun. The production path
# issues a SQLAlchemy ``SELECT`` against the caller's session, but the test
# suite runs without a live PostgreSQL (the models use PG-only column types), so
# the lookup is expressed as a small, injectable abstraction. Tests pass a fake
# lookup; production uses :class:`SessionRegulationLookup` by default.


class RegulationLookup(Protocol):
    """Finds an existing Regulation_Document by its identity triple.

    ``find_by_identity`` returns the existing record (or its id) when a
    Regulation_Document with the given canonical Jenis value, Nomor, and Tahun
    already exists, else ``None``. Returning either the ORM object or just its
    ``id`` is supported; the service only needs the id.
    """

    def find_by_identity(
        self, *, jenis: str, nomor: str, tahun: int
    ) -> RegulationDocument | uuid.UUID | None:
        """Return the existing record (or its id) for this identity, else None."""
        ...


class SessionRegulationLookup:
    """Default :class:`RegulationLookup` backed by the caller's DB session.

    Issues a single ``SELECT`` constrained by (jenis_peraturan, nomor, tahun)
    and returns the first match. Used in production; tests inject a fake lookup
    to avoid requiring a live PostgreSQL.
    """

    def __init__(self, session: Session) -> None:
        self._session = session

    def find_by_identity(
        self, *, jenis: str, nomor: str, tahun: int
    ) -> RegulationDocument | uuid.UUID | None:
        stmt = (
            select(RegulationDocument)
            .where(
                RegulationDocument.jenis_peraturan == jenis,
                RegulationDocument.nomor == nomor,
                RegulationDocument.tahun == tahun,
            )
            .limit(1)
        )
        return self._session.execute(stmt).scalars().first()


def _existing_id(match: RegulationDocument | uuid.UUID | None) -> uuid.UUID | None:
    """Normalise a lookup result to an id (or ``None`` when no match)."""
    if match is None:
        return None
    if isinstance(match, uuid.UUID):
        return match
    return match.id


def _max_upload_bytes() -> int:
    """Maximum accepted upload size in bytes (``settings.max_upload_mb``)."""
    return get_settings().max_upload_mb * 1024 * 1024


def _extension_of(filename: str) -> str:
    """Return the lowercased extension (including the dot) of ``filename``.

    Returns an empty string when the name has no extension.
    """
    name = filename.strip().lower()
    dot = name.rfind(".")
    if dot == -1 or dot == len(name) - 1:
        return ""
    return name[dot:]


def _validate_format(filename: str, content_type: str | None) -> str:
    """Validate the upload format and return the resolved extension.

    Accepts the file when its extension is in :data:`SUPPORTED_EXTENSIONS`.
    (The declared ``content_type`` is additionally accepted as corroboration
    but the extension is authoritative.) Raises :class:`UnsupportedFormatError`
    — before any storage/DB write — when neither indicates a supported format
    (Kebutuhan 1.4).
    """
    ext = _extension_of(filename)
    if ext in SUPPORTED_EXTENSIONS:
        return ext

    # Fall back to the declared content type: if it maps to a supported
    # extension, accept and use that extension.
    if content_type:
        normalized = content_type.split(";", 1)[0].strip().lower()
        for supported_ext, types in _CONTENT_TYPE_BY_EXT.items():
            if normalized in types:
                return supported_ext

    # Nothing recognised — reject without creating any record (Kebutuhan 1.4).
    offending = ext or (content_type or "unknown")
    raise UnsupportedFormatError(offending, SUPPORTED_EXTENSIONS)


def _validate_size(data: bytes) -> None:
    """Reject empty or over-limit uploads (Kebutuhan 1.1/1.2 ≤50 MB)."""
    size = len(data)
    if size == 0:
        raise EmptyFileError()
    max_bytes = _max_upload_bytes()
    if size > max_bytes:
        raise FileTooLargeError(size, max_bytes)


def _resolve_jenis(raw: str | None) -> str | None:
    """Resolve a free-form ``jenis`` string to a canonical enum value.

    Returns the canonical :class:`JenisPeraturan` value when the input matches a
    known alias (case-insensitively), else ``None`` so the field is flagged as
    undetermined (Kebutuhan 1.3).
    """
    if not raw:
        return None
    key = raw.strip().lower()
    member = _JENIS_ALIASES.get(key)
    return member.value if member is not None else None


def resolve_jenis_label(raw: str | None) -> str | None:
    """Public alias resolver: free-form Jenis label → canonical value, else ``None``.

    Also accepts labels with a trailing abbreviation, e.g.
    ``"Peraturan Presiden (Perpres)"``.
    """
    resolved = _resolve_jenis(raw)
    if resolved is not None or not raw:
        return resolved
    base = raw.split("(", 1)[0].strip()
    return _resolve_jenis(base) if base and base != raw.strip() else None


def _resolve_nomor(raw: str | None) -> str | None:
    """Return a non-empty, trimmed Nomor or ``None`` when undeterminable."""
    if raw is None:
        return None
    value = raw.strip()
    return value or None


def _resolve_tahun(raw: str | None) -> int | None:
    """Parse a plausible four-digit year or ``None`` when undeterminable.

    Accepts an integer within [:data:`_MIN_YEAR`, :data:`_MAX_YEAR`]; anything
    non-numeric or out of range is treated as undetermined (Kebutuhan 1.3).
    """
    if raw is None:
        return None
    match = re.search(r"\d{4}", raw)
    if not match:
        return None
    year = int(match.group())
    if _MIN_YEAR <= year <= _MAX_YEAR:
        return year
    return None


def resolve_status(raw: str | None) -> RegulationStatus | None:
    """Resolve a supplied Status string to a :class:`RegulationStatus`.

    - ``None`` / empty → ``None`` (the caller treats absence as "not supplied"
      and may apply a default while flagging the record incomplete).
    - a value matching one of {Aktif, Diubah, Dicabut} (case-insensitively) →
      the canonical enum member.
    - any other non-empty value → :class:`InvalidStatusError` (Kebutuhan 2.2).
    """
    if raw is None:
        return None
    value = raw.strip()
    if not value:
        return None
    for member in RegulationStatus:
        if member.value.lower() == value.lower():
            return member
    raise InvalidStatusError(value)


def _resolve_tanggal_berlaku(raw: str | None) -> datetime.date | None:
    """Parse an ISO-8601 (YYYY-MM-DD) Tanggal Berlaku, or ``None``.

    An absent / unparseable value yields ``None`` so the field is flagged as a
    missing required field (Kebutuhan 2.3) rather than raising — the record is
    still stored for later completion.
    """
    if raw is None:
        return None
    value = raw.strip()
    if not value:
        return None
    try:
        return datetime.date.fromisoformat(value)
    except ValueError:
        return None


def _clean_optional(raw: str | None) -> str | None:
    """Return a trimmed non-empty string or ``None`` (for optional locators)."""
    if raw is None:
        return None
    value = raw.strip()
    return value or None


def _actor_for(user: AuthenticatedUser | None) -> Actor:
    """Build an Audit_Log :class:`Actor` from the acting user.

    Uses the user's id (when parseable as a UUID) and first held role. Falls
    back to a component actor so the ingestion event is always attributable.
    """
    if user is None:
        return Actor(component="Ingestion_Engine")

    user_uuid: uuid.UUID | None = None
    if user.user_id is not None:
        try:
            user_uuid = uuid.UUID(str(user.user_id))
        except (ValueError, TypeError):
            user_uuid = None

    role: UserRole | None = next(iter(user.roles), None)
    if user_uuid is None and role is None:
        return Actor(component="Ingestion_Engine")
    return Actor(user_id=user_uuid, role=role)


def ingest_regulation(
    session: Session,
    *,
    data: bytes,
    filename: str,
    content_type: str | None,
    metadata: RegulationMetadataInput,
    storage: ObjectStorage,
    user: AuthenticatedUser | None = None,
    lookup: RegulationLookup | None = None,
) -> IngestionResult:
    """Ingest a manual Regulation_Document upload (Kebutuhan 1.1, 1.3–1.5, 2.1–2.3).

    Steps, in order:

    1. Validate format (reject unsupported *before* any write — Kebutuhan 1.4).
    2. Validate size (reject empty / >50 MB — Kebutuhan 1.1).
    3. Resolve metadata and validate a supplied Status against the enum
       (reject an invalid value *before* any write — Kebutuhan 2.2).
    4. Duplicate check: when Jenis+Nomor+Tahun are all determinable and an
       existing record shares that identity, return a *duplicate* result
       identifying the existing record, keep it unchanged, and create no second
       record, store no file, and write no audit entry (Kebutuhan 1.5).
    5. Compute the required-metadata completeness flag and missing-field names
       over the full required set (Kebutuhan 2.1, 2.3).
    6. Store the original bytes via ``storage`` and persist the record as a
       ``manual`` upload in the Knowledge_Base.
    7. Append one Audit_Log entry and commit atomically.

    ``lookup`` injects the duplicate-detection query; when omitted a
    :class:`SessionRegulationLookup` over ``session`` is used. Tests pass a fake
    lookup so no live database is required.

    Returns an :class:`IngestionResult`. Raises :class:`UnsupportedFormatError`
    / :class:`FileTooLargeError` / :class:`EmptyFileError` / :class:`InvalidStatusError`
    on validation failure (no record created).
    """
    _validate_format(filename, content_type)
    _validate_size(data)

    jenis = _resolve_jenis(metadata.jenis)
    nomor = _resolve_nomor(metadata.nomor)
    tahun = _resolve_tahun(metadata.tahun)
    # Validate Status before any write so an invalid value creates no record
    # (Kebutuhan 2.2). ``None`` means "not supplied" → default + flag missing.
    status_member = resolve_status(metadata.status)
    tanggal_berlaku = _resolve_tanggal_berlaku(metadata.tanggal_berlaku)

    # Duplicate detection (Kebutuhan 1.5). Only meaningful when the full
    # identity triple is determinable; an incomplete identity cannot match an
    # existing record deterministically, so it falls through to normal storage.
    if jenis is not None and nomor is not None and tahun is not None:
        active_lookup = lookup or SessionRegulationLookup(session)
        existing = _existing_id(
            active_lookup.find_by_identity(jenis=jenis, nomor=nomor, tahun=tahun)
        )
        if existing is not None:
            # Keep the existing record unchanged; do not store the file, do not
            # create a second record, do not write an audit entry.
            return IngestionResult(
                record_id=existing,
                metadata_incomplete=False,
                missing_fields=[],
                file_ref="",
                duplicate=True,
            )

    judul = (metadata.judul or "").strip() or None

    # Required-metadata completeness over the full required set (Kebutuhan 2.1,
    # 2.3). ``status`` is required but defaulted to Aktif when absent; we still
    # report it as missing so the caller knows the default was assumed and can
    # confirm/correct it.
    missing_fields: list[str] = []
    if jenis is None:
        missing_fields.append("jenis_peraturan")
    if nomor is None:
        missing_fields.append("nomor")
    if tahun is None:
        missing_fields.append("tahun")
    if judul is None:
        missing_fields.append("judul")
    if status_member is None:
        missing_fields.append("status")
    if tanggal_berlaku is None:
        missing_fields.append("tanggal_berlaku")
    metadata_incomplete = bool(missing_fields)

    file_ref = storage.put(data=data, filename=filename, category="regulations")

    # Non-null DB columns need placeholders when metadata is undetermined; the
    # record is flagged incomplete so these placeholders are visibly provisional
    # and can be corrected via the completion flow. Judul falls back to the
    # filename so the record stays human-readable.
    stored_status = (status_member or _DEFAULT_STATUS).value
    stored_tanggal = tanggal_berlaku or datetime.date(1900, 1, 1)

    record = RegulationDocument(
        jenis_peraturan=jenis or JenisPeraturan.UU.value,
        nomor=nomor or "",
        tahun=tahun or 0,
        judul=judul or filename.strip(),
        status=stored_status,
        tanggal_berlaku=stored_tanggal,
        bab=_clean_optional(metadata.bab),
        pasal=_clean_optional(metadata.pasal),
        ayat=_clean_optional(metadata.ayat),
        source=RecordSource.MANUAL.value,
        file_ref=file_ref,
        metadata_incomplete=metadata_incomplete,
        missing_fields=missing_fields,
    )
    session.add(record)
    session.flush()  # obtain record.id for the audit resource_ref

    append(
        session,
        AuditLogEntry(
            event_type="regulation.ingested",
            actor=_actor_for(user),
            resource_ref=f"regulation_document:{record.id}",
            new_value={
                "source": RecordSource.MANUAL.value,
                "status": stored_status,
                "metadata_incomplete": metadata_incomplete,
                "missing_fields": missing_fields,
                "file_ref": file_ref,
            },
        ),
    )
    session.commit()

    return IngestionResult(
        record_id=record.id,
        metadata_incomplete=metadata_incomplete,
        missing_fields=missing_fields,
        file_ref=file_ref,
    )


def ingest_article(
    session: Session,
    *,
    data: bytes,
    filename: str,
    content_type: str | None,
    metadata: ArticleMetadataInput,
    storage: ObjectStorage,
    user: AuthenticatedUser | None = None,
) -> IngestionResult:
    """Ingest a manual Legal_Article upload (Kebutuhan 1.2, 1.3, 1.4).

    Mirrors :func:`ingest_regulation` for the lighter article data model: the
    basic metadata whose absence flags the record incomplete is Judul, Sumber,
    and Tahun (Kebutuhan 1.3). Rejects unsupported formats before any write
    (Kebutuhan 1.4) and empty / over-limit files (Kebutuhan 1.2).
    """
    _validate_format(filename, content_type)
    _validate_size(data)

    judul = (metadata.judul or "").strip() or None
    sumber = (metadata.sumber or "").strip() or None
    tahun = _resolve_tahun(metadata.tahun)

    missing_fields: list[str] = []
    if judul is None:
        missing_fields.append("judul")
    if sumber is None:
        missing_fields.append("sumber")
    if tahun is None:
        missing_fields.append("tahun")
    metadata_incomplete = bool(missing_fields)

    file_ref = storage.put(data=data, filename=filename, category="articles")

    record = LegalArticle(
        judul=judul or filename.strip(),
        sumber=sumber or "",
        tahun=tahun,
        source=RecordSource.MANUAL.value,
        file_ref=file_ref,
        metadata_incomplete=metadata_incomplete,
        missing_fields=missing_fields,
    )
    session.add(record)
    session.flush()

    append(
        session,
        AuditLogEntry(
            event_type="article.ingested",
            actor=_actor_for(user),
            resource_ref=f"legal_article:{record.id}",
            new_value={
                "source": RecordSource.MANUAL.value,
                "metadata_incomplete": metadata_incomplete,
                "missing_fields": missing_fields,
                "file_ref": file_ref,
            },
        ),
    )
    session.commit()

    return IngestionResult(
        record_id=record.id,
        metadata_incomplete=metadata_incomplete,
        missing_fields=missing_fields,
        file_ref=file_ref,
    )


# ---------------------------------------------------------------------------
# Status version control (Kebutuhan 2.4, 2.5, 2.6)
# ---------------------------------------------------------------------------


class RegulationFetcher(Protocol):
    """Fetches a Regulation_Document by id for a status update.

    Mirrors :class:`RegulationLookup` but keyed by primary id. Expressed as an
    injectable abstraction so :func:`update_regulation_status` is exercisable
    without a live PostgreSQL (tests pass a fake fetcher).
    """

    def get(self, regulation_id: uuid.UUID) -> RegulationDocument | None:
        """Return the record for ``regulation_id`` or ``None`` when absent."""
        ...


class SessionRegulationFetcher:
    """Default :class:`RegulationFetcher` backed by the caller's DB session."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def get(self, regulation_id: uuid.UUID) -> RegulationDocument | None:
        return self._session.get(RegulationDocument, regulation_id)


def update_regulation_status(
    session: Session,
    *,
    regulation_id: uuid.UUID,
    new_status: str,
    user: AuthenticatedUser | None = None,
    fetcher: RegulationFetcher | None = None,
) -> StatusUpdateResult:
    """Change a Regulation_Document's Status and audit the change (Kebutuhan 2.4).

    Steps, in order:

    1. Validate ``new_status`` against {Aktif, Diubah, Dicabut}; reject any
       other value with :class:`InvalidStatusError` (Kebutuhan 2.2) *before* any
       mutation.
    2. Fetch the target record; raise :class:`RegulationNotFoundError` when it
       does not exist.
    3. Capture the previous Status, apply the new Status, and append one
       Audit_Log entry recording the acting User, previous Status, new Status,
       and timestamp (the Audit_Log stamps a millisecond-precision timestamp)
       (Kebutuhan 2.4). The mutation and the audit entry commit atomically; if
       the audit write fails the transaction rolls back and the Status change is
       rejected (per the ``append`` contract).

    ``fetcher`` injects the by-id lookup; when omitted a
    :class:`SessionRegulationFetcher` over ``session`` is used.

    Returns a :class:`StatusUpdateResult` with the previous and new Status.
    """
    # Validate before any mutation (Kebutuhan 2.2).
    status_member = resolve_status(new_status)
    if status_member is None:
        # An empty/absent value is not a valid status transition target.
        raise InvalidStatusError(new_status if new_status is not None else "")

    active_fetcher = fetcher or SessionRegulationFetcher(session)
    record = active_fetcher.get(regulation_id)
    if record is None:
        raise RegulationNotFoundError(regulation_id)

    previous_status = record.status
    new_value = status_member.value

    record.status = new_value
    session.add(record)

    append(
        session,
        AuditLogEntry(
            event_type="regulation.status_changed",
            actor=_actor_for(user),
            resource_ref=f"regulation_document:{regulation_id}",
            previous_value={"status": previous_status},
            new_value={"status": new_value},
        ),
    )
    session.commit()

    return StatusUpdateResult(
        regulation_id=regulation_id,
        previous_status=previous_status,
        new_status=new_value,
    )


def eligible_for_grounding_filter():
    """SQLAlchemy filter selecting regulations eligible for grounding (Kebutuhan 2.5, 2.6).

    A Regulation_Document is eligible as grounding for a new analysis unless its
    Status is ``Dicabut`` (Kebutuhan 2.5); ``Aktif`` records are eligible
    (Kebutuhan 2.6). ``Diubah`` records remain retrievable (their Citations are
    flagged with Status downstream — Kebutuhan 14.5) and so are not excluded
    here.

    Returned as a reusable filter expression the Analysis_Engine (Task 15/16)
    can apply to its retrieval query, e.g.::

        stmt = select(RegulationDocument).where(eligible_for_grounding_filter())

    This is a small, optional convenience; the Dicabut exclusion is ultimately
    enforced in the Analysis_Engine.
    """
    return RegulationDocument.status != RegulationStatus.DICABUT.value


def is_eligible_for_grounding(status: str) -> bool:
    """Return whether a regulation ``status`` is eligible for new-analysis grounding.

    Pure helper mirroring :func:`eligible_for_grounding_filter` for in-memory
    checks: everything except ``Dicabut`` is eligible (Kebutuhan 2.5, 2.6).
    """
    return status != RegulationStatus.DICABUT.value
