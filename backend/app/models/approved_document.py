"""ORM model for Approved_Document (Kebutuhan 4).

A previously finalised/approved Contract_Document stored in the Knowledge_Base
as an accepted-pattern reference (design.md Data Models — Approved_Document).

``index_type`` is a constant discriminator (``"approved_pattern"``) that marks
these records as distinct from Regulation_Document entries in the
Hybrid_Search_Index (Kebutuhan 4.4). It is modelled as a non-null column with a
fixed default and a CHECK constraint so the value cannot drift; the constant is
exposed as :data:`APPROVED_PATTERN_INDEX_TYPE`.

``pihak`` (parties) is optional — stored only when available (Kebutuhan 4.1).
"""

from __future__ import annotations

import datetime

from sqlalchemy import ARRAY, CheckConstraint, Date, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.models.mixins import MetadataCompletenessMixin, UUIDPrimaryKeyMixin

#: Fixed value of Approved_Document.index_type (design Data Models).
APPROVED_PATTERN_INDEX_TYPE = "approved_pattern"


class ApprovedDocument(UUIDPrimaryKeyMixin, MetadataCompletenessMixin, Base):
    """An Approved_Document (accepted-pattern reference) in the Knowledge_Base."""

    __tablename__ = "approved_documents"
    __table_args__ = (
        CheckConstraint(
            f"index_type = '{APPROVED_PATTERN_INDEX_TYPE}'",
            name="ck_approved_documents_index_type",
        ),
    )

    judul: Mapped[str] = mapped_column(String, nullable=False)
    document_category: Mapped[str] = mapped_column(String, nullable=False)
    tanggal_approval: Mapped[datetime.date] = mapped_column(Date, nullable=False)
    # Optional: parties are recorded only when available (Kebutuhan 4.1).
    pihak: Mapped[list[str] | None] = mapped_column(ARRAY(String), nullable=True)
    index_type: Mapped[str] = mapped_column(
        String,
        nullable=False,
        default=APPROVED_PATTERN_INDEX_TYPE,
        server_default=APPROVED_PATTERN_INDEX_TYPE,
    )
