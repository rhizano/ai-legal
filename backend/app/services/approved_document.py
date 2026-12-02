"""Approved_Document storage & indexing (Task 9.1).

Implements the storage slice of the *Precedent & Approved_Document Pattern
Matching* component (design.md §11): persist a previously-finalised
Contract_Document as an Approved_Document (an accepted-pattern reference) in the
Knowledge_Base, flag incomplete metadata, index it as a *distinguished*
``approved_pattern`` entry via the Indexer, and record the action to the
append-only Audit_Log — all in the caller's transaction.

Requirements covered (Task 9.1)
-------------------------------
- **Kebutuhan 4.1** — an authorised User's request stores the Approved_Document
  with its metadata (Judul, Document_Category, Tanggal Approval, and Pihak when
  available). Authorisation itself is enforced at the HTTP layer
  (``app.api.approved_documents``); this service assumes an authorised caller.
- **Kebutuhan 4.2** — when a required metadata field (Judul, Document_Category,
  Tanggal Approval) is missing/blank, the record is flagged
  ``metadata_incomplete=True`` with the missing field names listed. The record
  is still stored so it can be completed later.
- **Kebutuhan 4.4** — the stored content is forwarded to the Indexer with
  ``source_type=IndexSourceType.APPROVED_DOCUMENT`` so it is chunked and added
  to the Hybrid_Search_Index as an entry *distinguished* from a
  Regulation_Document (the chunk's ``source_type`` discriminator).
- **Kebutuhan 4.10** — the storage action is recorded to the Audit_Log with the
  acting User/component, the action, the Approved_Document involved, and a
  millisecond-precision timestamp (stamped by the Audit_Log).

Transaction & audit contract
----------------------------
The record is persisted, its content indexed, and one Audit_Log entry appended
within the caller's session, then committed atomically — mirroring the
Ingestion_Engine (Task 5.1) and Legal_Knowledge_API sync (Task 7.3) contracts.
If any step raises, the caller's transaction is rolled back and nothing is
persisted.

Testability
-----------
The Knowledge_Base models use PostgreSQL-specific column types and the Indexer
write path needs a live database, so the Indexer dependency is expressed as a
small injectable :class:`DocumentIndexer` seam (the same shape used by
``app.services.legal_knowledge_sync``). Production uses :class:`IndexerAdapter`
(wrapping :func:`app.services.indexer.index_document`); tests inject a recording
fake so no database/network is required.
"""

from __future__ import annotations

import datetime
import uuid
from dataclasses import dataclass, field
from typing import Protocol

from sqlalchemy.orm import Session

from app.auth.authorization import AuthenticatedUser
from app.models.approved_document import (
    APPROVED_PATTERN_INDEX_TYPE,
    ApprovedDocument,
)
from app.models.enums import IndexSourceType, UserRole
from app.services.audit_log import Actor, AuditLogEntry, append
from app.services.indexer import index_document

#: Component recorded as the Audit_Log actor when no User is attributable.
_ACTOR_COMPONENT = "Approved_Document"

#: Audit event type recorded when an Approved_Document is stored (Kebutuhan 4.10).
EVENT_APPROVED_DOCUMENT_STORED = "approved_document.stored"

#: Required Approved_Document metadata fields (Kebutuhan 4.1, 4.2). Absence of
#: any marks the record incomplete and lists the field by name. ``pihak`` is
#: optional ("bila tersedia") and therefore never appears in ``missing_fields``.
REQUIRED_APPROVED_DOCUMENT_FIELDS: tuple[str, ...] = (
    "judul",
    "document_category",
    "tanggal_approval",
)


@dataclass(frozen=True, slots=True)
class ApprovedDocumentInput:
    """Caller-supplied metadata + content for an Approved_Document store.

    - ``judul`` / ``document_category`` — required (Kebutuhan 4.1).
    - ``tanggal_approval`` — required; an ISO-8601 (YYYY-MM-DD) string or a
      ``date``. An unparseable/absent value is treated as missing (Kebutuhan
      4.2) rather than raising.
    - ``pihak`` — optional parties, recorded only when available (Kebutuhan 4.1).
    - ``text`` — the document content forwarded to the Indexer (Kebutuhan 4.4).
    """

    judul: str | None = None
    document_category: str | None = None
    tanggal_approval: str | datetime.date | None = None
    pihak: list[str] | None = None
    text: str = ""


@dataclass(frozen=True, slots=True)
class ApprovedDocumentResult:
    """Confirmation returned by :func:`store_approved_document` (Kebutuhan 4.1, 4.2)."""

    record_id: uuid.UUID
    metadata_incomplete: bool
    missing_fields: list[str] = field(default_factory=list)
    indexed: bool = False


# ---------------------------------------------------------------------------
# Indexer seam (Kebutuhan 4.4)
# ---------------------------------------------------------------------------


class DocumentIndexer(Protocol):
    """Forwards a stored Approved_Document's content to the Indexer (Kebutuhan 4.4)."""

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
    Hybrid_Search_Index via the Task 6.2 indexer on the caller's session, using
    ``source_type=APPROVED_DOCUMENT`` so the chunks are a distinguished
    ``approved_pattern`` entry (Kebutuhan 4.4). The indexer owns its own
    per-chunk failure handling (Kebutuhan 5.6); this adapter simply forwards.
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


def _clean_str(raw: str | None) -> str | None:
    """Return a trimmed non-empty string, or ``None`` when absent/blank."""
    if raw is None:
        return None
    value = raw.strip()
    return value or None


