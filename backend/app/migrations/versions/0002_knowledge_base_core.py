"""Create core Knowledge_Base tables (Task 2.2).

Creates the metadata tables for the core Knowledge_Base entities defined in the
design's Data Models section:

- ``regulation_documents`` (Regulation_Document — Kebutuhan 1, 2, 3)
- ``legal_articles``       (Legal_Article — Kebutuhan 1, 3)
- ``precedents``           (Precedent — Kebutuhan 7)
- ``approved_documents``   (Approved_Document — Kebutuhan 4)
- ``document_categories``  (Document_Category / Taxonomy — Kebutuhan 10)

Three native PostgreSQL ENUM types back the constrained fields:

- ``jenis_peraturan_enum``   {UU, PP, Permen, Perda}
- ``regulation_status_enum`` {Aktif, Diubah, Dicabut}
- ``record_source_enum``     {manual, legal_knowledge_api}

The status enum is created explicitly with exactly {Aktif, Diubah, Dicabut}
(Kebutuhan 2.2). Enum types are created once up front and referenced with
``create_type=False`` on columns so the type is not emitted more than once (it
is shared between ``regulation_documents`` and ``legal_articles``).

This migration intentionally covers only document-metadata tables. The pgvector
embedding columns for the Hybrid_Search_Index are out of scope here and arrive
in Task 6; no ``vector`` columns are defined.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0002_knowledge_base_core"
down_revision: str | None = "0001_enable_extensions"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


# Native PG ENUM types. ``create_type=False`` on the per-column references keeps
# a single CREATE TYPE in the DDL; the types are created/dropped explicitly.
jenis_peraturan_enum = postgresql.ENUM(
    "UU", "PP", "Permen", "Perda", name="jenis_peraturan_enum"
)
regulation_status_enum = postgresql.ENUM(
    "Aktif", "Diubah", "Dicabut", name="regulation_status_enum"
)
record_source_enum = postgresql.ENUM(
    "manual", "legal_knowledge_api", name="record_source_enum"
)


def upgrade() -> None:
    bind = op.get_bind()
    jenis_peraturan_enum.create(bind, checkfirst=True)
    regulation_status_enum.create(bind, checkfirst=True)
    record_source_enum.create(bind, checkfirst=True)

    status_col_enum = postgresql.ENUM(
        "Aktif", "Diubah", "Dicabut", name="regulation_status_enum", create_type=False
    )
    source_col_enum = postgresql.ENUM(
        "manual", "legal_knowledge_api", name="record_source_enum", create_type=False
    )
    jenis_col_enum = postgresql.ENUM(
        "UU", "PP", "Permen", "Perda", name="jenis_peraturan_enum", create_type=False
    )

    op.create_table(
        "regulation_documents",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("jenis_peraturan", jenis_col_enum, nullable=False),
        sa.Column("nomor", sa.String(), nullable=False),
        sa.Column("tahun", sa.Integer(), nullable=False),
        sa.Column("judul", sa.String(), nullable=False),
        sa.Column("status", status_col_enum, nullable=False),
        sa.Column("tanggal_berlaku", sa.Date(), nullable=False),
        sa.Column("bab", sa.String(), nullable=True),
        sa.Column("pasal", sa.String(), nullable=True),
        sa.Column("ayat", sa.String(), nullable=True),
        sa.Column("canonical_id", sa.String(), nullable=True),
        sa.Column("source", source_col_enum, nullable=False),
        sa.Column(
            "metadata_incomplete",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column(
            "missing_fields",
            postgresql.ARRAY(sa.String()),
            server_default=sa.text("'{}'"),
            nullable=False,
        ),
        sa.Column("file_ref", sa.String(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_regulation_documents"),
    )

    op.create_table(
        "legal_articles",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("judul", sa.String(), nullable=False),
        sa.Column("sumber", sa.String(), nullable=False),
        sa.Column("tahun", sa.Integer(), nullable=True),
        sa.Column("status", status_col_enum, nullable=True),
        sa.Column("canonical_id", sa.String(), nullable=True),
        sa.Column("source", source_col_enum, nullable=False),
        sa.Column(
            "metadata_incomplete",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column(
            "missing_fields",
            postgresql.ARRAY(sa.String()),
            server_default=sa.text("'{}'"),
            nullable=False,
        ),
        sa.Column("file_ref", sa.String(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_legal_articles"),
    )

    op.create_table(
        "precedents",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("judul", sa.String(), nullable=False),
        sa.Column("tanggal", sa.Date(), nullable=False),
        sa.Column(
            "pihak",
            postgresql.ARRAY(sa.String()),
            server_default=sa.text("'{}'"),
            nullable=False,
        ),
        sa.Column("kategori", sa.String(), nullable=False),
        sa.Column(
            "metadata_incomplete",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column(
            "missing_fields",
            postgresql.ARRAY(sa.String()),
            server_default=sa.text("'{}'"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_precedents"),
    )

    op.create_table(
        "approved_documents",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("judul", sa.String(), nullable=False),
        sa.Column("document_category", sa.String(), nullable=False),
        sa.Column("tanggal_approval", sa.Date(), nullable=False),
        sa.Column("pihak", postgresql.ARRAY(sa.String()), nullable=True),
        sa.Column(
            "index_type",
            sa.String(),
            server_default=sa.text("'approved_pattern'"),
            nullable=False,
        ),
        sa.Column(
            "metadata_incomplete",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column(
            "missing_fields",
            postgresql.ARRAY(sa.String()),
            server_default=sa.text("'{}'"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "index_type = 'approved_pattern'",
            name="ck_approved_documents_index_type",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_approved_documents"),
    )

    op.create_table(
        "document_categories",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("storage_location_mapping", sa.String(), nullable=False),
        sa.Column(
            "editable",
            sa.Boolean(),
            server_default=sa.text("true"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_document_categories"),
        sa.UniqueConstraint("name", name="uq_document_categories_name"),
    )


def downgrade() -> None:
    op.drop_table("document_categories")
    op.drop_table("approved_documents")
    op.drop_table("precedents")
    op.drop_table("legal_articles")
    op.drop_table("regulation_documents")

    bind = op.get_bind()
    record_source_enum.drop(bind, checkfirst=True)
    regulation_status_enum.drop(bind, checkfirst=True)
    jenis_peraturan_enum.drop(bind, checkfirst=True)
