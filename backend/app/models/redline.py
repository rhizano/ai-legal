"""ORM model for Redline (Kebutuhan 15).

A proposed amendment for a Red_Flag/Yellow_Flag Clause (design.md Data Models —
Redline). ``original_text`` is the immutable original phrasing presented
side-by-side with ``proposed_text`` (Kebutuhan 15.2, 15.3). Supporting
citations, when the finding is grounded, are stored in the ``citations`` table
keyed by ``redline_id``; when there is no legal basis the Redline carries no
Citation and sets ``no_legal_basis`` (Kebutuhan 15.5). ``decision`` {none,
accepted, rejected} records the User's validation decision (Kebutuhan 18.3).
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from sqlalchemy import Boolean, ForeignKey, String
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base
from app.models.enums import REDLINE_DECISION_ENUM, RedlineDecision
from app.models.mixins import UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from app.models.citation import Citation
    from app.models.clause import Clause


class Redline(UUIDPrimaryKeyMixin, Base):
    """A proposed amendment (Redline) for a Clause."""

    __tablename__ = "redlines"

    clause_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("clauses.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    # Original phrasing is immutable (Kebutuhan 15.2).
    original_text: Mapped[str] = mapped_column(String, nullable=False)
    proposed_text: Mapped[str] = mapped_column(String, nullable=False)
    no_legal_basis: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    decision: Mapped[str] = mapped_column(
        REDLINE_DECISION_ENUM,
        nullable=False,
        default=RedlineDecision.NONE,
        server_default=RedlineDecision.NONE.value,
    )

    # -- Relationships -----------------------------------------------------
    clause: Mapped[Clause] = relationship("Clause", back_populates="redlines")
    citations: Mapped[list[Citation]] = relationship(
        "Citation",
        back_populates="redline",
    )
