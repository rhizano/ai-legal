"""Extend ``jenis_peraturan_enum`` with more Indonesian regulation types.

Migration 0002 limited ``regulation_documents.jenis_peraturan`` to
{UU, PP, Permen, Perda}. Aturan.org MCP also returns Perppu, Perpres, Keppres,
Peraturan OJK, and Peraturan Bank Indonesia, all of which are commonly relevant
to commercial contracts. Pasal from those regulations could not be stored, so
they never became evidence or Citations. This migration adds:

- ``Perppu``  — Peraturan Pemerintah Pengganti Undang-Undang
- ``Perpres`` — Peraturan Presiden
- ``Keppres`` — Keputusan Presiden
- ``POJK``    — Peraturan Otoritas Jasa Keuangan
- ``PBI``     — Peraturan Bank Indonesia

``ALTER TYPE ... ADD VALUE`` cannot run inside a transaction block, so online
mode uses an autocommit block (same approach as migration 0006). PostgreSQL
cannot drop enum values, so ``downgrade`` is a no-op.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0007_extend_jenis_peraturan"
down_revision: str | None = "0006_standard_clause_library"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_ENUM_NAME = "jenis_peraturan_enum"
_NEW_VALUES = ("Perppu", "Perpres", "Keppres", "POJK", "PBI")


def upgrade() -> None:
    statements = [
        f"ALTER TYPE {_ENUM_NAME} ADD VALUE IF NOT EXISTS '{value}'"
        for value in _NEW_VALUES
    ]
    bind = op.get_bind()
    if bind.dialect.name == "postgresql" and not op.get_context().as_sql:
        with op.get_context().autocommit_block():
            for statement in statements:
                op.execute(statement)
    else:
        for statement in statements:
            op.execute(statement)


def downgrade() -> None:
    # PostgreSQL has no ALTER TYPE ... DROP VALUE; removing values would require
    # recreating the type. Leave the extended enum in place.
    pass
