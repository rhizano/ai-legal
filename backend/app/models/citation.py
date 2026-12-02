"""ORM model for Citation (Kebutuhan 14, 19).

A legal citation attached to a Finding (and optionally to a Redline). Every
Citation grounds to a record that genuinely exists in the Knowledge_Base — a
Regulation_Document or a Legal_Article (Kebutuhan 14.3).

Because that underlying record may live in either of two tables, the reference
is modelled as a polymorphic pair:

- ``source_record_type`` {regulation_document, legal_article}
- ``source_record_id`` — the id within that table.

A single nullable-FK-per-table approach was considered; the pair is preferred
here because it keeps "exactly one source" unambiguous and extends cleanly if
more grounding sources are added. The application layer is responsible for
resolving the pair to the concrete record (guardrail enforcement, Kebutuhan
14.3). The denormalised citation fields (``jenis_peraturan``, ``nomor``,
``tahun``, ``pasal``, ``ayat``) capture the exact reference as presented
(Kebutuhan 14.1); ``status_flag`` marks a Diubah/Dicabut source (Kebutuhan 14.5).

``finding_id`` links the Citation to its Finding. ``redline_id`` optionally
links the same citation shape to a Redline's supporting citations (Kebutuhan
15.4).
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from sqlalchemy import ForeignKey, Integer, String
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base
from app.models.enums import (
    CITATION_SOURCE_TYPE_ENUM,
    CITATION_STATUS_FLAG_ENUM,
)
from app.models.mixins import UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from app.models.finding import Finding
    from app.models.redline import Redline


class Citation(UUIDPrimaryKeyMixin, Base):
    """A legal Citation grounded to a Knowledge_Base record."""

    __tablename__ = "citations"

    # -- Grounding reference (resolves to a Knowledge_Base record) ---------
    source_record_type: Mapped[str] = mapped_column(
        CITATION_SOURCE_TYPE_ENUM, nullable=False
    )
    source_record_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), nullable=False, index=True
    )

    # -- Exact citation reference as presented (Kebutuhan 14.1) ------------
    jenis_peraturan: Mapped[str] = mapped_column(String, nullable=False)
    nomor: Mapped[str] = mapped_column(String, nullable=False)
    tahun: Mapped[int] = mapped_column(Integer, nullable=False)
    pasal: Mapped[str] = mapped_column(String, nullable=False)
    ayat: Mapped[str | None] = mapped_column(String, nullable=True)
    status_flag: Mapped[str | None] = mapped_column(
        CITATION_STATUS_FLAG_ENUM, nullable=True
    )

    # -- Owning Finding + optional owning Redline --------------------------
    finding_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("findings.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    redline_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("redlines.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )

    # -- Relationships -----------------------------------------------------
    finding: Mapped[Finding] = relationship("Finding", back_populates="citations")
    redline: Mapped[Redline | None] = relationship(
        "Redline", back_populates="citations"
    )
