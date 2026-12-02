"""Create the reusable clause library ``standard_clauses`` table (Task 10.2).

Creates the ``standard_clauses`` table defined in
``app.models.standard_clause`` — a reusable clause library entry stored in the
Knowledge_Base when an authenticated User saves a standard/template clause
(design.md §12; Kebutuhan 6.4). Each row carries the clause title, its category
(``clause_type`` — a repository-search filter dimension, Kebutuhan 6.2), the
clause text (the content forwarded to the Indexer so it is retrievable on
subsequent searches, Kebutuhan 6.4), an optional topic, and an optional author
id.

Enum extension
--------------
The Indexer keys each Hybrid_Search_Index chunk by a native
``index_source_type_enum`` discriminator (migration 0005). Indexing a standard
clause so repository search recognises it as a ``standard_clause`` result
(Kebutuhan 6.1) requires a new enum value ``standard_clause``. This migration
adds it with ``ALTER TYPE ... ADD VALUE`` (idempotent via ``IF NOT EXISTS``),
keeping the discriminator consistent with
``IndexSourceType.STANDARD_CLAUSE`` and the ``SOURCE_STANDARD_CLAUSE`` label the
search service (Task 10.1) already uses.

Note: ``ALTER TYPE ... ADD VALUE`` cannot run inside a transaction block on
PostgreSQL. In *online* mode this migration therefore commits the current
transaction and issues the ALTER on an autocommit connection before creating
the table. In *offline* (``--sql``) mode Alembic wraps the script in a single
``BEGIN; ... COMMIT;`` (it cannot open an autocommit block when emitting static
SQL), so a DBA applying the generated SQL must run the
``ALTER TYPE ... ADD VALUE`` statement **outside** that surrounding transaction
(e.g. on its own). ``IF NOT EXISTS`` makes re-application safe either way.

Environment note
----------------
PostgreSQL is not available in this environment, so this migration was validated
**offline** via ``alembic upgrade <prev>:0006_standard_clause_library --sql``
(``<prev>`` = ``0005_chunk_hybrid_search_index``); executing it for real needs a
live database with the ``index_source_type_enum`` type from migration 0005.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0006_standard_clause_library"
down_revision: str | None = "0005_chunk_hybrid_search_index"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: New value added to the existing ``index_source_type_enum`` (migration 0005)
#: so a standard-clause chunk is distinguishable in the Hybrid_Search_Index and
#: identified as a ``standard_clause`` result by repository search (Kebutuhan 6.1).
_NEW_ENUM_VALUE = "standard_clause"
_ENUM_NAME = "index_source_type_enum"


def upgrade() -> None:
    bind = op.get_bind()

    # Extend the native enum used by the chunks.source_type discriminator.
    # ALTER TYPE ... ADD VALUE cannot execute inside a transaction block, so in
    # online mode commit the current transaction and run the ALTER with an
    # autocommit connection. In offline mode emit the statement directly.
    if bind.dialect.name == "postgresql" and not op.get_context().as_sql:
        with op.get_context().autocommit_block():
            op.execute(
                f"ALTER TYPE {_ENUM_NAME} ADD VALUE IF NOT EXISTS '{_NEW_ENUM_VALUE}'"
            )
    else:
        op.execute(
            f"ALTER TYPE {_ENUM_NAME} ADD VALUE IF NOT EXISTS '{_NEW_ENUM_VALUE}'"
        )

    op.create_table(
        "standard_clauses",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("judul", sa.String(), nullable=False),
        sa.Column("clause_type", sa.String(), nullable=False),
        sa.Column("text", sa.String(), nullable=False),
        sa.Column("topik", sa.String(), nullable=True),
        sa.Column("created_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_standard_clauses"),
    )
    op.create_index(
        "ix_standard_clauses_clause_type", "standard_clauses", ["clause_type"]
    )


def downgrade() -> None:
    op.drop_index(
        "ix_standard_clauses_clause_type", table_name="standard_clauses"
    )
    op.drop_table("standard_clauses")
    # Note: PostgreSQL has no supported way to remove a single enum value, so
    # the ``standard_clause`` value added to ``index_source_type_enum`` is left
    # in place on downgrade. It is harmless and re-added idempotently on a
    # subsequent upgrade.
