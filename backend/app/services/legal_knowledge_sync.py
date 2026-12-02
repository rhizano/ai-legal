"""Legal_Knowledge_API result storage, dedup, Status update & sync cycle (Task 7.3).

Implements the Task 7.3 slice of the *Legal_Knowledge_API Integration* component
(design.md §3, "Legal_Knowledge_API Integration — Aturan.org MCP"). Task 7.2
(``legal_knowledge_api_client``) exposes the Aturan.org MCP client: discovery
tools returning :class:`CandidateDoc` previews (semantic hits) and the
read-before-cite tools ``baca_isi_pasal`` / ``baca_isi_pasal_batch`` returning
:class:`PasalReadResult` (full norm text + identity metadata, possibly partial
success). This module runs the **sync cycle** — ``discover → read → store`` —
and **persists** the *read* Pasal into the Knowledge_Base, deduplicates, updates
regulation Status from the source, forwards successful saves to the Indexer, and
records a per-cycle summary to the Audit_Log.

Read-before-cite (Kebutuhan 3.4/3.7): a Knowledge_Base record is stored only
from a Pasal that was actually **read** (an ``ok=True`` :class:`PasalReadResult`
whose ``data`` carries the norm text + identity metadata), never from a raw
discovery preview. Failed reads (``ok=False``) are discarded/counted, never
fabricated (Kebutuhan 3.14-style discard, Kebutuhan 3.5 no-fabrication).

Requirements covered (Task 7.3)
-------------------------------
- **Kebutuhan 3.7** — store a *read* result as a Regulation_Document or
  Legal_Article with its structured metadata (Jenis/Nomor/Tahun/Judul/Status/
  Tanggal Berlaku; for an article: Judul/Sumber/Tahun). If any *required* field
  is unavailable in the response, flag the record ``metadata_incomplete=True``
  and list the missing fields by name. ``source`` is ``legal_knowledge_api``.
- **Kebutuhan 3.9** — if a result is identical to an existing record (same
  Jenis+Nomor+Tahun **or** the same Regulation_Id / canonical identifier), keep
  the existing record unchanged, create no duplicate, and count it ``skipped``.
- **Kebutuhan 3.11** — :func:`run_knowledge_sync_cycle` processes a batch of
  read results and appends exactly one summary Audit_Log entry carrying the
  endpoint, the list of MCP_Tool used, the new / updated / skipped / failure
  counts, and a millisecond-precision timestamp (**never** the API Key); it
  returns the structured summary.
- **Kebutuhan 3.12** — when the response indicates a regulation's Status changed
  to Diubah/Dicabut relative to the matched Regulation_Document, update the
  Status field and record previous/new Status, the source endpoint, and a
  timestamp to the Audit_Log.
- **Kebutuhan 3.13** — every successfully stored Regulation_Document /
  Legal_Article is forwarded to the Indexer to be indexed.
- **Kebutuhan 3.14** — if storing a result fails, discard that result's partial
  output, do **not** index it, continue processing the rest of the batch, and
  record the failure to the Audit_Log.

Testability
-----------
The Knowledge_Base models use PostgreSQL-specific column types and the Indexer
write path needs a live database, so every external dependency is expressed as a
small injectable seam, mirroring the Task 5.2 / 6.2 style:

- :class:`KnowledgeLookup` — finds an existing record by Jenis+Nomor+Tahun or by
  canonical identifier (dedup + Status-change target). Production:
  :class:`SessionKnowledgeLookup`; tests inject a fake.
- :class:`DocumentIndexer` — forwards a stored record to the Indexer. Production:
  :class:`IndexerAdapter` (wraps :func:`app.services.indexer.index_document`);
  tests inject a recording fake.

A successful store persists the record and appends its ingestion Audit_Log entry
within the caller's session; the cycle commits once at the end so the whole
batch + its summary entry are durable together.
"""

from __future__ import annotations

import datetime
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.enums import (
    IndexSourceType,
    JenisPeraturan,
    RecordSource,
    RegulationStatus,
)
from app.models.legal_article import LegalArticle
from app.models.regulation_document import RegulationDocument
from app.services.audit_log import Actor, AuditLogEntry, append
from app.services.indexer import index_document
from app.services.ingestion import (
    REQUIRED_REGULATION_FIELDS,
    resolve_status,
)
from app.services.legal_knowledge_api_client import (
    CandidateDoc,
    PasalReadResult,
)

