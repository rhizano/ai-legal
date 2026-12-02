"""ORM model for Legal_Article (Kebutuhan 1, 3).

A legal analysis / reference article stored in the Knowledge_Base. Its core
fields mirror Regulation_Document but reflect an article's lighter metadata
(design.md Data Models — Legal_Article):

``id, judul, sumber, tahun?, status?, canonical_id?, source,
metadata_incomplete, missing_fields[], file_ref``.

``tahun`` and ``status`` are optional for articles (an article need not carry a
regulation-style effective status). When present, ``status`` reuses the same
{Aktif, Diubah, Dicabut} enum as regulations.
"""

from __future__ import annotations

from sqlalchemy import Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.models.enums import RECORD_SOURCE_ENUM, REGULATION_STATUS_ENUM
from app.models.mixins import MetadataCompletenessMixin, UUIDPrimaryKeyMixin


class LegalArticle(UUIDPrimaryKeyMixin, MetadataCompletenessMixin, Base):
    """A Legal_Article in the Knowledge_Base."""

    __tablename__ = "legal_articles"

    judul: Mapped[str] = mapped_column(String, nullable=False)
    sumber: Mapped[str] = mapped_column(String, nullable=False)
    tahun: Mapped[int | None] = mapped_column(Integer, nullable=True)
    status: Mapped[str | None] = mapped_column(REGULATION_STATUS_ENUM, nullable=True)

    canonical_id: Mapped[str | None] = mapped_column(String, nullable=True)
    source: Mapped[str] = mapped_column(RECORD_SOURCE_ENUM, nullable=False)

    file_ref: Mapped[str] = mapped_column(String, nullable=False)
