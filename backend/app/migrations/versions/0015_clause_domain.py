"""Add ``clauses.domain`` (Legal / Finance / Tax) and backfill existing rows.

The review domain says which team a Clause concerns. It is derived from the
clause text by ``app.services.clause_domain.classify_domain`` (Unclassified →
Legal; tax terms → Tax; finance terms → Finance; otherwise Legal). Existing
clauses are backfilled with the same rule, so no re-analysis is needed.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0015_clause_domain"
down_revision: str | None = "0014_jenis_kuhperdata"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "clauses",
        sa.Column("domain", sa.String(length=16), nullable=False, server_default="Legal"),
    )
    if op.get_context().as_sql:
        return  # offline SQL: rows keep the "Legal" default

    from app.services.clause_domain import classify_domain

    bind = op.get_bind()
    rows = bind.execute(sa.text("SELECT id, text, clause_type::text FROM clauses")).fetchall()
    for clause_id, text, clause_type in rows:
        domain = classify_domain(text, clause_type).value
        if domain != "Legal":
            bind.execute(
                sa.text("UPDATE clauses SET domain = :d WHERE id = :i"),
                {"d": domain, "i": clause_id},
            )


def downgrade() -> None:
    op.drop_column("clauses", "domain")
