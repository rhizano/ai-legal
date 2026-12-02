"""Reusable clause library storage & indexing (Task 10.2 — Kebutuhan 6.4).

Implements the *reusable clause library* write slice of the *Knowledge
Management & Repository Search* component (design.md §12): when an authenticated
User saves a standard clause or clause template, persist it to the
Knowledge_Base as a :class:`~app.models.standard_clause.StandardClause`, forward
its text to the Indexer so it becomes a searchable chunk in the
Hybrid_Search_Index — retrievable on subsequent repository searches — and record
the action to the append-only Audit_Log, all in the caller's transaction.

Requirements covered (Task 10.2)
--------------------------------
- **Kebutuhan 6.4** — an authenticated User's saved standard clause / template
  is stored as a reusable clause library entry that is *retrievable on
  subsequent searches*. Retrievability is realised by forwarding the clause text
  to the Indexer with ``source_type=IndexSourceType.STANDARD_CLAUSE`` (Task 6.2
  seam). Because that discriminator is exactly the ``standard_clause`` label the
  repository search (Task 10.1, ``app.services.knowledge_search``) already keys
  on, the entry surfaces on the next ``GET /knowledge/search`` as a
  ``standard_clause`` result (Kebutuhan 6.1, 6.2).

Indexing-approach decision (consistency with Task 10.1)
-------------------------------------------------------
Task 10.1 already enumerates ``standard_clause`` as a searchable source type
(``SOURCE_STANDARD_CLAUSE``). To make a saved clause retrievable *and*
identifiable as that type, this task extends the single source-type vocabulary
rather than overloading an existing one: a new ``IndexSourceType.STANDARD_CLAUSE``
value (and the matching ``index_source_type_enum`` value in migration 0006) is
added, and the clause is indexed under it. This keeps one discriminator shared
end-to-end (model → indexer → search) instead of a parallel "tagging" scheme,
so the chunk's ``source_type`` is self-describing and the search layer needs no
special-casing.

Transaction & audit contract
----------------------------
The record is persisted, its content indexed, and one Audit_Log entry appended
within the caller's session, then committed atomically — mirroring the
Ingestion_Engine (Task 5.1), Legal_Knowledge_API sync (Task 7.3), and
Approved_Document (Task 9.1) contracts. If any step raises, the caller's
transaction is rolled back and nothing is persisted.

Testability
-----------
The Knowledge_Base models use PostgreSQL-specific column types and the Indexer
write path needs a live database, so the Indexer dependency is expressed as a
small injectable :class:`DocumentIndexer` seam (the same shape used by
``app.services.approved_document``). Production uses :class:`IndexerAdapter`
(wrapping :func:`app.services.indexer.index_document`); tests inject a recording
fake so no database/network is required.

Environment note
----------------
PostgreSQL is not available in this environment. The service is exercised with a
fake session and a fake indexer; the production Indexer path and the live
``GET /knowledge/search`` retrieval are written but exercised against a live DB
only in integration.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Protocol

from sqlalchemy.orm import Session

from app.auth.authorization import AuthenticatedUser
from app.models.enums import IndexSourceType, UserRole
from app.models.standard_clause import StandardClause
from app.services.audit_log import Actor, AuditLogEntry, append
from app.services.indexer import index_document

#: Component recorded as the Audit_Log actor when no User is attributable.
_ACTOR_COMPONENT = "Standard_Clause"

#: Audit event type recorded when a standard clause is stored (Kebutuhan 6.4).
EVENT_STANDARD_CLAUSE_STORED = "standard_clause.stored"


class StandardClauseValidationError(ValueError):
    """Raised when required standard-clause fields (judul/clause_type/text) are blank.

    Unlike the Approved_Document flow — where incomplete metadata is tolerated
    and flagged — a reusable clause library entry has no meaning without a title,
    a category, and the clause body itself: with no text there is nothing to
    index and therefore nothing retrievable (Kebutuhan 6.4). The caller (the
    router) maps this to a 422 so no empty entry is created.
    """


@dataclass(frozen=True, slots=True)
class StandardClauseInput:
    """Caller-supplied metadata + content for a standard-clause store (Kebutuhan 6.4).

    - ``judul`` — a human name/title for the clause (required).
    - ``clause_type`` — the clause category (required); it is the
      ``kategori_klausa`` dimension repository search filters on (Kebutuhan 6.2).
    - ``text`` — the clause / template body (required); the content forwarded to
      the Indexer so the entry is retrievable (Kebutuhan 6.4).
    - ``topik`` — optional topic label (a further search filter; Kebutuhan 6.2).
    """

    judul: str | None = None
    clause_type: str | None = None
    text: str | None = None
    topik: str | None = None


@dataclass(frozen=True, slots=True)
class StandardClauseResult:
    """Confirmation returned by :func:`store_standard_clause` (Kebutuhan 6.4).

    - ``record_id`` — the stored StandardClause id.
    - ``indexed`` — whether the clause text was forwarded to the Indexer so it is
      retrievable on subsequent searches (always ``True`` on success).
    """

    record_id: uuid.UUID
    indexed: bool = False


# ---------------------------------------------------------------------------
# Indexer seam (Kebutuhan 6.4 — "dapat di-retrieve pada pencarian berikutnya")
# ---------------------------------------------------------------------------


class DocumentIndexer(Protocol):
    """Forwards a stored standard clause's text to the Indexer (Kebutuhan 6.4)."""

    def index(
        self,
        *,
        text: str,
        source_id: uuid.UUID,
        source_type: IndexSourceType,
    ) -> None: ...


