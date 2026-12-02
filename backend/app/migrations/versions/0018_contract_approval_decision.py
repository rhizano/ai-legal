"""Add ``contract_documents.approval_decision`` / ``approval_reason``.

The approver's final decision (``disetujui`` or ``ditolak``) and, for a rejection,
the reason. Documents completed before this migration were all approved
(``Selesai`` was only reachable through approval), so they are backfilled as
``disetujui``.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0018_contract_approval_decision"
down_revision: str | None = "0017_contract_analyzed_at"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("contract_documents", sa.Column("approval_decision", sa.String(20), nullable=True))
    op.add_column("contract_documents", sa.Column("approval_reason", sa.String(2000), nullable=True))
    op.execute(
        "UPDATE contract_documents SET approval_decision = 'disetujui' "
        "WHERE review_status = 'Selesai'"
    )


def downgrade() -> None:
    op.drop_column("contract_documents", "approval_reason")
    op.drop_column("contract_documents", "approval_decision")