def _resolve_tanggal(raw: str | datetime.date | None) -> datetime.date | None:
    """Parse an ISO-8601 (YYYY-MM-DD) Tanggal Approval, or ``None``.

    An absent/unparseable value yields ``None`` so the field is flagged missing
    (Kebutuhan 4.2) rather than raising — the record is still stored for later
    completion.
    """
    if raw is None:
        return None
    if isinstance(raw, datetime.date):
        return raw
    value = raw.strip()
    if not value:
        return None
    try:
        return datetime.date.fromisoformat(value)
    except ValueError:
        return None


def _clean_pihak(raw: list[str] | None) -> list[str] | None:
    """Return a cleaned, non-empty list of parties, or ``None`` when absent.

    Trims each party and drops blanks; an empty/all-blank list becomes ``None``
    so the optional column stays null rather than an empty array.
    """
    if raw is None:
        return None
    cleaned = [p.strip() for p in raw if p is not None and p.strip()]
    return cleaned or None


def _actor_for(user: AuthenticatedUser | None) -> Actor:
    """Build an Audit_Log :class:`Actor` from the acting user (Kebutuhan 4.10).

    Uses the user's id (when parseable as a UUID) and first held role; falls
    back to a component actor so the storage event is always attributable.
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


def store_approved_document(
    session: Session,
    *,
    data: ApprovedDocumentInput,
    user: AuthenticatedUser | None = None,
    indexer: DocumentIndexer | None = None,
) -> ApprovedDocumentResult:
    """Store an Approved_Document, index it, and audit the action (Task 9.1).

    Steps, in order:

    1. Resolve metadata; compute the required-metadata completeness flag and the
       names of any missing required field (Judul, Document_Category, Tanggal
       Approval) (Kebutuhan 4.2). ``pihak`` is optional (Kebutuhan 4.1).
    2. Persist an :class:`ApprovedDocument` with ``index_type="approved_pattern"``
       (the model's constant discriminator — Kebutuhan 4.4) and flush to obtain
       its id.
    3. Forward the content to the Indexer with
       ``source_type=IndexSourceType.APPROVED_DOCUMENT`` so it is added to the
       Hybrid_Search_Index as a distinguished entry (Kebutuhan 4.4).
    4. Append one Audit_Log entry recording the acting User/component, the
       action, the Approved_Document, and a millisecond-precision timestamp
       (Kebutuhan 4.10), then commit the record, its index writes, and the audit
       entry atomically.

    Authorisation is enforced before this service is reached (Kebutuhan 4.3). If
    any step raises, the caller's transaction is rolled back and nothing is
    persisted.

    ``indexer`` injects the Indexer seam; when omitted an :class:`IndexerAdapter`
    over ``session`` is used. Tests pass a fake so no database/network is needed.

    Returns an :class:`ApprovedDocumentResult` with the stored id, completeness
    flag + missing fields, and whether the content was forwarded to the Indexer.
    """
    active_indexer = indexer if indexer is not None else IndexerAdapter(session)

    judul = _clean_str(data.judul)
    document_category = _clean_str(data.document_category)
    tanggal_approval = _resolve_tanggal(data.tanggal_approval)
    pihak = _clean_pihak(data.pihak)

    # Required-metadata completeness over the required set (Kebutuhan 4.2).
    present: dict[str, bool] = {
        "judul": judul is not None,
        "document_category": document_category is not None,
        "tanggal_approval": tanggal_approval is not None,
    }
    missing_fields = [
        name for name in REQUIRED_APPROVED_DOCUMENT_FIELDS if not present[name]
    ]
    metadata_incomplete = bool(missing_fields)

    # Non-null DB columns need placeholders when metadata is undetermined; the
    # record is flagged incomplete so the placeholders are visibly provisional
    # and can be corrected via the completion flow.
    record = ApprovedDocument(
        judul=judul or "Tanpa Judul",
        document_category=document_category or "",
        tanggal_approval=tanggal_approval or datetime.date(1900, 1, 1),
        pihak=pihak,
        # Set the discriminator explicitly (the model also defaults it): this
        # guarantees the record and its audit entry carry the distinguishing
        # ``approved_pattern`` marker even before the DB default would apply, so
        # the "distinguished from Regulation_Document" invariant holds
        # regardless of the flush/commit boundary (Kebutuhan 4.4).
        index_type=APPROVED_PATTERN_INDEX_TYPE,
        metadata_incomplete=metadata_incomplete,
        missing_fields=missing_fields,
    )
    session.add(record)
    session.flush()  # obtain record.id for the index source_id + audit ref

    # Index as a distinguished approved_pattern entry (Kebutuhan 4.4).
    active_indexer.index(
        text=data.text,
        source_id=record.id,
        source_type=IndexSourceType.APPROVED_DOCUMENT,
    )

    # Record the storage action to the Audit_Log (Kebutuhan 4.10).
    append(
        session,
        AuditLogEntry(
            event_type=EVENT_APPROVED_DOCUMENT_STORED,
            actor=_actor_for(user),
            resource_ref=f"approved_document:{record.id}",
            new_value={
                "action": "stored",
                "document_category": record.document_category,
                "index_type": record.index_type,
                "metadata_incomplete": metadata_incomplete,
                "missing_fields": missing_fields,
            },
        ),
    )
    session.commit()

    return ApprovedDocumentResult(
        record_id=record.id,
        metadata_incomplete=metadata_incomplete,
        missing_fields=missing_fields,
        indexed=True,
    )


__all__ = [
    "EVENT_APPROVED_DOCUMENT_STORED",
    "REQUIRED_APPROVED_DOCUMENT_FIELDS",
    "ApprovedDocumentInput",
    "ApprovedDocumentResult",
    "DocumentIndexer",
    "IndexerAdapter",
    "store_approved_document",
]
