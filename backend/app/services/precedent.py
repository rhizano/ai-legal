"""Precedent storage & search (Task 9.2).

Implements the Precedent slice of the *Precedent & Approved_Document Pattern
Matching* component (design.md §11): persist a past contract / legal case /
internal legal decision as a :class:`~app.models.precedent.Precedent` in the
Knowledge_Base, flag incomplete metadata, and search stored Precedents through
the Hybrid_Search_Index — each result traceable by its Judul and unique id.
Every material action is recorded to the append-only Audit_Log.

Requirements covered (Task 9.2)
-------------------------------
- **Kebutuhan 7.1** — storing a Precedent records its metadata (Judul, Tanggal,
  Pihak, Kategori). When a required field is missing/blank the record is flagged
  ``metadata_incomplete=True`` with the missing field names listed; the record
  is still stored so it can be completed later.
- **Kebutuhan 7.2** — a Precedent search returns at most 50 Precedents via the
  Hybrid_Search_Index, ordered by relevance score descending.
- **Kebutuhan 7.3** — each returned Precedent carries its Judul and unique
  identifier so its source can be traced.
- **Kebutuhan 7.6** — authorization is enforced at the HTTP layer
  (``app.api.precedents``); an unauthenticated/unauthorized caller is rejected
  without any Precedent content being revealed. This service assumes an
  authorized caller.
- **Kebutuhan 7.7** — storing a Precedent and searching Precedents are recorded
  to the Audit_Log with the acting User/component, the action, the Precedent(s)
  involved, and a timestamp (stamped by the Audit_Log).

Search design & testability
----------------------------
Requirement 7.2 retrieves Precedents *via the Hybrid_Search_Index* ordered by
relevance. The Hybrid_Search_Index read path is the Task 6.3
:func:`app.services.retrieval.retrieve` seam, which returns scored
:class:`~app.services.retrieval.Candidate` chunks keyed by ``(source_type,
source_id)``. Precedent retrieval is therefore expressed behind a small
injectable :class:`PrecedentSearcher` seam so the relevance-ordering + ≤50 +
"Judul + id" logic is unit-testable without a live PostgreSQL / network:

- :class:`HybridPrecedentSearcher` is the production implementation. It runs the
  hybrid query, keeps only Precedent-sourced candidates in their returned
  (relevance-descending) order, de-duplicates by Precedent id (a Precedent may
  surface via several chunks — its best-ranked occurrence wins), resolves each
  to its stored Judul, and truncates to ``k`` (≤50).
- Tests inject a fake searcher returning controlled, ordered hits so the
  caller-visible contract (≤50, relevance order, Judul + id) is exercised
  offline.

Transaction & audit contract
----------------------------
:func:`store_precedent` persists the record and appends one Audit_Log entry
within the caller's session, then commits atomically — mirroring the Task 9.1
Approved_Document contract. :func:`search_precedents` appends one search
Audit_Log entry (Kebutuhan 7.7) and commits it. If any step raises, the caller's
transaction is rolled back and nothing is persisted.
"""

from __future__ import annotations

import datetime
import uuid
from dataclasses import dataclass, field
from typing import Protocol

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth.authorization import AuthenticatedUser
from app.models.enums import UserRole
from app.models.precedent import Precedent
from app.services.audit_log import Actor, AuditLogEntry, append
from app.services.retrieval import DEFAULT_K, Candidate, retrieve

#: Component recorded as the Audit_Log actor when no User is attributable.
_ACTOR_COMPONENT = "Precedent"

#: Audit event type recorded when a Precedent is stored (Kebutuhan 7.7).
EVENT_PRECEDENT_STORED = "precedent.stored"

#: Audit event type recorded when Precedents are searched (Kebutuhan 7.7).
EVENT_PRECEDENT_SEARCHED = "precedent.searched"

#: The source_type label a Precedent-derived Hybrid_Search_Index candidate
#: carries. Kept as a module constant so storage/search/index agree on the same
#: discriminator (the retrieval ``Candidate.source_type`` is compared against it
#: by value, tolerating either a plain string or a StrEnum member).
PRECEDENT_SOURCE_TYPE = "precedent"

#: Required Precedent metadata fields (Kebutuhan 7.1). Absence of any marks the
#: record incomplete and lists the field by name.
REQUIRED_PRECEDENT_FIELDS: tuple[str, ...] = (
    "judul",
    "tanggal",
    "pihak",
    "kategori",
)


@dataclass(frozen=True, slots=True)
class PrecedentInput:
    """Caller-supplied metadata for a Precedent store (Kebutuhan 7.1).

    - ``judul`` / ``kategori`` — required; a missing/blank value is treated as
      missing (flagged, not raised).
    - ``tanggal`` — required; an ISO-8601 (YYYY-MM-DD) string or a ``date``. An
      unparseable/absent value is treated as missing.
    - ``pihak`` — required parties; an absent/all-blank list is treated as
      missing.
    """

    judul: str | None = None
    tanggal: str | datetime.date | None = None
    pihak: list[str] | None = None
    kategori: str | None = None


