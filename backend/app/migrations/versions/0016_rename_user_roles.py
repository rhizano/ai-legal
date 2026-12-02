"""Rename user roles: Compliance Officer → Legal Officer, and the review teams
Legal / Finance / Tax → Legal Reviewer / Finance Reviewer / Tax Reviewer.

``user_role_enum`` is referenced by ``audit_log.actor_role``, ``user_roles.role``
and ``role_assignments.role``. ``RENAME VALUE`` changes the label in place, so
existing rows follow the new name without any UPDATE (the audit_log is
append-only and immutable; rows are never rewritten).
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0016_rename_user_roles"
down_revision: str | None = "0015_clause_domain"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_RENAMES = (
    ("Compliance Officer", "Legal Officer"),
    ("Legal", "Legal Reviewer"),
    ("Finance", "Finance Reviewer"),
    ("Tax", "Tax Reviewer"),
)


def upgrade() -> None:
    for old, new in _RENAMES:
        op.execute(f"ALTER TYPE user_role_enum RENAME VALUE '{old}' TO '{new}'")


def downgrade() -> None:
    for old, new in reversed(_RENAMES):
        op.execute(f"ALTER TYPE user_role_enum RENAME VALUE '{new}' TO '{old}'")
