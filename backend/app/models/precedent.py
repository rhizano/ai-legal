"""ORM model for Precedent (Kebutuhan 7).

A past contract, legal case, or internal legal decision stored in the
Knowledge_Base for reference (design.md Data Models — Precedent). Required
metadata is Judul, Tanggal, Pihak, and Kategori; when any is missing the record
is flagged incomplete with the missing field names (Kebutuhan 7.1).
"""

from __future__ import annotations

import datetime

from sqlalchemy import ARRAY, Date, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.models.mixins import MetadataCompletenessMixin, UUIDPrimaryKeyMixin


class Precedent(UUIDPrimaryKeyMixin, MetadataCompletenessMixin, Base):
    """A Precedent in the Knowledge_Base (traceable to its source)."""

    __tablename__ = "precedents"

    judul: Mapped[str] = mapped_column(String, nullable=False)
    tanggal: Mapped[datetime.date] = mapped_column(Date, nullable=False)
    pihak: Mapped[list[str]] = mapped_column(
        ARRAY(String), nullable=False, default=list, server_default="{}"
    )
    kategori: Mapped[str] = mapped_column(String, nullable=False)