@dataclass(frozen=True, slots=True)
class PrecedentStoreResult:
    """Confirmation returned by :func:`store_precedent` (Kebutuhan 7.1)."""

    record_id: uuid.UUID
    metadata_incomplete: bool
    missing_fields: list[str] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class PrecedentHit:
    """One Precedent search result (Kebutuhan 7.2, 7.3).

    Carries the Precedent's unique ``id`` and ``judul`` so the source can be
    traced (Kebutuhan 7.3); ``relevance_score`` is the Hybrid_Search_Index
    combined score used for ordering (Kebutuhan 7.2).
    """

    precedent_id: uuid.UUID
    judul: str
    relevance_score: float


@dataclass(frozen=True, slots=True)
class PrecedentSearchResult:
    """Confirmation returned by :func:`search_precedents` (Kebutuhan 7.2, 7.5).

    ``hits`` is ordered by relevance descending and capped at ``k`` (≤50). When
    no Precedent matches, ``hits`` is empty — the caller states explicitly that
    none were found and never fabricates a Precedent (Kebutuhan 7.5).
    """

    hits: list[PrecedentHit] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Search seam (Kebutuhan 7.2, 7.3)
# ---------------------------------------------------------------------------


class PrecedentSearcher(Protocol):
    """Retrieves Precedents from the Hybrid_Search_Index ordered by relevance.

    Abstracts the PostgreSQL-backed hybrid query so the ≤50 / relevance-order /
    "Judul + id" contract is unit-testable without a live database. Returns at
    most ``k`` :class:`PrecedentHit`, ordered by relevance descending.
    """

    def search(self, query: str, k: int) -> list[PrecedentHit]: ...


class HybridPrecedentSearcher:
    """Default :class:`PrecedentSearcher` over the Task 6.3 retrieval seam.

    Runs the hybrid retrieval, keeps only Precedent-sourced candidates in their
    returned (relevance-descending) order, de-duplicates by Precedent id (the
    best-ranked occurrence wins), resolves each to its stored Judul from the
    ``precedents`` table, and truncates to ``k`` (Kebutuhan 7.2, 7.3).

    The underlying :func:`retrieve` runs pgvector + ``ts_rank`` queries that need
    a live PostgreSQL; this adapter is therefore written but exercised against a
    live DB only in integration. Unit tests inject a fake searcher instead.
    """

    def __init__(self, session: Session) -> None:
        self._session = session

    def search(self, query: str, k: int) -> list[PrecedentHit]:
        # Over-fetch is unnecessary: retrieve already returns at most k
        # candidates ordered by combined score descending (Kebutuhan 5.7).
        candidates: list[Candidate] = retrieve(query, k, session=self._session)

        # Keep only Precedent-sourced candidates, de-duplicated by Precedent id
        # preserving the relevance-descending order retrieve guarantees.
        best_score: dict[uuid.UUID, float] = {}
        order: list[uuid.UUID] = []
        for cand in candidates:
            if str(cand.source_type) != PRECEDENT_SOURCE_TYPE:
                continue
            pid = cand.source_id
            if pid not in best_score:
                best_score[pid] = cand.combined_score
                order.append(pid)

        if not order:
            return []

        # Resolve Judul for each surfaced Precedent (Kebutuhan 7.3). A candidate
        # whose Precedent no longer exists is dropped rather than fabricated.
        rows = self._session.execute(
            select(Precedent.id, Precedent.judul).where(Precedent.id.in_(order))
        ).all()
        judul_by_id = {row.id: row.judul for row in rows}

        hits = [
            PrecedentHit(
                precedent_id=pid,
                judul=judul_by_id[pid],
                relevance_score=best_score[pid],
            )
            for pid in order
            if pid in judul_by_id
        ]
        return hits[:k]


# ---------------------------------------------------------------------------
# Metadata resolution helpers (shared shape with approved_document)
# ---------------------------------------------------------------------------


def _clean_str(raw: str | None) -> str | None:
    """Return a trimmed non-empty string, or ``None`` when absent/blank."""
    if raw is None:
        return None
    value = raw.strip()
    return value or None


def _resolve_tanggal(raw: str | datetime.date | None) -> datetime.date | None:
    """Parse an ISO-8601 (YYYY-MM-DD) Tanggal, or ``None``.

    An absent/unparseable value yields ``None`` so the field is flagged missing
    (Kebutuhan 7.1) rather than raising — the record is still stored for later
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
    so Pihak is treated as missing metadata (Kebutuhan 7.1) rather than stored
    as an empty array.
    """
    if raw is None:
        return None
    cleaned = [p.strip() for p in raw if p is not None and p.strip()]
    return cleaned or None