# Component recorded as the Audit_Log actor for automated sync actions.
_ACTOR_COMPONENT = "Legal_Knowledge_API"

# Audit event types emitted by this module.
EVENT_RESULT_STORED = "legal_knowledge_api.result_stored"
EVENT_STATUS_CHANGED = "legal_knowledge_api.status_changed"
EVENT_STORE_FAILED = "legal_knowledge_api.store_failed"
EVENT_SYNC_CYCLE = "legal_knowledge_api.sync_cycle"

# Doc-type labels (``CandidateDoc.doc_type``) that mark a result as an article
# rather than a regulation. Anything else is treated as a regulation.
_ARTICLE_DOC_TYPES: frozenset[str] = frozenset({"article", "legal_article"})

# Required Legal_Article metadata whose absence flags the record incomplete
# (Kebutuhan 3.7 — mirrors the manual-ingestion article basics).
REQUIRED_ARTICLE_FIELDS: tuple[str, ...] = ("judul", "sumber", "tahun")

# A plausible range for a regulation/article year.
_MIN_YEAR = 1900
_MAX_YEAR = 2200

# Jenis label → canonical enum resolution (reused from the ingestion vocabulary).
_JENIS_ALIASES: dict[str, JenisPeraturan] = {
    "uu": JenisPeraturan.UU,
    "undang-undang": JenisPeraturan.UU,
    "pp": JenisPeraturan.PP,
    "peraturan pemerintah": JenisPeraturan.PP,
    "permen": JenisPeraturan.PERMEN,
    "peraturan menteri": JenisPeraturan.PERMEN,
    "perda": JenisPeraturan.PERDA,
    "peraturan daerah": JenisPeraturan.PERDA,
}

# Metadata keys this module reads from a CandidateDoc's structured metadata,
# tolerant of a couple of common aliases per field.
_META_KEYS: dict[str, tuple[str, ...]] = {
    "jenis": ("jenis_peraturan", "jenis", "type"),
    "nomor": ("nomor", "number", "no"),
    "tahun": ("tahun", "year"),
    "judul": ("judul", "title"),
    "status": ("status",),
    "tanggal_berlaku": ("tanggal_berlaku", "effective_date", "tanggal"),
    "sumber": ("sumber", "source", "publisher"),
}


# ---------------------------------------------------------------------------
# Outcome DTOs
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class StoredRecord:
    """A record produced by storing one :class:`CandidateDoc`.

    - ``record_id`` — id of the stored (or, for a skip, the existing) record.
    - ``kind`` — ``"regulation"`` or ``"article"``.
    - ``metadata_incomplete`` / ``missing_fields`` — completeness flag + missing
      required field names (Kebutuhan 3.7).
    """

    record_id: uuid.UUID
    kind: str
    metadata_incomplete: bool = False
    missing_fields: list[str] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class ResultOutcome:
    """The per-result classification used to tally a sync cycle.

    Exactly one of the count categories is true per processed candidate:
    ``new`` (stored for the first time), ``updated`` (an existing record's
    Status changed), ``skipped`` (duplicate kept unchanged), or ``failed``
    (storage failed, discarded, not indexed).
    """

    category: str  # one of: "new", "updated", "skipped", "failed"
    record: StoredRecord | None = None
    indexed: bool = False
    error: str | None = None


@dataclass(frozen=True, slots=True)
class SyncCycleSummary:
    """Structured summary returned by :func:`run_knowledge_sync_cycle` (Kebutuhan 3.11).

    Mirrors the design contract
    ``{endpoint, tools_used[], new, updated, skipped, failures, timestamp}``.
    ``tools_used`` is the list of MCP_Tool exercised during the cycle (discovery
    + read), de-duplicated and ordered by first use. ``timestamp`` is the
    millisecond-precision UTC moment the cycle completed.
    """

    endpoint: str
    tools_used: tuple[str, ...]
    new: int
    updated: int
    skipped: int
    failures: int
    timestamp: datetime.datetime


# ---------------------------------------------------------------------------
# Dedup / lookup seam (Kebutuhan 3.9, 3.12)
# ---------------------------------------------------------------------------


