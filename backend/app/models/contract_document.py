"""ORM model for Contract_Document (Kebutuhan 8, 9, 10, 16, 20).

The uploaded contract under review. Field set follows the Data Models section
of design.md:

- Identity / file: ``nama_file``, ``format`` {docx, pdf}, ``file_ref``.
- Parsing: ``parse_status`` {pending, parsed, failed}, ``low_confidence_pages``.
- Classification: ``document_category``, ``storage_location``,
  ``category_confidence`` (0–100), ``needs_manual_review`` (True when
  confidence < 70%).
- Review lifecycle: ``review_status`` {Belum Dimulai, Sedang Berjalan, Selesai},
  ``validation_status`` {menunggu, sebagian, penuh}.
- Turnaround timestamps (millisecond precision): ``upload_timestamp`` and the
  optional ``completed_timestamp``.
"""

from __future__ import annotations

import datetime
from typing import TYPE_CHECKING

from sqlalchemy import ARRAY, CheckConstraint, Integer, Numeric, String
from sqlalchemy import func as sa_func
from sqlalchemy.dialects.postgresql import TIMESTAMP
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base
from app.models.enums import (
    CONTRACT_FORMAT_ENUM,
    DOCUMENT_VALIDATION_STATUS_ENUM,
    PARSE_STATUS_ENUM,
    REVIEW_STATUS_ENUM,
    DocumentValidationStatus,
    ParseStatus,
    ReviewStatus,
)
from app.models.mixins import UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from app.models.clause import Clause


class ContractDocument(UUIDPrimaryKeyMixin, Base):
    """A Contract_Document submitted for review."""

    __tablename__ = "contract_documents"
    __table_args__ = (
        # category_confidence is a percentage score (Kebutuhan 10.3).
        CheckConstraint(
            "category_confidence >= 0 AND category_confidence <= 100",
            name="ck_contract_documents_category_confidence_range",
        ),
    )

    # -- Identity / file ---------------------------------------------------
    nama_file: Mapped[str] = mapped_column(String, nullable=False)
    format: Mapped[str] = mapped_column(CONTRACT_FORMAT_ENUM, nullable=False)
    file_ref: Mapped[str] = mapped_column(String, nullable=False)

    # -- Parsing -----------------------------------------------------------
    parse_status: Mapped[str] = mapped_column(
        PARSE_STATUS_ENUM,
        nullable=False,
        default=ParseStatus.PENDING,
        server_default=ParseStatus.PENDING.value,
    )
    low_confidence_pages: Mapped[list[int]] = mapped_column(
        ARRAY(Integer), nullable=False, default=list, server_default="{}"
    )

    # -- Classification ----------------------------------------------------
    # document_category is null until recommended/accepted, or when flagged for
    # manual review (Kebutuhan 10.4).
    document_category: Mapped[str | None] = mapped_column(String, nullable=True)
    storage_location: Mapped[str | None] = mapped_column(String, nullable=True)
    category_confidence: Mapped[float] = mapped_column(
        Numeric(5, 2), nullable=False, default=0, server_default="0"
    )
    needs_manual_review: Mapped[bool] = mapped_column(
        nullable=False, default=False, server_default="false"
    )

    # -- Review / validation lifecycle -------------------------------------
    review_status: Mapped[str] = mapped_column(
        REVIEW_STATUS_ENUM,
        nullable=False,
        default=ReviewStatus.BELUM_DIMULAI,
        server_default=ReviewStatus.BELUM_DIMULAI.value,
    )
    validation_status: Mapped[str] = mapped_column(
        DOCUMENT_VALIDATION_STATUS_ENUM,
        nullable=False,
        default=DocumentValidationStatus.MENUNGGU,
        server_default=DocumentValidationStatus.MENUNGGU.value,
    )

    # -- Turnaround timestamps (millisecond precision) ---------------------
    upload_timestamp: Mapped[datetime.datetime] = mapped_column(
        TIMESTAMP(timezone=True, precision=3),
        nullable=False,
        server_default=sa_func.now(),
    )
    completed_timestamp: Mapped[datetime.datetime | None] = mapped_column(
        TIMESTAMP(timezone=True, precision=3), nullable=True
    )
    # Final approver decision (`disetujui` / `ditolak`) and, for a rejection,
    # the reason the approver gave. Null until the document is decided.
    approval_decision: Mapped[str | None] = mapped_column(String(20), nullable=True)
    approval_reason: Mapped[str | None] = mapped_column(String(2000), nullable=True)
    # When the latest analysis run finished (UTC; shown as "Analysed At" in GMT+7).
    analyzed_at: Mapped[datetime.datetime | None] = mapped_column(
        TIMESTAMP(timezone=True, precision=3), nullable=True
    )

    # -- Relationships -----------------------------------------------------
    clauses: Mapped[list[Clause]] = relationship(
        "Clause",
        back_populates="contract",
        cascade="all, delete-orphan",
        order_by="Clause.order_index",
    )
