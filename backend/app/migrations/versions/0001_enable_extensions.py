"""Baseline migration: enable required PostgreSQL extensions.

Enables the extensions the Hybrid_Search_Index depends on (design.md Tech
Stack; Requirement 5.5 — chunks are indexed with both a dense-embedding and a
BM25 sparse-keyword representation):

- ``vector`` (pgvector): dense-embedding storage and similarity search.
- ``pg_trgm``: trigram operators/indexes backing full-text / BM25-style
  keyword matching over Knowledge_Base content.

No domain tables are created here; ORM models and their tables arrive in Task
2.2 / 2.3. ``CREATE EXTENSION IF NOT EXISTS`` keeps the upgrade idempotent so
re-running against a database that already has the extensions is a no-op.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0001_enable_extensions"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector;")
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm;")


def downgrade() -> None:
    # Drop in reverse order. Guarded with IF EXISTS so downgrade is safe even
    # if an extension was never installed. Only objects created by this
    # migration are removed.
    op.execute("DROP EXTENSION IF EXISTS pg_trgm;")
    op.execute("DROP EXTENSION IF EXISTS vector;")