class IndexerAdapter:
    """Default :class:`DocumentIndexer` wrapping :func:`index_document`.

    Chunks, embeds, and writes the stored clause text to the Hybrid_Search_Index
    via the Task 6.2 indexer on the caller's session, using
    ``source_type=STANDARD_CLAUSE`` so the chunk's discriminator marks it as a
    reusable clause library entry — the same label repository search identifies
    as ``standard_clause`` (Kebutuhan 6.4, 6.1). The indexer owns its own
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


def _clean_str(raw: str | None) -> str | None:
    """Return a trimmed non-empty string, or ``None`` when absent/blank."""
    if raw is None:
        return None
    value = raw.strip()
    return value or None


def _actor_for(user: AuthenticatedUser | None) -> Actor:
    """Build an Audit_Log :class:`Actor` from the acting user (Kebutuhan 6.4).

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


def store_standard_clause(
    session: Session,
    *,
    data: StandardClauseInput,
    user: AuthenticatedUser | None = None,
    indexer: DocumentIndexer | None = None,
) -> StandardClauseResult:
    """Store a standard clause, index it, and audit the action (Task 10.2 — Kebutuhan 6.4).

    Steps, in order:

    1. Validate the required fields (Judul, clause_type, text). A blank required
       field raises :class:`StandardClauseValidationError` so no empty, useless
       entry is created (nothing to index → nothing retrievable).
    2. Persist a :class:`StandardClause` and flush to obtain its id.
    3. Forward the clause text to the Indexer with
       ``source_type=IndexSourceType.STANDARD_CLAUSE`` so it is added to the
       Hybrid_Search_Index and retrievable on subsequent repository searches as
       a ``standard_clause`` result (Kebutuhan 6.4, 6.1).
    4. Append one Audit_Log entry recording the acting User/component, the
       action, the stored clause, and a millisecond-precision timestamp, then
       commit the record, its index writes, and the audit entry atomically.

    Authorization is enforced before this service is reached (Kebutuhan 6.7).
    ``indexer`` injects the Indexer seam; when omitted an :class:`IndexerAdapter`
    over ``session`` is used. Tests pass a fake so no database/network is needed.

    Returns a :class:`StandardClauseResult` with the stored id and the
    retrievability (indexed) flag.
    """
    active_indexer = indexer if indexer is not None else IndexerAdapter(session)

    judul = _clean_str(data.judul)
    clause_type = _clean_str(data.clause_type)
    text = _clean_str(data.text)
    topik = _clean_str(data.topik)

    missing = [
        name
        for name, value in (
            ("judul", judul),
            ("clause_type", clause_type),
            ("text", text),
        )
        if value is None
    ]
    if missing:
        raise StandardClauseValidationError(
            "field wajib hilang atau kosong: " + ", ".join(missing)
        )

    record = StandardClause(
        judul=judul,
        clause_type=clause_type,
        text=text,
        topik=topik,
        created_by=_actor_for(user).user_id,
    )
    session.add(record)
    session.flush()  # obtain record.id for the index source_id + audit ref

    # Index as a standard_clause entry so it is retrievable on subsequent
    # searches and identified as a standard_clause result (Kebutuhan 6.4, 6.1).
    active_indexer.index(
        text=text,
        source_id=record.id,
        source_type=IndexSourceType.STANDARD_CLAUSE,
    )

    append(
        session,
        AuditLogEntry(
            event_type=EVENT_STANDARD_CLAUSE_STORED,
            actor=_actor_for(user),
            resource_ref=f"standard_clause:{record.id}",
            new_value={
                "action": "stored",
                "judul": record.judul,
                "clause_type": record.clause_type,
                "topik": record.topik,
                "indexed": True,
            },
        ),
    )
    session.commit()

    return StandardClauseResult(record_id=record.id, indexed=True)


__all__ = [
    "EVENT_STANDARD_CLAUSE_STORED",
    "DocumentIndexer",
    "IndexerAdapter",
    "StandardClauseInput",
    "StandardClauseResult",
    "StandardClauseValidationError",
    "store_standard_clause",
]