def _actor_for(user: AuthenticatedUser | None) -> Actor:
    """Build an Audit_Log :class:`Actor` from the acting user (Kebutuhan 7.7).

    Uses the user's id (when parseable as a UUID) and first held role; falls
    back to a component actor so the action is always attributable.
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


def store_precedent(
    session: Session,
    *,
    data: PrecedentInput,
    user: AuthenticatedUser | None = None,
) -> PrecedentStoreResult:
    """Store a Precedent and audit the action (Task 9.2 — Kebutuhan 7.1, 7.7).

    Steps, in order:

    1. Resolve metadata; compute the required-metadata completeness flag and the
       names of any missing required field (Judul, Tanggal, Pihak, Kategori)
       (Kebutuhan 7.1).
    2. Persist a :class:`~app.models.precedent.Precedent` and flush to obtain its
       id.
    3. Append one Audit_Log entry recording the acting User/component, the
       action, the Precedent, and a millisecond-precision timestamp
       (Kebutuhan 7.7), then commit the record and the audit entry atomically.

    Authorization is enforced before this service is reached (Kebutuhan 7.6). If
    any step raises, the caller's transaction is rolled back and nothing is
    persisted.

    Returns a :class:`PrecedentStoreResult` with the stored id, completeness
    flag, and missing field names.
    """
    judul = _clean_str(data.judul)
    tanggal = _resolve_tanggal(data.tanggal)
    pihak = _clean_pihak(data.pihak)
    kategori = _clean_str(data.kategori)

    present: dict[str, bool] = {
        "judul": judul is not None,
        "tanggal": tanggal is not None,
        "pihak": pihak is not None,
        "kategori": kategori is not None,
    }
    missing_fields = [
        name for name in REQUIRED_PRECEDENT_FIELDS if not present[name]
    ]
    metadata_incomplete = bool(missing_fields)

    # Non-null DB columns need placeholders when metadata is undetermined; the
    # record is flagged incomplete so the placeholders are visibly provisional
    # and can be corrected via the completion flow.
    record = Precedent(
        judul=judul or "Tanpa Judul",
        tanggal=tanggal or datetime.date(1900, 1, 1),
        pihak=pihak or [],
        kategori=kategori or "",
        metadata_incomplete=metadata_incomplete,
        missing_fields=missing_fields,
    )
    session.add(record)
    session.flush()  # obtain record.id for the audit ref

    append(
        session,
        AuditLogEntry(
            event_type=EVENT_PRECEDENT_STORED,
            actor=_actor_for(user),
            resource_ref=f"precedent:{record.id}",
            new_value={
                "action": "stored",
                "kategori": record.kategori,
                "metadata_incomplete": metadata_incomplete,
                "missing_fields": missing_fields,
            },
        ),
    )
    session.commit()

    return PrecedentStoreResult(
        record_id=record.id,
        metadata_incomplete=metadata_incomplete,
        missing_fields=missing_fields,
    )


def search_precedents(
    session: Session,
    *,
    query: str,
    k: int = DEFAULT_K,
    user: AuthenticatedUser | None = None,
    searcher: PrecedentSearcher | None = None,
) -> PrecedentSearchResult:
    """Search Precedents via the Hybrid_Search_Index and audit it (Task 9.2).

    Returns at most ``k`` (capped at :data:`~app.services.retrieval.DEFAULT_K` =
    50 — Kebutuhan 7.2) :class:`PrecedentHit`, ordered by relevance descending,
    each carrying the Precedent's Judul and unique id (Kebutuhan 7.3). When no
    Precedent matches, ``hits`` is empty so the caller can state explicitly that
    none were found without fabricating a Precedent (Kebutuhan 7.5).

    The search is recorded to the Audit_Log with the acting User/component, the
    query, the number of results, and a timestamp (Kebutuhan 7.7).

    Authorization is enforced before this service is reached (Kebutuhan 7.6).
    ``searcher`` injects the Hybrid_Search_Index seam; when omitted a
    :class:`HybridPrecedentSearcher` over ``session`` is used. Tests pass a fake
    so no database/network is required.

    ``k`` is clamped to ``[0, DEFAULT_K]`` so a caller can never request more
    than the 50-result ceiling (Kebutuhan 7.2).
    """
    effective_k = max(0, min(k, DEFAULT_K))
    active_searcher = (
        searcher if searcher is not None else HybridPrecedentSearcher(session)
    )

    hits = active_searcher.search(query, effective_k) if effective_k > 0 else []
    # Defensive: honour the ≤50 ceiling even if a searcher over-returns.
    hits = hits[:effective_k]

    append(
        session,
        AuditLogEntry(
            event_type=EVENT_PRECEDENT_SEARCHED,
            actor=_actor_for(user),
            resource_ref="precedent:search",
            new_value={
                "action": "searched",
                "query": query,
                "k": effective_k,
                "result_count": len(hits),
            },
        ),
    )
    session.commit()

    return PrecedentSearchResult(hits=hits)


__all__ = [
    "EVENT_PRECEDENT_SEARCHED",
    "EVENT_PRECEDENT_STORED",
    "PRECEDENT_SOURCE_TYPE",
    "REQUIRED_PRECEDENT_FIELDS",
    "HybridPrecedentSearcher",
    "PrecedentHit",
    "PrecedentInput",
    "PrecedentSearchResult",
    "PrecedentSearcher",
    "PrecedentStoreResult",
    "search_precedents",
    "store_precedent",
]
