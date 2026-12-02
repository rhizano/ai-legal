"""ORM model for a Hybrid_Search_Index chunk (Kebutuhan 5.5, 5.6).

A single hierarchy-aware chunk persisted to the Hybrid_Search_Index (design.md
§4 — Indexer & Hybrid_Search_Index). The hierarchy-aware splitting itself is
Task 6.1 (``app.services.chunking``); this model is the *storage* row written by
the indexer (Task 6.2), carrying both representations the hybrid search relies
on:

- a **dense embedding** in a pgvector ``vector(dim)`` column (``embedding``),
  used for semantic similarity; and
- a **sparse / BM25** representation in a PostgreSQL ``tsvector`` column
  (``text_search``) backed by a GIN index, used for full-text keyword matching.

Together these satisfy Kebutuhan 5.5 ("dense embedding + BM25 representation
written to pgvector + full-text index"). The combined dense+sparse retrieval
query is Task 6.3.

Source reference
----------------
Each chunk records which Knowledge_Base entity it was derived from via a
(``source_type``, ``source_id``) pair (see :class:`IndexSourceType`). Today the
indexer only writes Regulation_Document chunks; modelling the source generically
lets the same table hold Approved_Document pattern entries later (Kebutuhan 4.4)
without a schema change. The ``pasal`` / ``ayat`` locators and ``order_index``
mirror the :class:`app.services.chunking.Chunk` fields so a stored row is a
faithful persistence of a produced chunk (Kebutuhan 5.3, 5.4).

Embedding dimension
-------------------
The ``vector`` column width is taken from
``get_settings().llm.embedding_dim`` (default 768) so the stored vectors and the
column width stay consistent across the connector and the migration.

Environment note
----------------
The ``vector`` and ``tsvector`` column types are PostgreSQL-specific and require
a live database (with the ``vector`` extension from migration 0001) to
materialise. Unit tests for the indexer abstract the write path behind a
repository so they run without PostgreSQL; see ``app.services.indexer``.
"""

from __future__ import annotations

import uuid

from pgvector.sqlalchemy import Vector
from sqlalchemy import Integer, String
from sqlalchemy.dialects.postgresql import TSVECTOR
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.config import get_settings
from app.db import Base
from app.models.enums import INDEX_SOURCE_TYPE_ENUM
from app.models.mixins import UUIDPrimaryKeyMixin


def _embedding_dim() -> int:
    """Return the configured dense-embedding dimensionality (Requirement 5.5)."""
    return get_settings().llm.embedding_dim


class Chunk(UUIDPrimaryKeyMixin, Base):
    """A single indexed chunk in the Hybrid_Search_Index."""

    __tablename__ = "chunks"

    # -- Source reference (generic, supports Regulation_Document today and
    #    Approved_Document pattern entries later; Kebutuhan 4.4) --------------
    source_type: Mapped[str] = mapped_column(
        INDEX_SOURCE_TYPE_ENUM, nullable=False, index=True
    )
    source_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), nullable=False, index=True
    )

    # -- Hierarchical locators mirroring the produced chunk ------------------
    pasal: Mapped[str] = mapped_column(String, nullable=False)
    # ``ayat`` is nullable: a provision without an Ayat attaches only the Pasal
    # and marks the Ayat absent (Kebutuhan 5.4).
    ayat: Mapped[str | None] = mapped_column(String, nullable=True)
    order_index: Mapped[int] = mapped_column(Integer, nullable=False)

    # -- Payload -------------------------------------------------------------
    text: Mapped[str] = mapped_column(String, nullable=False)

    # -- Hybrid search representations (Kebutuhan 5.5) -----------------------
    # Dense embedding stored in pgvector; width from config.
    embedding: Mapped[list[float]] = mapped_column(
        Vector(_embedding_dim()), nullable=False
    )
    # Sparse / BM25 representation as a PostgreSQL tsvector (GIN-indexed in the
    # migration). Maintained by the indexer (to_tsvector over ``text``).
    text_search: Mapped[str] = mapped_column(TSVECTOR, nullable=False)
