"""ORM model for per-call LLM token usage (Dashboard token totals).

Every successful cloud LLM / embedding call records one row with the provider's
reported token counts, so the Dashboard can show the accumulated input and
output tokens. Counting starts when this table exists; calls made earlier were
never metered and cannot be reconstructed.

| Field         | Tipe        | Keterangan                                         |
|---------------|-------------|----------------------------------------------------|
| id            | UUID        | Identifier unik (UUIDPrimaryKeyMixin)              |
| provider      | string(32)  | ``vertex_ai`` (older rows may say ``deepseek``)    |
| model         | string(128) | model name as configured                           |
| operation     | string(32)  | ``judge`` / ``amend`` / ``embed`` / ...            |
| input_tokens  | integer     | prompt tokens billed by the provider               |
| output_tokens | integer     | completion tokens (incl. thinking) billed          |
| created_at    | timestamp   | when the call finished (UTC, ms precision)         |
"""

from __future__ import annotations

import datetime

from sqlalchemy import CheckConstraint, Index, Integer, String
from sqlalchemy import func as sa_func
from sqlalchemy.dialects.postgresql import TIMESTAMP
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.models.mixins import UUIDPrimaryKeyMixin


class LlmTokenUsage(UUIDPrimaryKeyMixin, Base):
    """Token counts reported by one LLM / embedding call."""

    __tablename__ = "llm_token_usage"
    __table_args__ = (
        CheckConstraint(
            "input_tokens >= 0 AND output_tokens >= 0",
            name="ck_llm_token_usage_non_negative",
        ),
        # Dashboard totals filter on the time range.
        Index("ix_llm_token_usage_created_at", "created_at"),
    )

    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    model: Mapped[str] = mapped_column(String(128), nullable=False)
    operation: Mapped[str] = mapped_column(String(32), nullable=False)
    input_tokens: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    output_tokens: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    created_at: Mapped[datetime.datetime] = mapped_column(
        TIMESTAMP(timezone=True, precision=3),
        nullable=False,
        server_default=sa_func.now(),
    )
