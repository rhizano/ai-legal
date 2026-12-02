"""Create the per-call LLM token usage table (Dashboard token totals).

Creates ``llm_token_usage`` defined in ``app.models.llm_token_usage``: one row
per successful cloud LLM / embedding call with the provider-reported input and
output token counts. The Dashboard sums these rows.

Purely additive.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0011_llm_token_usage"
down_revision: str | None = "0010_mcp_read_cache"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "llm_token_usage",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("provider", sa.String(length=32), nullable=False),
        sa.Column("model", sa.String(length=128), nullable=False),
        sa.Column("operation", sa.String(length=32), nullable=False),
        sa.Column("input_tokens", sa.Integer(), server_default="0", nullable=False),
        sa.Column("output_tokens", sa.Integer(), server_default="0", nullable=False),
        sa.Column(
            "created_at",
            postgresql.TIMESTAMP(timezone=True, precision=3),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_llm_token_usage"),
        sa.CheckConstraint(
            "input_tokens >= 0 AND output_tokens >= 0",
            name="ck_llm_token_usage_non_negative",
        ),
    )
    op.create_index("ix_llm_token_usage_created_at", "llm_token_usage", ["created_at"])


def downgrade() -> None:
    op.drop_index("ix_llm_token_usage_created_at", table_name="llm_token_usage")
    op.drop_table("llm_token_usage")
