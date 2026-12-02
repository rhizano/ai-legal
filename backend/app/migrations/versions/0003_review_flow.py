"""Create review-flow tables (Task 2.3).

Creates the review-flow entities defined in the design's Data Models section
(Kebutuhan 8, 9, 12, 13, 14, 15, 18):

- ``contract_documents``         (Contract_Document)
- ``clauses``                    (Clause; FK -> contract_documents)
- ``findings``                   (Finding; FK -> clauses, UNIQUE clause_id)
- ``citations``                  (Citation; FK -> findings, optional FK -> redlines)
- ``redlines``                   (Redline; FK -> clauses)
- ``legal_knowledge_api_configs``(Legal_Knowledge_API Config)
- ``users`` / ``user_roles`` / ``role_assignments`` (User & Role)

Native PostgreSQL ENUM types backing the constrained fields are created once up
front and referenced with ``create_type=False`` on the columns:

- ``contract_format_enum``            {docx, pdf}
- ``parse_status_enum``               {pending, parsed, failed}
- ``review_status_enum``              {Belum Dimulai, Sedang Berjalan, Selesai}
- ``document_validation_status_enum`` {menunggu, sebagian, penuh}
- ``clause_type_enum``                {Confidentiality, Limitation of Liability,
                                       Rights and Obligations, Termination,
                                       Dispute Resolution, Unclassified}
- ``risk_classification_enum``        {Red_Flag, Yellow_Flag, Green_Flag}
- ``finding_validation_status_enum``  {none, accepted, rejected, needs-revision}
- ``citation_status_flag_enum``       {Aktif, Diubah, Dicabut}
- ``citation_source_type_enum``       {regulation_document, legal_article}
- ``redline_decision_enum``           {none, accepted, rejected}
- ``lka_auth_method_enum``            {api_key}
- ``user_role_enum``                  {Legal, Finance, Tax, Compliance Officer,
                                       Legal Counsel, Business/Procurement}

Key integrity rules enforced by DDL:

- Clause.contract_id -> contract_documents.id (ON DELETE CASCADE).
- Finding.clause_id -> clauses.id with a UNIQUE constraint — exactly one
  Finding per Clause (Kebutuhan 12.1).
- Citation.finding_id -> findings.id; Citation.redline_id -> redlines.id
  (nullable).
- Redline.clause_id -> clauses.id.
- RoleAssignment: CHECK that exactly one of contract_id / finding_id is set.

The ``redlines`` table is created before ``citations`` because
``citations.redline_id`` references it.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0003_review_flow"
down_revision: str | None = "0002_knowledge_base_core"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


# Native PG ENUM types (created/dropped explicitly; columns reference them with
# create_type=False to keep a single CREATE TYPE per enum in the DDL).
contract_format_enum = postgresql.ENUM(
    "docx", "pdf", name="contract_format_enum"
)
parse_status_enum = postgresql.ENUM(
    "pending", "parsed", "failed", name="parse_status_enum"
)
review_status_enum = postgresql.ENUM(
    "Belum Dimulai", "Sedang Berjalan", "Selesai", name="review_status_enum"
)
document_validation_status_enum = postgresql.ENUM(
    "menunggu", "sebagian", "penuh", name="document_validation_status_enum"
)
clause_type_enum = postgresql.ENUM(
    "Confidentiality",
    "Limitation of Liability",
    "Rights and Obligations",
    "Termination",
    "Dispute Resolution",
    "Unclassified",
    name="clause_type_enum",
)
risk_classification_enum = postgresql.ENUM(
    "Red_Flag", "Yellow_Flag", "Green_Flag", name="risk_classification_enum"
)
finding_validation_status_enum = postgresql.ENUM(
    "none",
    "accepted",
    "rejected",
    "needs-revision",
    name="finding_validation_status_enum",
)
citation_status_flag_enum = postgresql.ENUM(
    "Aktif", "Diubah", "Dicabut", name="citation_status_flag_enum"
)
citation_source_type_enum = postgresql.ENUM(
    "regulation_document", "legal_article", name="citation_source_type_enum"
)
redline_decision_enum = postgresql.ENUM(
    "none", "accepted", "rejected", name="redline_decision_enum"
)
lka_auth_method_enum = postgresql.ENUM(
    "api_key", name="lka_auth_method_enum"
)
user_role_enum = postgresql.ENUM(
    "Legal",
    "Finance",
    "Tax",
    "Compliance Officer",
    "Legal Counsel",
    "Business/Procurement",
    name="user_role_enum",
)

_ALL_ENUMS = (
    contract_format_enum,
    parse_status_enum,
    review_status_enum,
    document_validation_status_enum,
    clause_type_enum,
    risk_classification_enum,
    finding_validation_status_enum,
    citation_status_flag_enum,
    citation_source_type_enum,
    redline_decision_enum,
    user_role_enum,
    lka_auth_method_enum,
)


def _col_enum(name: str, *labels: str) -> postgresql.ENUM:
    """A column-side ENUM reference that does not re-emit CREATE TYPE."""
    return postgresql.ENUM(*labels, name=name, create_type=False)


def upgrade() -> None:
    bind = op.get_bind()
    for enum in _ALL_ENUMS:
        enum.create(bind, checkfirst=True)

    contract_format = _col_enum("contract_format_enum", "docx", "pdf")
    parse_status = _col_enum("parse_status_enum", "pending", "parsed", "failed")
    review_status = _col_enum(
        "review_status_enum", "Belum Dimulai", "Sedang Berjalan", "Selesai"
    )
    document_validation_status = _col_enum(
        "document_validation_status_enum", "menunggu", "sebagian", "penuh"
    )
    clause_type = _col_enum(
        "clause_type_enum",
        "Confidentiality",
        "Limitation of Liability",
        "Rights and Obligations",
        "Termination",
        "Dispute Resolution",
        "Unclassified",
    )
    risk_classification = _col_enum(
        "risk_classification_enum", "Red_Flag", "Yellow_Flag", "Green_Flag"
    )
    finding_validation_status = _col_enum(
        "finding_validation_status_enum",
        "none",
        "accepted",
        "rejected",
        "needs-revision",
    )
    citation_status_flag = _col_enum(
        "citation_status_flag_enum", "Aktif", "Diubah", "Dicabut"
    )
    citation_source_type = _col_enum(
        "citation_source_type_enum", "regulation_document", "legal_article"
    )
    redline_decision = _col_enum(
        "redline_decision_enum", "none", "accepted", "rejected"
    )
    user_role = _col_enum(
        "user_role_enum",
        "Legal",
        "Finance",
        "Tax",
        "Compliance Officer",
        "Legal Counsel",
        "Business/Procurement",
    )

    # -- Contract_Document -------------------------------------------------
    op.create_table(
        "contract_documents",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("nama_file", sa.String(), nullable=False),
        sa.Column("format", contract_format, nullable=False),
        sa.Column("file_ref", sa.String(), nullable=False),
        sa.Column(
            "parse_status",
            parse_status,
            server_default=sa.text("'pending'"),
            nullable=False,
        ),
        sa.Column(
            "low_confidence_pages",
            postgresql.ARRAY(sa.Integer()),
            server_default=sa.text("'{}'"),
            nullable=False,
        ),
        sa.Column("document_category", sa.String(), nullable=True),
        sa.Column("storage_location", sa.String(), nullable=True),
        sa.Column(
            "category_confidence",
            sa.Numeric(precision=5, scale=2),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "needs_manual_review",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column(
            "review_status",
            review_status,
            server_default=sa.text("'Belum Dimulai'"),
            nullable=False,
        ),
        sa.Column(
            "validation_status",
            document_validation_status,
            server_default=sa.text("'menunggu'"),
            nullable=False,
        ),
        sa.Column(
            "upload_timestamp",
            postgresql.TIMESTAMP(timezone=True, precision=3),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "completed_timestamp",
            postgresql.TIMESTAMP(timezone=True, precision=3),
            nullable=True,
        ),
        sa.CheckConstraint(
            "category_confidence >= 0 AND category_confidence <= 100",
            name="ck_contract_documents_category_confidence_range",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_contract_documents"),
    )

    # -- Clause ------------------------------------------------------------
    op.create_table(
        "clauses",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("contract_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("order_index", sa.Integer(), nullable=False),
        sa.Column("clause_type", clause_type, nullable=False),
        sa.Column("text", sa.String(), nullable=False),
        sa.Column("node_path", sa.String(), nullable=False),
        sa.ForeignKeyConstraint(
            ["contract_id"],
            ["contract_documents.id"],
            name="fk_clauses_contract_id_contract_documents",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_clauses"),
    )
    op.create_index("ix_clauses_contract_id", "clauses", ["contract_id"])

    # -- Redline (before citations: citations.redline_id references it) ----
    op.create_table(
        "redlines",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("clause_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("original_text", sa.String(), nullable=False),
        sa.Column("proposed_text", sa.String(), nullable=False),
        sa.Column(
            "no_legal_basis",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column(
            "decision",
            redline_decision,
            server_default=sa.text("'none'"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["clause_id"],
            ["clauses.id"],
            name="fk_redlines_clause_id_clauses",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_redlines"),
    )
    op.create_index("ix_redlines_clause_id", "redlines", ["clause_id"])

    # -- Finding (UNIQUE clause_id => exactly one Finding per Clause) ------
    op.create_table(
        "findings",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("clause_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("risk_classification", risk_classification, nullable=False),
        sa.Column(
            "no_legal_basis",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column(
            "evaluation_error",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column(
            "used_chunk_refs",
            postgresql.ARRAY(sa.String()),
            server_default=sa.text("'{}'"),
            nullable=False,
        ),
        sa.Column(
            "precedent_refs",
            postgresql.ARRAY(postgresql.UUID(as_uuid=True)),
            server_default=sa.text("'{}'"),
            nullable=False,
        ),
        sa.Column(
            "approved_pattern_match",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column(
            "validation_status",
            finding_validation_status,
            server_default=sa.text("'none'"),
            nullable=False,
        ),
        sa.Column("validation_reason", sa.String(length=2000), nullable=True),
        sa.Column("feedback", sa.String(length=5000), nullable=True),
        sa.ForeignKeyConstraint(
            ["clause_id"],
            ["clauses.id"],
            name="fk_findings_clause_id_clauses",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_findings"),
        sa.UniqueConstraint("clause_id", name="uq_findings_clause_id"),
    )

    # -- Citation ----------------------------------------------------------
    op.create_table(
        "citations",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("source_record_type", citation_source_type, nullable=False),
        sa.Column("source_record_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("jenis_peraturan", sa.String(), nullable=False),
        sa.Column("nomor", sa.String(), nullable=False),
        sa.Column("tahun", sa.Integer(), nullable=False),
        sa.Column("pasal", sa.String(), nullable=False),
        sa.Column("ayat", sa.String(), nullable=True),
        sa.Column("status_flag", citation_status_flag, nullable=True),
        sa.Column("finding_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("redline_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["finding_id"],
            ["findings.id"],
            name="fk_citations_finding_id_findings",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["redline_id"],
            ["redlines.id"],
            name="fk_citations_redline_id_redlines",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_citations"),
    )
    op.create_index(
        "ix_citations_source_record_id", "citations", ["source_record_id"]
    )
    op.create_index("ix_citations_finding_id", "citations", ["finding_id"])
    op.create_index("ix_citations_redline_id", "citations", ["redline_id"])

    # -- Legal_Knowledge_API Config ----------------------------------------
    op.create_table(
        "legal_knowledge_api_configs",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column(
            "endpoint",
            sa.String(),
            server_default=sa.text("'https://mcp.aturan.org/mcp'"),
            nullable=False,
        ),
        sa.Column(
            "auth_method",
            _col_enum("lka_auth_method_enum", "api_key"),
            server_default=sa.text("'api_key'"),
            nullable=False,
        ),
        sa.Column("api_key", sa.String(), nullable=False),
        sa.Column(
            "rate_limit_per_sec",
            sa.Numeric(precision=6, scale=3),
            server_default=sa.text("1.0"),
            nullable=False,
        ),
        sa.Column(
            "timeout_seconds",
            sa.Integer(),
            server_default=sa.text("30"),
            nullable=False,
        ),
        sa.Column(
            "max_retries",
            sa.Integer(),
            server_default=sa.text("3"),
            nullable=False,
        ),
        sa.Column(
            "batch_max_items",
            sa.Integer(),
            server_default=sa.text("20"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "rate_limit_per_sec > 0 AND rate_limit_per_sec <= 1",
            name="ck_lka_config_rate_limit_range",
        ),
        sa.CheckConstraint(
            "timeout_seconds > 0 AND timeout_seconds <= 30",
            name="ck_lka_config_timeout_range",
        ),
        sa.CheckConstraint(
            "max_retries >= 0 AND max_retries <= 3",
            name="ck_lka_config_max_retries_range",
        ),
        sa.CheckConstraint(
            "batch_max_items > 0 AND batch_max_items <= 20",
            name="ck_lka_config_batch_max_items_range",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_legal_knowledge_api_configs"),
    )

    # -- User & Role -------------------------------------------------------
    op.create_table(
        "users",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("auth_identity", sa.String(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_users"),
        sa.UniqueConstraint("auth_identity", name="uq_users_auth_identity"),
    )

    op.create_table(
        "user_roles",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("role", user_role, nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="fk_user_roles_user_id_users",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_user_roles"),
        sa.UniqueConstraint("user_id", "role", name="uq_user_roles_user_role"),
    )
    op.create_index("ix_user_roles_user_id", "user_roles", ["user_id"])

    op.create_table(
        "role_assignments",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("role", user_role, nullable=False),
        sa.Column("contract_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("finding_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.CheckConstraint(
            "(contract_id IS NOT NULL)::int + (finding_id IS NOT NULL)::int = 1",
            name="ck_role_assignments_exactly_one_scope",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="fk_role_assignments_user_id_users",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["contract_id"],
            ["contract_documents.id"],
            name="fk_role_assignments_contract_id_contract_documents",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["finding_id"],
            ["findings.id"],
            name="fk_role_assignments_finding_id_findings",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_role_assignments"),
    )
    op.create_index("ix_role_assignments_user_id", "role_assignments", ["user_id"])
    op.create_index(
        "ix_role_assignments_contract_id", "role_assignments", ["contract_id"]
    )
    op.create_index(
        "ix_role_assignments_finding_id", "role_assignments", ["finding_id"]
    )


def downgrade() -> None:
    # Drop tables in reverse dependency order.
    op.drop_table("role_assignments")
    op.drop_table("user_roles")
    op.drop_table("users")
    op.drop_table("legal_knowledge_api_configs")
    op.drop_table("citations")
    op.drop_table("findings")
    op.drop_table("redlines")
    op.drop_table("clauses")
    op.drop_table("contract_documents")

    bind = op.get_bind()
    for enum in reversed(_ALL_ENUMS):
        enum.drop(bind, checkfirst=True)
