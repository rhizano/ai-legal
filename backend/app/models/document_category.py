"""ORM model for Document_Category / Taxonomy (Kebutuhan 10).

A configured document-taxonomy category (e.g. NDA, Perjanjian Kerja Sama) used
to classify and store documents (design.md Data Models — Document_Category /
Taxonomy). ``storage_location_mapping`` records the library location mapped to
the category; ``editable`` indicates whether authorised users may modify or
remove the category from the taxonomy (Kebutuhan 10.7).
"""

from __future__ import annotations

from sqlalchemy import Boolean, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.models.mixins import UUIDPrimaryKeyMixin


class DocumentCategory(UUIDPrimaryKeyMixin, Base):
    """A Document_Category entry in the configured taxonomy."""

    __tablename__ = "document_categories"

    name: Mapped[str] = mapped_column(String, nullable=False, unique=True)
    storage_location_mapping: Mapped[str] = mapped_column(String, nullable=False)
    editable: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
