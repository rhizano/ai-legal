"""Track the currency of Aturan.org regulation records.

Adds ``status_note`` (why a Pasal is Diubah/Dicabut, e.g. "Diubah oleh Perpu
Nomor 2 Tahun 2022 ... (Pasal 81 angka 15)") and ``synced_at`` (last read from
the Legal_Knowledge_API) to ``regulation_documents``. Existing rows get
``synced_at = NULL`` (never verified), so they are re-read on next use.

Additive; downgrade drops both columns.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0013_regulation_currency"
down_revision: str | None = "0012_regulation_wilayah"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "regulation_documents", sa.Column("status_note", sa.String(length=512), nullable=True)
    )
    op.add_column(
        "regulation_documents",
        sa.Column("synced_at", postgresql.TIMESTAMP(timezone=True, precision=3), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("regulation_documents", "synced_at")
    op.drop_column("regulation_documents", "status_note")
