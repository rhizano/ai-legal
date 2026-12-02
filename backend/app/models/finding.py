"""ORM model for Finding (Kebutuhan 12, 13, 14, 18).

The single evaluation result for a Clause (design.md Data Models — Finding).
There is exactly one Finding per Clause; this is enforced by a UNIQUE
constraint on ``clause_id`` (Kebutuhan 12.1 — "tepat satu temuan per Clause").

Fields:

- ``risk_classification`` {Red_Flag, Yellow_Flag, Green_Flag} (Kebutuhan 13.1).
- ``no_legal_basis`` — True when no relevant regulation was found (Kebutuhan
  13.5, 14.2); such a Finding carries no Citation.
- ``evaluation_error`` — True when evaluating the Clause failed (Kebutuhan 12.4).
- ``used_chunk_refs`` — reranked chunk references used for the evaluation.
- ``precedent_refs`` — supporting Precedent ids (does not change risk).
- ``approved_pattern_match`` — consistency with an Approved_Document; never
  changes the Risk_Classification (Kebutuhan 4.6, 4.8).
- ``validation_status`` {none, accepted, rejected, needs-revision} and
  ``validation_reason`` (≤2000) / ``feedback`` (≤5000) — set only by User
  action (Kebutuhan 18.2, 18.4, 18.5).

Citations are stored in a separate ``citations`` table keyed by ``finding_id``;
Redlines relate to the Clause (and optionally a Citation), not directly here.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from sqlalchemy import ARRAY, Boolean, ForeignKey, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base
from app.models.enums import (
    FINDING_VALIDATION_STATUS_ENUM,
    RISK_CLASSIFICATION_ENUM,
    FindingValidationStatus,
)
from app.models.mixins import UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from app.models.citation import Citation
    from app.models.clause import Clause

#: Max length of Finding.validation_reason (Kebutuhan 18.4).
VALIDATION_REASON_MAX_LEN = 2000
#: Max length of Finding.feedback (Kebutuhan 18.5).
FEEDBACK_MAX_LEN = 5000


class Finding(UUIDPrimaryKeyMixin, Base):
    """The single evaluation Finding for a Clause."""

    __tablename__ = "findings"
    __table_args__ = (
        # Exactly one Finding per Clause (Kebutuhan 12.1).
        UniqueConstraint("clause_id", name="uq_findings_clause_id"),
    )

    clause_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("clauses.id", ondelete="CASCADE"),
        nullable=False,
    )
    risk_classification: Mapped[str] = mapped_column(
        RISK_CLASSIFICATION_ENUM, nullable=False
    )
    no_legal_basis: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    evaluation_error: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    used_chunk_refs: Mapped[list[str]] = mapped_column(
        ARRAY(String), nullable=False, default=list, server_default="{}"
    )
    precedent_refs: Mapped[list[uuid.UUID]] = mapped_column(
        ARRAY(PG_UUID(as_uuid=True)), nullable=False, default=list, server_default="{}"
    )
    approved_pattern_match: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )

    # -- Judge output shown to the reviewer (migration 0008) ----------------
    rationale: Mapped[str | None] = mapped_column(Text, nullable=True)
    issues: Mapped[list[str]] = mapped_column(
        ARRAY(String), nullable=False, default=list, server_default="{}"
    )

    # -- Validation (set only by User action) ------------------------------
    validation_status: Mapped[str] = mapped_column(
        FINDING_VALIDATION_STATUS_ENUM,
        nullable=False,
        default=FindingValidationStatus.NONE,
        server_default=FindingValidationStatus.NONE.value,
    )
    validation_reason: Mapped[str | None] = mapped_column(
        String(VALIDATION_REASON_MAX_LEN), nullable=True
    )
    feedback: Mapped[str | None] = mapped_column(
        String(FEEDBACK_MAX_LEN), nullable=True
    )

    # -- Relationships -----------------------------------------------------
    clause: Mapped[Clause] = relationship("Clause", back_populates="finding")
    citations: Mapped[list[Citation]] = relationship(
        "Citation",
        back_populates="finding",
        cascade="all, delete-orphan",
    )
