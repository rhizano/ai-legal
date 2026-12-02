"""Add ``legal_article`` to ``index_source_type_enum``.

Manually uploaded Legal_Articles are chunked and indexed so the risk judge can
use them as supporting evidence (never as a Citation). ``ALTER TYPE ... ADD
VALUE`` cannot run inside a transaction block, so it runs in an autocommit block
(same approach as migration 0006).
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0019_legal_article_chunks"
down_revision: str | None = "0018_contract_approval_decision"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_SQL = "ALTER TYPE index_source_type_enum ADD VALUE IF NOT EXISTS 'legal_article'"


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql" and not op.get_context().as_sql:
        with op.get_context().autocommit_block():
            op.execute(_SQL)
    else:
        op.execute(_SQL)


def downgrade() -> None:
    # PostgreSQL cannot drop an enum value; remove the chunks that use it instead.
    op.execute("DELETE FROM chunks WHERE source_type = 'legal_article'")
