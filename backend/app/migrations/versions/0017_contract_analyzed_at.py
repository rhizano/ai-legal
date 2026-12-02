"""Add ``contract_documents.analyzed_at`` (when the latest analysis finished).

Backfilled from the append-only audit log: the newest ``analysis.completed``
event of each contract.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0017_contract_analyzed_at"
down_revision: str | None = "0016_rename_user_roles"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "contract_documents",
        sa.Column("analyzed_at", postgresql.TIMESTAMP(timezone=True, precision=3), nullable=True),
    )
    op.execute(
        """
        UPDATE contract_documents c
        SET analyzed_at = a.last_at
        FROM (
            SELECT split_part(resource_ref, ':', 2) AS cid, max("timestamp") AS last_at
            FROM audit_log
            WHERE event_type = 'analysis.completed'
              AND resource_ref LIKE 'contract_document:%'
            GROUP BY 1
        ) a
        WHERE a.cid = c.id::text
        """
    )


def downgrade() -> None:
    op.drop_column("contract_documents", "analyzed_at")
