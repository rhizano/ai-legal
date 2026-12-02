"""Create the Legal_Knowledge_API read-result cache table (Kebutuhan 3).

Creates ``mcp_read_cache`` defined in ``app.models.mcp_read_cache`` — a
persistent cache for the opt-in Legal_Knowledge_API *read* step
(``baca_isi_pasal_batch``) so that re-running "Run Analysis" reuses a previously
read Pasal instead of re-calling the Aturan.org MCP and re-spending account
credit.

The lookup key is the normalized ``(regulation_id, pasal)`` pair, UNIQUE so a
Pasal collapses onto a single row (one row per Pasal). ``payload`` is a ``JSONB``
copy of the raw successful ``PasalReadResult.data`` (norm text + identity
metadata), enough to reconstruct ``PasalReadResult(ok=True, ...)`` on a hit.
``created_at`` is the TTL anchor; freshness is computed in Python by the service.

Purely additive.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0010_mcp_read_cache"
down_revision: str | None = "0009_mcp_discovery_cache"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "mcp_read_cache",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("regulation_id", sa.String(length=6), nullable=False),
        sa.Column("pasal", sa.String(length=16), nullable=False),
        sa.Column(
            "payload",
            postgresql.JSONB(),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            postgresql.TIMESTAMP(timezone=True, precision=3),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_mcp_read_cache"),
        sa.UniqueConstraint(
            "regulation_id", "pasal", name="uq_mcp_read_cache_reg_pasal"
        ),
    )


def downgrade() -> None:
    op.drop_table("mcp_read_cache")
