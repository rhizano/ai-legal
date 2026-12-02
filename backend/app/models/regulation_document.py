"""ORM model for Regulation_Document (Kebutuhan 1, 2, 3).

Represents an Indonesian regulation stored in the Knowledge_Base. Field set
follows the Data Models section of design.md:

- Required legal metadata: ``jenis_peraturan``, ``nomor``, ``tahun``,
  ``judul``, ``status``, ``tanggal_berlaku``.
- Optional hierarchical locators: ``bab``, ``pasal``, ``ayat``.
- Dedup / provenance: ``canonical_id``, ``source``.
- Completeness tracking: ``metadata_incomplete``, ``missing_fields[]``.
- Object-storage reference: ``file_ref``.
"""

from __future__ import annotations

import datetime

from sqlalchemy import Date, Integer, String
from sqlalchemy.dialects.postgresql import TIMESTAMP
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.models.enums import (
    JENIS_PERATURAN_ENUM,
    RECORD_SOURCE_ENUM,
    REGULATION_STATUS_ENUM,
)
from app.models.mixins import MetadataCompletenessMixin, UUIDPrimaryKeyMixin


class RegulationDocument(UUIDPrimaryKeyMixin, MetadataCompletenessMixin, Base):
    """A Regulation_Document in the Knowledge_Base."""

    __tablename__ = "regulation_documents"

    # -- Required legal metadata -------------------------------------------
    jenis_peraturan: Mapped[str] = mapped_column(JENIS_PERATURAN_ENUM, nullable=False)
    nomor: Mapped[str] = mapped_column(String, nullable=False)
    tahun: Mapped[int] = mapped_column(Integer, nullable=False)
    judul: Mapped[str] = mapped_column(String, nullable=False)
    # Issuing region of a regional regulation (e.g. "Kabupaten Luwu Utara",
    # "Provinsi DKI Jakarta"); NULL for national regulations. A Perda applies
    # only to contracts whose parties are domiciled there
    # (app.services.jurisdiction).
    wilayah: Mapped[str | None] = mapped_column(String(128), nullable=True)
    status: Mapped[str] = mapped_column(REGULATION_STATUS_ENUM, nullable=False)
    tanggal_berlaku: Mapped[datetime.date] = mapped_column(Date, nullable=False)

    # -- Optional hierarchical locators ------------------------------------
    bab: Mapped[str | None] = mapped_column(String, nullable=True)
    pasal: Mapped[str | None] = mapped_column(String, nullable=True)
    ayat: Mapped[str | None] = mapped_column(String, nullable=True)

    # -- Provenance / dedup ------------------------------------------------
    canonical_id: Mapped[str | None] = mapped_column(String, nullable=True)
    source: Mapped[str] = mapped_column(RECORD_SOURCE_ENUM, nullable=False)

    # -- Object-storage reference ------------------------------------------
    file_ref: Mapped[str] = mapped_column(String, nullable=False)

    # -- Currency (Aturan.org records) -------------------------------------
    # Why the Pasal is Diubah/Dicabut, e.g. "Diubah oleh Perpu Nomor 2 Tahun
    # 2022 tentang Cipta Kerja (Pasal 81 angka 15)". Shown to the judge.
    status_note: Mapped[str | None] = mapped_column(String(512), nullable=True)
    # When the record was last read from the Legal_Knowledge_API. Records older
    # than LLM_MCP_KB_REFRESH_HOURS are re-read so a later amendment or repeal
    # is picked up. NULL = never verified (manual upload or pre-0013 data).
    synced_at: Mapped[datetime.datetime | None] = mapped_column(
        TIMESTAMP(timezone=True, precision=3), nullable=True
    )
