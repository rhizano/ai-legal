"""Create the Legal_Knowledge_API discovery-result cache table (Kebutuhan 3).

Creates ``mcp_discovery_cache`` defined in ``app.models.mcp_discovery_cache`` —
a persistent cache for the opt-in Legal_Knowledge_API *discovery* step so that
re-running "Run Analysis" on the same Clause (or a Clause with identical text /
type / keywords) reuses the previously discovered candidates instead of
re-calling the Aturan.org MCP and re-spending account credit.

The lookup key ``query_hash`` is a sha256 hex of the normalised discovery query
(``ClauseContext.build_query()``) and is UNIQUE, so an identical query collapses
onto a single row. ``candidates`` is a ``JSONB`` array of serialized discovery
candidates (``title``, ``doc_type``, ``canonical_id``, ``pasal``, ``metadata``).

Purely additive.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0009_mcp_discovery_cache"
down_revision: str | None = "0008_finding_rationale_issues"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "mcp_discovery_cache",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("query_hash", sa.String(length=64), nullable=False),
        sa.Column(
            "candidates",
            postgresql.JSONB(),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("tool", sa.String(), nullable=False),
        sa.Column(
            "endpoint", sa.String(), server_default="", nullable=False
        ),
        sa.Column(
            "created_at",
            postgresql.TIMESTAMP(timezone=True, precision=3),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_mcp_discovery_cache"),
    )
    op.create_index(
        "ix_mcp_discovery_cache_query_hash",
        "mcp_discovery_cache",
        ["query_hash"],
        unique=True,
    )


def downgrade() -> None:
    op.drop_index(
        "ix_mcp_discovery_cache_query_hash", table_name="mcp_discovery_cache"
    )
    op.drop_table("mcp_discovery_cache")
