"""Persist the risk judge's rationale and issues on each Finding.

The judge returns a short rationale and a list of concrete issues + suggestions
for every Clause, but they were discarded, so the review screen could show only
the flag colour. This adds two nullable/defaulted columns to ``findings``:

- ``rationale`` — the judge's 1–3 sentence assessment (Indonesian).
- ``issues``    — the material issues found, each with its suggestion.

Purely additive; existing rows get ``NULL`` / ``{}``.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0008_finding_rationale_issues"
down_revision: str | None = "0007_extend_jenis_peraturan"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("findings", sa.Column("rationale", sa.Text(), nullable=True))
    op.add_column(
        "findings",
        sa.Column(
            "issues",
            postgresql.ARRAY(sa.String()),
            nullable=False,
            server_default="{}",
        ),
    )


def downgrade() -> None:
    op.drop_column("findings", "issues")
    op.drop_column("findings", "rationale")
