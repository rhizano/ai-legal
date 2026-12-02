"""Create the append-only Audit_Log table and its immutability trigger (Task 3.1).

Creates the ``audit_log`` table defined in the design's Data Models section
(Audit_Log Entry — Kebutuhan 22) plus a database-layer immutability guard.

Table ``audit_log``:

- ``id``             UUID PK (``entry_id``; unique, ``gen_random_uuid()``).
- ``event_type``     text, not null.
- ``actor_user_id``  UUID, nullable   ─┐ flattened actor {user_id?, role?,
- ``actor_role``     user_role_enum,   │ component?}; a User action sets
                     nullable          │ actor_user_id (+ optional role), a
- ``actor_component``text, nullable   ─┘ system action sets actor_component.
- ``resource_ref``   text, not null.
- ``previous_value`` JSONB, nullable  (before snapshot; Kebutuhan 22.3).
- ``new_value``      JSONB, nullable  (after snapshot; Kebutuhan 22.3).
- ``timestamp``      TIMESTAMP(3) tz, not null, default now() (ms precision).

Reuses the existing ``user_role_enum`` type created in migration 0003 (the
column references it with ``create_type=False`` and the type is NOT dropped on
downgrade here because 0003 owns it).

Immutability (Kebutuhan 22.4, 22.5) — defence in depth:

The application layer rejects UPDATE/DELETE via SQLAlchemy event listeners
(``app.models.audit_log``). This migration adds the *database-layer* guard: a
PL/pgSQL trigger function ``audit_log_reject_mutation()`` that ``RAISE
EXCEPTION`` on any UPDATE or DELETE, wired as a BEFORE UPDATE OR DELETE trigger
``audit_log_immutable`` on the table. Any write that bypasses the ORM (direct
SQL, another service) is therefore still rejected and the row left unchanged.

Retention (Kebutuhan 22.7): entries are retained ≥2555 days. The log is
append-only (never deleted), so no purge job exists; retention is a schema
policy only and needs no DDL here.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0004_audit_log"
down_revision: str | None = "0003_review_flow"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


# PL/pgSQL function + trigger enforcing append-only at the database layer.
# RAISE EXCEPTION aborts the statement and leaves the existing row unchanged,
# returning an immutability error to the caller (Kebutuhan 22.5).
_CREATE_IMMUTABILITY_FUNCTION = """
CREATE OR REPLACE FUNCTION audit_log_reject_mutation()
RETURNS TRIGGER AS $$
BEGIN
    RAISE EXCEPTION
        'Audit_Log is append-only: % on audit_log is not permitted', TG_OP
        USING ERRCODE = 'restrict_violation';
END;
$$ LANGUAGE plpgsql;
"""

_CREATE_IMMUTABILITY_TRIGGER = """
CREATE TRIGGER audit_log_immutable
BEFORE UPDATE OR DELETE ON audit_log
FOR EACH ROW
EXECUTE FUNCTION audit_log_reject_mutation();
"""

_DROP_IMMUTABILITY_TRIGGER = (
    "DROP TRIGGER IF EXISTS audit_log_immutable ON audit_log;"
)
_DROP_IMMUTABILITY_FUNCTION = (
    "DROP FUNCTION IF EXISTS audit_log_reject_mutation();"
)


def upgrade() -> None:
    # user_role_enum already exists (created in 0003); reference it without
    # re-emitting CREATE TYPE.
    user_role = postgresql.ENUM(
        "Legal",
        "Finance",
        "Tax",
        "Compliance Officer",
        "Legal Counsel",
        "Business/Procurement",
        name="user_role_enum",
        create_type=False,
    )

    op.create_table(
        "audit_log",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("event_type", sa.String(), nullable=False),
        sa.Column("actor_user_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("actor_role", user_role, nullable=True),
        sa.Column("actor_component", sa.String(), nullable=True),
        sa.Column("resource_ref", sa.String(), nullable=False),
        sa.Column("previous_value", postgresql.JSONB(), nullable=True),
        sa.Column("new_value", postgresql.JSONB(), nullable=True),
        sa.Column(
            "timestamp",
            postgresql.TIMESTAMP(timezone=True, precision=3),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_audit_log"),
    )
    # Helpful read indexes for later KPI / audit-report queries.
    op.create_index("ix_audit_log_event_type", "audit_log", ["event_type"])
    op.create_index("ix_audit_log_resource_ref", "audit_log", ["resource_ref"])
    op.create_index("ix_audit_log_timestamp", "audit_log", ["timestamp"])
    op.create_index("ix_audit_log_actor_user_id", "audit_log", ["actor_user_id"])

    # Database-layer immutability guard (defence in depth; Kebutuhan 22.4/22.5).
    op.execute(_CREATE_IMMUTABILITY_FUNCTION)
    op.execute(_CREATE_IMMUTABILITY_TRIGGER)


def downgrade() -> None:
    # Drop the trigger before the function, and both before the table.
    op.execute(_DROP_IMMUTABILITY_TRIGGER)
    op.execute(_DROP_IMMUTABILITY_FUNCTION)

    op.drop_index("ix_audit_log_actor_user_id", table_name="audit_log")
    op.drop_index("ix_audit_log_timestamp", table_name="audit_log")
    op.drop_index("ix_audit_log_resource_ref", table_name="audit_log")
    op.drop_index("ix_audit_log_event_type", table_name="audit_log")
    op.drop_table("audit_log")
    # user_role_enum is owned by migration 0003; do not drop it here.
