"""Create the Hybrid_Search_Index ``chunks`` table (Task 6.2).

Creates the ``chunks`` table defined in ``app.models.chunk`` — the storage row
the Indexer writes for each hierarchy-aware chunk (design.md §4;
Kebutuhan 5.5). Each row carries both hybrid-search representations:

- ``embedding``    ``vector(dim)`` (pgvector) — the dense embedding; ``dim`` is
                   read from ``get_settings().llm.embedding_dim`` (default 768)
                   so the column width matches the vectors the connector emits.
- ``text_search``  ``tsvector`` — the sparse / BM25 representation, GIN-indexed
                   for full-text keyword matching.

A chunk's source is a generic (``source_type``, ``source_id``) pair so the same
table can later hold Approved_Document pattern entries (Kebutuhan 4.4) without a
schema change. ``source_type`` is backed by a new native ENUM
``index_source_type_enum`` {regulation_document, approved_document}.

Indexes
-------
- ``ix_chunks_text_search`` — a **GIN** index on the ``tsvector`` column backing
  full-text / BM25 retrieval (Kebutuhan 5.5). (Required.)
- ``ix_chunks_embedding`` — an **ivfflat** index on the ``vector`` column for
  approximate nearest-neighbour dense search (cosine ops). This speeds up the
  dense half of the hybrid retrieval in Task 6.3. ivfflat requires the ``lists``
  parameter and is best created after some data exists; it is included here as a
  reasonable default (``lists = 100``). An HNSW index
  (``USING hnsw (embedding vector_cosine_ops)``) is an alternative on newer
  pgvector; it is documented here but not emitted to keep the baseline portable.
- ``ix_chunks_source_type`` / ``ix_chunks_source_id`` — btree indexes on the
  source reference for lookups and future re-indexing / deletion by source.

Environment note
----------------
The ``vector`` and ``tsvector`` column types and the ivfflat/GIN indexes require
a live PostgreSQL with the ``vector`` extension (enabled in migration 0001).
This migration was validated **offline** via ``alembic upgrade ... --sql`` where
the environment permits; executing it for real needs a live database.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects import postgresql

from app.config import get_settings

# revision identifiers, used by Alembic.
revision: str = "0005_chunk_hybrid_search_index"
down_revision: str | None = "0004_audit_log"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


# New native ENUM for the generic chunk source reference.
index_source_type_enum = postgresql.ENUM(
    "regulation_document",
    "approved_document",
    name="index_source_type_enum",
)


def _embedding_dim() -> int:
    """Dense-embedding dimensionality for the ``vector`` column (Requirement 5.5)."""
    return get_settings().llm.embedding_dim


def upgrade() -> None:
    bind = op.get_bind()
    index_source_type_enum.create(bind, checkfirst=True)

    source_type_col = postgresql.ENUM(
        "regulation_document",
        "approved_document",
        name="index_source_type_enum",
        create_type=False,
    )

    op.create_table(
        "chunks",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("source_type", source_type_col, nullable=False),
        sa.Column("source_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("pasal", sa.String(), nullable=False),
        sa.Column("ayat", sa.String(), nullable=True),
        sa.Column("order_index", sa.Integer(), nullable=False),
        sa.Column("text", sa.String(), nullable=False),
        sa.Column("embedding", Vector(_embedding_dim()), nullable=False),
        sa.Column("text_search", postgresql.TSVECTOR(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_chunks"),
    )

    # Btree indexes on the source reference for lookup / re-index by source.
    op.create_index("ix_chunks_source_type", "chunks", ["source_type"])
    op.create_index("ix_chunks_source_id", "chunks", ["source_id"])

    # GIN index on the tsvector backing full-text / BM25 retrieval (Kebutuhan 5.5).
    op.create_index(
        "ix_chunks_text_search",
        "chunks",
        ["text_search"],
        postgresql_using="gin",
    )

    # ivfflat index on the dense embedding for approximate nearest-neighbour
    # cosine search (speeds up the dense half of the hybrid retrieval in Task
    # 6.3). ``lists = 100`` is a reasonable default for a modest corpus.
    op.create_index(
        "ix_chunks_embedding",
        "chunks",
        ["embedding"],
        postgresql_using="ivfflat",
        postgresql_with={"lists": 100},
        postgresql_ops={"embedding": "vector_cosine_ops"},
    )


def downgrade() -> None:
    op.drop_index("ix_chunks_embedding", table_name="chunks")
    op.drop_index("ix_chunks_text_search", table_name="chunks")
    op.drop_index("ix_chunks_source_id", table_name="chunks")
    op.drop_index("ix_chunks_source_type", table_name="chunks")
    op.drop_table("chunks")

    bind = op.get_bind()
    index_source_type_enum.drop(bind, checkfirst=True)