class KnowledgeLookup(Protocol):
    """Finds an existing Knowledge_Base record for dedup / Status update.

    Two lookups are needed:

    - ``find_regulation_by_identity`` — a Regulation_Document sharing the same
      Jenis+Nomor+Tahun (Kebutuhan 3.9 identity-triple dedup; also the
      Status-change target in Kebutuhan 3.12).
    - ``find_by_canonical_id`` — any Regulation_Document or Legal_Article sharing
      the same Regulation_Id / canonical identifier (Kebutuhan 3.9 canonical-id
      dedup).

    Each returns the matched ORM record or ``None``.
    """

    def find_regulation_by_identity(
        self, *, jenis: str, nomor: str, tahun: int
    ) -> RegulationDocument | None: ...

    def find_by_canonical_id(
        self, canonical_id: str
    ) -> RegulationDocument | LegalArticle | None: ...


class SessionKnowledgeLookup:
    """Default :class:`KnowledgeLookup` backed by the caller's DB session."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def find_regulation_by_identity(
        self, *, jenis: str, nomor: str, tahun: int
    ) -> RegulationDocument | None:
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

    def find_by_canonical_id(
        self, canonical_id: str
    ) -> RegulationDocument | LegalArticle | None:
        reg_stmt = (
            select(RegulationDocument)
            .where(RegulationDocument.canonical_id == canonical_id)
            .limit(1)
        )
        reg = self._session.execute(reg_stmt).scalars().first()
        if reg is not None:
            return reg
        art_stmt = (
            select(LegalArticle)
            .where(LegalArticle.canonical_id == canonical_id)
            .limit(1)
        )
        return self._session.execute(art_stmt).scalars().first()


# ---------------------------------------------------------------------------
# Indexer seam (Kebutuhan 3.13)
# ---------------------------------------------------------------------------


class DocumentIndexer(Protocol):
    """Forwards a stored Knowledge_Base record to the Indexer (Kebutuhan 3.13)."""

    def index(
        self,
        *,
        text: str,
        source_id: uuid.UUID,
        source_type: IndexSourceType,
    ) -> None: ...


class IndexerAdapter:
    """Default :class:`DocumentIndexer` wrapping :func:`index_document`.

    Chunks, embeds, and writes the stored record's text to the
    Hybrid_Search_Index via the Task 6.2 indexer on the caller's session. The
    indexer owns its own per-chunk failure handling (Kebutuhan 5.6); this adapter
    simply forwards (Kebutuhan 3.13).
    """

    def __init__(self, session: Session) -> None:
        self._session = session

    def index(
        self,
        *,
        text: str,
        source_id: uuid.UUID,
        source_type: IndexSourceType,
    ) -> None:
        index_document(
            self._session,
            text=text,
            source_id=source_id,
            source_type=source_type,
        )


# ---------------------------------------------------------------------------
# Metadata resolution helpers
# ---------------------------------------------------------------------------


def _meta_get(metadata: Mapping[str, Any], field_name: str) -> Any:
    """Return the first present alias for ``field_name`` in ``metadata``."""
    for key in _META_KEYS.get(field_name, (field_name,)):
        if key in metadata and metadata[key] not in (None, ""):
            return metadata[key]
    return None


def _resolve_jenis(raw: Any) -> str | None:
    """Resolve a free-form Jenis value to a canonical enum value, else ``None``."""
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    # Accept a value already equal to a canonical enum value (case-insensitive).
    for member in JenisPeraturan:
        if member.value.lower() == text.lower():
            return member.value
    member = _JENIS_ALIASES.get(text.lower())
    return member.value if member is not None else None


def _resolve_nomor(raw: Any) -> str | None:
    if raw is None:
        return None
    text = str(raw).strip()
    return text or None


def _resolve_tahun(raw: Any) -> int | None:
    """Parse a plausible four-digit year, else ``None``."""
    if raw is None:
        return None
    if isinstance(raw, bool):  # guard: bool is an int subclass
        return None
    if isinstance(raw, int):
        year = raw
    else:
        text = str(raw).strip()
        if not text.isdigit():
            # tolerate embedded year, e.g. "Tahun 2008"
            digits = "".join(ch for ch in text if ch.isdigit())
            if len(digits) < 4:
                return None
            year = int(digits[:4])
        else:
            year = int(text)
    return year if _MIN_YEAR <= year <= _MAX_YEAR else None


def _resolve_tanggal(raw: Any) -> datetime.date | None:
    """Parse an ISO-8601 (YYYY-MM-DD) date, else ``None``."""
    if raw is None:
        return None
    if isinstance(raw, datetime.date):
        return raw
    text = str(raw).strip()
    if not text:
        return None
    try:
        return datetime.date.fromisoformat(text)
    except ValueError:
        return None


def _clean_str(raw: Any) -> str | None:
    if raw is None:
        return None
    text = str(raw).strip()
    return text or None


def _candidate_text(candidate: CandidateDoc) -> str:
    """Build the text forwarded to the Indexer for a stored record.

    The Legal_Knowledge_API candidate carries structured metadata rather than a
    full document body; the metadata may include a ``text`` / ``body`` / ``isi``
    field. Fall back to the title so the Indexer always receives something.
    """
    for key in ("text", "body", "isi", "content"):
        value = candidate.metadata.get(key)
        if isinstance(value, str) and value.strip():
            return value
    return candidate.title or ""


def _is_article(candidate: CandidateDoc) -> bool:
    doc_type = (candidate.doc_type or "").strip().lower()
    return doc_type in _ARTICLE_DOC_TYPES


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class ResultStorageError(Exception):
    """Raised internally when storing a single result fails (Kebutuhan 3.14).

    Carries the candidate so the cycle can discard that result's partial output,
    skip indexing, record the failure, and continue with the rest of the batch.
    """


# ---------------------------------------------------------------------------
# Per-result processing
# ---------------------------------------------------------------------------


def _store_regulation(
    session: Session,
    candidate: CandidateDoc,
    *,
    endpoint: str,
    lookup: KnowledgeLookup,
    indexer: DocumentIndexer,
    actor: Actor,
) -> ResultOutcome:
    """Store / dedup / Status-update one regulation candidate.

    Order:

    1. Resolve structured metadata (Jenis/Nomor/Tahun/Judul/Status/Tanggal).
    2. Dedup (Kebutuhan 3.9): if a record with the same Regulation_Id/canonical
       id or the same Jenis+Nomor+Tahun exists, keep it unchanged. If the source
       Status differs and is Diubah/Dicabut, apply the Status update
       (Kebutuhan 3.12) → counted ``updated``; otherwise → counted ``skipped``.
    3. Otherwise persist a new Regulation_Document with completeness flags
       (Kebutuhan 3.7), append its stored-event audit entry, and forward it to
       the Indexer (Kebutuhan 3.13) → counted ``new``.
    """
    metadata = candidate.metadata
    jenis = _resolve_jenis(_meta_get(metadata, "jenis"))
    nomor = _resolve_nomor(_meta_get(metadata, "nomor"))
    tahun = _resolve_tahun(_meta_get(metadata, "tahun"))
    judul = _clean_str(_meta_get(metadata, "judul")) or _clean_str(candidate.title)
    tanggal_berlaku = _resolve_tanggal(_meta_get(metadata, "tanggal_berlaku"))
    canonical_id = _clean_str(candidate.canonical_id)
    # A supplied-but-invalid Status is treated as absent (undetermined) rather
    # than fatal — this is an external source, not operator input.
    try:
        status_member = resolve_status(_clean_str(_meta_get(metadata, "status")))
    except Exception:
        status_member = None

    # --- Dedup (Kebutuhan 3.9) --------------------------------------------
    existing: RegulationDocument | None = None
    if canonical_id is not None:
        match = lookup.find_by_canonical_id(canonical_id)
        if isinstance(match, RegulationDocument):
            existing = match
    if existing is None and jenis is not None and nomor is not None and tahun is not None:
        existing = lookup.find_regulation_by_identity(
            jenis=jenis, nomor=nomor, tahun=tahun
        )

    if existing is not None:
        return _dedup_or_status_update(
            session,
            existing=existing,
            source_status=status_member,
            endpoint=endpoint,
            actor=actor,
        )

    # --- New record (Kebutuhan 3.7) ---------------------------------------
    missing_fields = _regulation_missing_fields(
        jenis=jenis,
        nomor=nomor,
        tahun=tahun,
        judul=judul,
        status=status_member,
        tanggal_berlaku=tanggal_berlaku,
    )
    metadata_incomplete = bool(missing_fields)

    record = RegulationDocument(
        jenis_peraturan=jenis or JenisPeraturan.UU.value,
        nomor=nomor or "",
        tahun=tahun or 0,
        judul=judul or (canonical_id or "Tanpa Judul"),
        status=(status_member or RegulationStatus.AKTIF).value,
        tanggal_berlaku=tanggal_berlaku or datetime.date(1900, 1, 1),
        canonical_id=canonical_id,
        source=RecordSource.LEGAL_KNOWLEDGE_API.value,
        file_ref="",
        metadata_incomplete=metadata_incomplete,
        missing_fields=missing_fields,
    )
    session.add(record)
    session.flush()  # obtain record.id

    append(
        session,
        AuditLogEntry(
            event_type=EVENT_RESULT_STORED,
            actor=actor,
            resource_ref=f"regulation_document:{record.id}",
            new_value={
                "source": RecordSource.LEGAL_KNOWLEDGE_API.value,
                "endpoint": endpoint,
                "kind": "regulation",
                "status": record.status,
                "metadata_incomplete": metadata_incomplete,
                "missing_fields": missing_fields,
                "canonical_id": canonical_id,
            },
        ),
    )

    # Forward the stored record to the Indexer (Kebutuhan 3.13).
    indexer.index(
        text=_candidate_text(candidate),
        source_id=record.id,
        source_type=IndexSourceType.REGULATION_DOCUMENT,
    )

    return ResultOutcome(
        category="new",
        record=StoredRecord(
            record_id=record.id,
            kind="regulation",
            metadata_incomplete=metadata_incomplete,
            missing_fields=missing_fields,
        ),
        indexed=True,
    )


def _dedup_or_status_update(
    session: Session,
    *,
    existing: RegulationDocument,
    source_status: RegulationStatus | None,
    endpoint: str,
    actor: Actor,
) -> ResultOutcome:
    """Handle a matched existing regulation (Kebutuhan 3.9, 3.12).

    If the source Status indicates a change to Diubah/Dicabut relative to the
    existing record, update the Status and audit the change (``updated``).
    Otherwise keep the record unchanged (``skipped``).
    """
    if (
        source_status is not None
        and source_status in (RegulationStatus.DIUBAH, RegulationStatus.DICABUT)
        and existing.status != source_status.value
    ):
        previous_status = existing.status
        existing.status = source_status.value
        session.add(existing)
        append(
            session,
            AuditLogEntry(
                event_type=EVENT_STATUS_CHANGED,
                actor=actor,
                resource_ref=f"regulation_document:{existing.id}",
                previous_value={"status": previous_status},
                new_value={
                    "status": source_status.value,
                    "endpoint": endpoint,
                },
            ),
        )
        return ResultOutcome(
            category="updated",
            record=StoredRecord(record_id=existing.id, kind="regulation"),
        )

    # Duplicate kept unchanged — no second record, not indexed (Kebutuhan 3.9).
    return ResultOutcome(
        category="skipped",
        record=StoredRecord(record_id=existing.id, kind="regulation"),
    )


def _store_article(
    session: Session,
    candidate: CandidateDoc,
    *,
    endpoint: str,
    lookup: KnowledgeLookup,
    indexer: DocumentIndexer,
    actor: Actor,
) -> ResultOutcome:
    """Store / dedup one article candidate (Kebutuhan 3.7, 3.9, 3.13).

    Articles carry a lighter metadata set (Judul/Sumber/Tahun). Dedup for an
    article uses the canonical identifier only (articles have no Jenis+Nomor+
    Tahun identity triple).
    """
    metadata = candidate.metadata
    judul = _clean_str(_meta_get(metadata, "judul")) or _clean_str(candidate.title)
    sumber = _clean_str(_meta_get(metadata, "sumber"))
    tahun = _resolve_tahun(_meta_get(metadata, "tahun"))
    canonical_id = _clean_str(candidate.canonical_id)

    # Dedup via Regulation_Id / canonical id (Kebutuhan 3.9).
    if canonical_id is not None:
        match = lookup.find_by_canonical_id(canonical_id)
        if isinstance(match, LegalArticle):
            return ResultOutcome(
                category="skipped",
                record=StoredRecord(record_id=match.id, kind="article"),
            )

    missing_fields: list[str] = []
    if judul is None:
        missing_fields.append("judul")
    if sumber is None:
        missing_fields.append("sumber")
    if tahun is None:
        missing_fields.append("tahun")
    metadata_incomplete = bool(missing_fields)

    record = LegalArticle(
        judul=judul or (canonical_id or "Tanpa Judul"),
        sumber=sumber or "",
        tahun=tahun,
        canonical_id=canonical_id,
        source=RecordSource.LEGAL_KNOWLEDGE_API.value,
        file_ref="",
        metadata_incomplete=metadata_incomplete,
        missing_fields=missing_fields,
    )
    session.add(record)
    session.flush()

    append(
        session,
        AuditLogEntry(
            event_type=EVENT_RESULT_STORED,
            actor=actor,
            resource_ref=f"legal_article:{record.id}",
            new_value={
                "source": RecordSource.LEGAL_KNOWLEDGE_API.value,
                "endpoint": endpoint,
                "kind": "article",
                "metadata_incomplete": metadata_incomplete,
                "missing_fields": missing_fields,
                "canonical_id": canonical_id,
            },
        ),
    )

    indexer.index(
        text=_candidate_text(candidate),
        source_id=record.id,
        source_type=IndexSourceType.REGULATION_DOCUMENT,
    )

    return ResultOutcome(
        category="new",
        record=StoredRecord(
            record_id=record.id,
            kind="article",
            metadata_incomplete=metadata_incomplete,
            missing_fields=missing_fields,
        ),
        indexed=True,
    )


def _regulation_missing_fields(
    *,
    jenis: str | None,
    nomor: str | None,
    tahun: int | None,
    judul: str | None,
    status: RegulationStatus | None,
    tanggal_berlaku: datetime.date | None,
) -> list[str]:
    """Return the names of required regulation fields absent in the response.

    Uses the same required set and order as manual ingestion
    (:data:`REQUIRED_REGULATION_FIELDS`) so completeness flagging is consistent
    across both ingestion paths (Kebutuhan 3.7 / 2.3).
    """
    present: dict[str, bool] = {
        "jenis_peraturan": jenis is not None,
        "nomor": nomor is not None,
        "tahun": tahun is not None,
        "judul": judul is not None,
        "status": status is not None,
        "tanggal_berlaku": tanggal_berlaku is not None,
    }
    return [name for name in REQUIRED_REGULATION_FIELDS if not present[name]]


def store_result(
    session: Session,
    candidate: CandidateDoc,
    *,
    endpoint: str,
    lookup: KnowledgeLookup,
    indexer: DocumentIndexer,
    actor: Actor | None = None,
) -> ResultOutcome:
    """Store one Legal_Knowledge_API result, with dedup / Status update / index.

    Dispatches on the candidate's ``doc_type`` to the regulation or article path.
    On any storage failure this raises :class:`ResultStorageError`; the sync
    cycle catches it, discards the partial output, skips indexing, records the
    failure, and continues the batch (Kebutuhan 3.14). Callers that want the
    failure folded into a batch should use :func:`run_knowledge_sync_cycle`.

    This is the low-level ``CandidateDoc`` store path. The read-before-cite
    entry point is :func:`store_read_result`, which maps an ``ok=True``
    :class:`PasalReadResult` (a Pasal actually read via ``baca_isi_pasal`` /
    ``baca_isi_pasal_batch``) onto this same path (Kebutuhan 3.7).
    """
    acting = actor if actor is not None else Actor(component=_ACTOR_COMPONENT)
    try:
        if _is_article(candidate):
            return _store_article(
                session,
                candidate,
                endpoint=endpoint,
                lookup=lookup,
                indexer=indexer,
                actor=acting,
            )
        return _store_regulation(
            session,
            candidate,
            endpoint=endpoint,
            lookup=lookup,
            indexer=indexer,
            actor=acting,
        )
    except ResultStorageError:
        raise
    except Exception as exc:  # pragma: no cover - exercised via a failing fake
        raise ResultStorageError(str(exc)) from exc


# ---------------------------------------------------------------------------
# Read-before-cite mapping: PasalReadResult → stored record (Kebutuhan 3.7)
# ---------------------------------------------------------------------------

# Norm-text keys a read payload may carry; the first present one is the body
# forwarded to the Indexer.
_NORM_TEXT_KEYS: tuple[str, ...] = ("text", "isi", "bunyi", "content", "body")


def read_result_to_candidate(result: PasalReadResult) -> CandidateDoc:
    """Map an ``ok=True`` :class:`PasalReadResult` to a storable :class:`CandidateDoc`.

    The read payload (``result.data``) carries the full norm text plus the
    regulation's identity metadata (Jenis/Nomor/Tahun/Judul/Status/Tanggal
    Berlaku), returned by ``baca_isi_pasal`` / ``baca_isi_pasal_batch``. This is
    the only legitimate source for a stored Knowledge_Base record under
    read-before-cite (Kebutuhan 3.4/3.7) — a raw discovery preview is never
    stored.

    The tool-provided ``regulation_id`` (6 digits) becomes the candidate's
    ``canonical_id`` (the Regulation_Id used for dedup, Kebutuhan 3.9); the read
    Pasal number is carried on ``pasal``. No identifier, title, number, year, or
    norm text is fabricated — everything comes from the read payload
    (Kebutuhan 3.5). Only call this for an ``ok=True`` result.
    """
    if not result.ok or result.data is None:
        raise ResultStorageError(
            "hanya PasalReadResult ok=True yang boleh disimpan (read-before-cite)"
        )
    data = dict(result.data)
    # The read payload is the structured metadata the storage path inspects; make
    # sure the tool-provided norm text survives under a key the indexer text
    # resolver (``_candidate_text``) recognises.
    norm_text = next(
        (
            str(data[key])
            for key in _NORM_TEXT_KEYS
            if isinstance(data.get(key), str) and data.get(key)
        ),
        None,
    )
    if norm_text is not None:
        data.setdefault("text", norm_text)
    doc_type = _clean_str(data.get("doc_type") or data.get("type")) or "regulation"
    title = _clean_str(data.get("judul") or data.get("title"))
    return CandidateDoc(
        title=title,
        doc_type=doc_type,
        canonical_id=result.regulation_id,
        pasal=result.pasal,
        metadata=data,
    )


def store_read_result(
    session: Session,
    result: PasalReadResult,
    *,
    endpoint: str,
    lookup: KnowledgeLookup,
    indexer: DocumentIndexer,
    actor: Actor | None = None,
) -> ResultOutcome:
    """Store one *read* Pasal result into the Knowledge_Base (Kebutuhan 3.7).

    Enforces read-before-cite: only an ``ok=True`` :class:`PasalReadResult`
    (norm text actually read via ``baca_isi_pasal`` / ``baca_isi_pasal_batch``)
    is stored. A failed read (``ok=False``) must not be stored or fabricated —
    the sync cycle discards/counts it (Kebutuhan 3.14) and never calls this. The
    read payload is mapped to a :class:`CandidateDoc` and persisted through the
    shared :func:`store_result` path (dedup / Status update / index).
    """
    candidate = read_result_to_candidate(result)
    return store_result(
        session,
        candidate,
        endpoint=endpoint,
        lookup=lookup,
        indexer=indexer,
        actor=actor,
    )


# ---------------------------------------------------------------------------
# Sync cycle (Kebutuhan 3.11, 3.14)
# ---------------------------------------------------------------------------


def run_knowledge_sync_cycle(
    session: Session,
    *,
    endpoint: str,
    read_results: Sequence[PasalReadResult],
    tools_used: Sequence[str] = (),
    lookup: KnowledgeLookup | None = None,
    indexer: DocumentIndexer | None = None,
    actor: Actor | None = None,
    now: datetime.datetime | None = None,
) -> SyncCycleSummary:
    """Run one Knowledge_Base sync cycle over *read* Pasal and summarise it.

    A cycle follows ``discover → read → store`` (design.md §3): the caller
    discovers candidate Pasal, reads them via ``baca_isi_pasal`` /
    ``baca_isi_pasal_batch`` (read-before-cite, batch ≤20), and hands the
    resulting :class:`PasalReadResult` batch here. Store the full MCP_Tool set
    exercised during the cycle (discovery + read) in ``tools_used`` so the
    summary audit can record it (Kebutuhan 3.11).

    For each read result:

    - ``ok=False`` — the Pasal could not be read; its (absent) output is
      discarded and it is counted as a ``failure`` — never fabricated into a
      stored record (read-before-cite, Kebutuhan 3.5/3.14).
    - ``ok=True`` — the read payload is stored via :func:`store_read_result`
      (dedup / Status update / index), tallied ``new`` / ``updated`` /
      ``skipped``. A storage failure (:class:`ResultStorageError` or any
      unexpected error) is contained: the partial output is discarded, it is
      **not** indexed, its failure is recorded to the Audit_Log, and the loop
      continues with the remaining results (Kebutuhan 3.14).

    At the end it appends exactly one summary Audit_Log entry carrying the
    endpoint, the list of MCP_Tool used, the new / updated / skipped / failure
    counts, and a millisecond-precision timestamp — and **never** the API Key
    (Kebutuhan 3.11). It then commits the whole batch + summary atomically and
    returns the structured :class:`SyncCycleSummary`.

    ``lookup`` / ``indexer`` default to session-backed implementations; tests
    inject fakes so no live PostgreSQL / network is required. ``now`` is
    injectable so a test can assert a deterministic timestamp.
    """
    active_lookup = lookup if lookup is not None else SessionKnowledgeLookup(session)
    active_indexer = indexer if indexer is not None else IndexerAdapter(session)
    acting = actor if actor is not None else Actor(component=_ACTOR_COMPONENT)

    counts = {"new": 0, "updated": 0, "skipped": 0, "failures": 0}

    for index, result in enumerate(read_results):
        # Read-before-cite: a Pasal that was not read successfully is discarded
        # and counted, never stored or fabricated (Kebutuhan 3.5/3.14).
        if not result.ok:
            counts["failures"] += 1
            _log_store_failure(
                session,
                endpoint=endpoint,
                index=index,
                regulation_id=result.regulation_id,
                pasal=result.pasal,
                error=result.error or "read_failed",
                actor=acting,
            )
            continue

        try:
            outcome = store_read_result(
                session,
                result,
                endpoint=endpoint,
                lookup=active_lookup,
                indexer=active_indexer,
                actor=acting,
            )
        except Exception as exc:  # noqa: BLE001 - contain per-result failure (3.14)
            counts["failures"] += 1
            _log_store_failure(
                session,
                endpoint=endpoint,
                index=index,
                regulation_id=result.regulation_id,
                pasal=result.pasal,
                error=str(exc),
                actor=acting,
            )
            continue

        if outcome.category == "new":
            counts["new"] += 1
        elif outcome.category == "updated":
            counts["updated"] += 1
        elif outcome.category == "skipped":
            counts["skipped"] += 1

    timestamp = _truncate_ms(now or datetime.datetime.now(datetime.UTC))
    ordered_tools = _dedupe_preserve_order(tools_used)

    append(
        session,
        AuditLogEntry(
            event_type=EVENT_SYNC_CYCLE,
            actor=acting,
            resource_ref=f"legal_knowledge_api:{endpoint}",
            new_value={
                "endpoint": endpoint,
                "tools_used": list(ordered_tools),
                "new": counts["new"],
                "updated": counts["updated"],
                "skipped": counts["skipped"],
                "failures": counts["failures"],
                "timestamp": timestamp.isoformat(),
            },
        ),
    )
    session.commit()

    return SyncCycleSummary(
        endpoint=endpoint,
        tools_used=ordered_tools,
        new=counts["new"],
        updated=counts["updated"],
        skipped=counts["skipped"],
        failures=counts["failures"],
        timestamp=timestamp,
    )


def _dedupe_preserve_order(tools: Sequence[str]) -> tuple[str, ...]:
    """Return the MCP_Tool names de-duplicated, ordered by first use (Kebutuhan 3.11)."""
    seen: set[str] = set()
    ordered: list[str] = []
    for tool in tools:
        name = str(tool).strip()
        if not name or name in seen:
            continue
        seen.add(name)
        ordered.append(name)
    return tuple(ordered)


def _log_store_failure(
    session: Session,
    *,
    endpoint: str,
    index: int,
    regulation_id: str | None,
    pasal: str | None,
    error: str,
    actor: Actor,
) -> None:
    """Record a single result's storage/read failure to the Audit_Log (Kebutuhan 3.14).

    Records the endpoint, the batch position, and the read Pasal's identifying
    hints (Regulation_Id / Pasal) plus the error — enough to triage the failure
    without blocking the rest of the batch. The partial output is discarded by
    not persisting the record; see :func:`store_read_result`.
    """
    append(
        session,
        AuditLogEntry(
            event_type=EVENT_STORE_FAILED,
            actor=actor,
            resource_ref=f"legal_knowledge_api:{endpoint}",
            new_value={
                "endpoint": endpoint,
                "batch_index": index,
                "regulation_id": regulation_id,
                "pasal": pasal,
                "error": error,
                "outcome": "discarded",
            },
        ),
    )


def _truncate_ms(moment: datetime.datetime) -> datetime.datetime:
    """Truncate a datetime to millisecond precision (Kebutuhan 3.11)."""
    return moment.replace(microsecond=(moment.microsecond // 1000) * 1000)


__all__ = [
    "DocumentIndexer",
    "IndexerAdapter",
    "KnowledgeLookup",
    "ResultOutcome",
    "ResultStorageError",
    "SessionKnowledgeLookup",
    "StoredRecord",
    "SyncCycleSummary",
    "read_result_to_candidate",
    "run_knowledge_sync_cycle",
    "store_read_result",
    "store_result",
]
