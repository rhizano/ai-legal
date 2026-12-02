"""Add ``KUHPerdata`` to ``jenis_peraturan_enum``.

The Kitab Undang-Undang Hukum Perdata (Burgerlijk Wetboek, Staatsblad 1847
Nomor 23) is the main source for general contract law (e.g. Pasal 1266, 1320,
1338). When Aturan.org returns its Pasal, they could not be stored because the
type was not in the vocabulary, so they never became evidence or Citations.

``ALTER TYPE ... ADD VALUE`` cannot run inside a transaction block, so online
mode uses an autocommit block (same approach as migration 0007). PostgreSQL
cannot drop enum values, so ``downgrade`` is a no-op.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0014_jenis_kuhperdata"
down_revision: str | None = "0013_regulation_currency"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_STATEMENT = "ALTER TYPE jenis_peraturan_enum ADD VALUE IF NOT EXISTS 'KUHPerdata'"


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql" and not op.get_context().as_sql:
        with op.get_context().autocommit_block():
            op.execute(_STATEMENT)
    else:
        op.execute(_STATEMENT)


def downgrade() -> None:
    # PostgreSQL has no ALTER TYPE ... DROP VALUE; leave the value in place.
    pass
