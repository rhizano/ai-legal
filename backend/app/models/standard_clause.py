"""ORM model for a reusable-clause-library StandardClause (Kebutuhan 6.4).

A standard/template clause stored in the Knowledge_Base as a *reusable clause
library* entry (design.md §12 — Knowledge Management & Repository Search). When
an authenticated User saves a standard clause or clause template, the System
stores it as an entry that is retrievable on subsequent repository searches
(Kebutuhan 6.4). The stored text is also forwarded to the Indexer so it becomes
a searchable chunk in the Hybrid_Search_Index (keyed by
``IndexSourceType.STANDARD_CLAUSE`` so repository search identifies it as a
``standard_clause`` result — Kebutuhan 6.1).

Fields
------
- ``judul``         — a human name/title for the clause (required).
- ``clause_type``   — the clause category used by the repository-search
                      ``kategori_klausa`` metadata filter (Kebutuhan 6.2);
                      required so the entry is filterable.
- ``text``          — the clause / template body (required); this is the content
                      indexed for retrieval (Kebutuhan 6.4).
- ``topik``         — an optional topic label (also a search filter; Kebutuhan
                      6.2).
- ``created_by``    — optional id of the User who saved the clause, for
                      traceability.

Environment note
----------------
The UUID primary key uses PostgreSQL ``gen_random_uuid()`` and so requires a
live database to materialise; the storage service is unit-tested against a fake
session without PostgreSQL (see ``app.services.standard_clause``).
"""

from __future__ import annotations

import uuid

from sqlalchemy import String
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.models.mixins import UUIDPrimaryKeyMixin


class StandardClause(UUIDPrimaryKeyMixin, Base):
    """A reusable standard/template clause in the Knowledge_Base (Kebutuhan 6.4)."""

    __tablename__ = "standard_clauses"

    judul: Mapped[str] = mapped_column(String, nullable=False)
    clause_type: Mapped[str] = mapped_column(String, nullable=False, index=True)
    text: Mapped[str] = mapped_column(String, nullable=False)
    # Optional topic label — a repository-search filter dimension (Kebutuhan 6.2).
    topik: Mapped[str | None] = mapped_column(String, nullable=True)
    # Optional author id for traceability.
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), nullable=True
    )
