"""ORM model for Clause (Kebutuhan 9, 11, 12, 13).

A single segmented clause of a Contract_Document (design.md Data Models —
Clause). Each Clause belongs to exactly one Contract_Document, keeps its
sequential ``order_index``, carries exactly one ``clause_type`` classification
(Kebutuhan 9.3), and records the hierarchical ``node_path`` it was segmented
from.

A Clause has at most one Finding (enforced as a UNIQUE on Finding.clause_id —
"tepat satu Finding per Clause", Kebutuhan 12.1) and zero or more Redlines.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from sqlalchemy import ForeignKey, Integer, String
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base
from app.models.enums import CLAUSE_TYPE_ENUM
from app.models.mixins import UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from app.models.contract_document import ContractDocument
    from app.models.finding import Finding
    from app.models.redline import Redline


class Clause(UUIDPrimaryKeyMixin, Base):
    """A segmented, classified Clause of a Contract_Document."""

    __tablename__ = "clauses"

    contract_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("contract_documents.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    order_index: Mapped[int] = mapped_column(Integer, nullable=False)
    clause_type: Mapped[str] = mapped_column(CLAUSE_TYPE_ENUM, nullable=False)
    # Review domain (Legal / Finance / Tax), set at segmentation from the text
    # (app.services.clause_domain). A label only (migration 0015).
    domain: Mapped[str] = mapped_column(
        String(16), nullable=False, default="Legal", server_default="Legal"
    )
    text: Mapped[str] = mapped_column(String, nullable=False)
    node_path: Mapped[str] = mapped_column(String, nullable=False)

    # -- Relationships -----------------------------------------------------
    contract: Mapped[ContractDocument] = relationship(
        "ContractDocument", back_populates="clauses"
    )
    # Exactly one Finding per Clause (uselist=False; UNIQUE on Finding.clause_id).
    finding: Mapped[Finding | None] = relationship(
        "Finding",
        back_populates="clause",
        uselist=False,
        cascade="all, delete-orphan",
    )
    redlines: Mapped[list[Redline]] = relationship(
        "Redline",
        back_populates="clause",
        cascade="all, delete-orphan",
    )
