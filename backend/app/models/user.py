"""ORM models for User & Role (Kebutuhan 18, 21).

Models the User & Role shape from design.md Data Models:
``{id, auth_identity, roles: subset of [...], assignments: {contract_id|finding_id -> role}}``.

Relational design:

- :class:`User` — one row per user; ``auth_identity`` is the unique external
  identity (e.g. SSO subject / username).
- :class:`UserRoleAssignment` — the set of roles a User holds (the ``roles``
  subset). Modelled as its own table (one row per (user, role)) with a UNIQUE
  on the pair so a role is held at most once per user. Roles themselves are a
  fixed enum (:class:`app.models.enums.UserRole`), so no separate ``roles``
  lookup table is needed.
- :class:`RoleAssignment` — a scoped assignment of a role to a specific
  resource: either a Contract_Document or a Finding (the ``assignments``
  mapping). Exactly one of ``contract_id`` / ``finding_id`` is set, enforced by
  a CHECK constraint.
"""

from __future__ import annotations

import uuid

from sqlalchemy import CheckConstraint, ForeignKey, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base
from app.models.enums import USER_ROLE_ENUM
from app.models.mixins import UUIDPrimaryKeyMixin


class User(UUIDPrimaryKeyMixin, Base):
    """An authenticated User of the system."""

    __tablename__ = "users"
    __table_args__ = (
        UniqueConstraint("auth_identity", name="uq_users_auth_identity"),
    )

    # External authentication identity (SSO subject / username).
    auth_identity: Mapped[str] = mapped_column(String, nullable=False)

    role_memberships: Mapped[list[UserRoleAssignment]] = relationship(
        "UserRoleAssignment",
        back_populates="user",
        cascade="all, delete-orphan",
    )
    scoped_assignments: Mapped[list[RoleAssignment]] = relationship(
        "RoleAssignment",
        back_populates="user",
        cascade="all, delete-orphan",
    )


class UserRoleAssignment(UUIDPrimaryKeyMixin, Base):
    """A single role held by a User (the ``roles`` subset)."""

    __tablename__ = "user_roles"
    __table_args__ = (
        UniqueConstraint("user_id", "role", name="uq_user_roles_user_role"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    role: Mapped[str] = mapped_column(USER_ROLE_ENUM, nullable=False)

    user: Mapped[User] = relationship("User", back_populates="role_memberships")


class RoleAssignment(UUIDPrimaryKeyMixin, Base):
    """A role assigned to a User scoped to one Contract_Document or Finding.

    Exactly one of ``contract_id`` / ``finding_id`` is populated (CHECK
    constraint). This realises the ``assignments: {contract_id|finding_id ->
    role}`` mapping.
    """

    __tablename__ = "role_assignments"
    __table_args__ = (
        CheckConstraint(
            "(contract_id IS NOT NULL)::int + (finding_id IS NOT NULL)::int = 1",
            name="ck_role_assignments_exactly_one_scope",
        ),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    role: Mapped[str] = mapped_column(USER_ROLE_ENUM, nullable=False)
    contract_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("contract_documents.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    finding_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("findings.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )

    user: Mapped[User] = relationship("User", back_populates="scoped_assignments")
