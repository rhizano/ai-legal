"""ORM model for the Legal_Knowledge_API read-result cache (Kebutuhan 3).

The opt-in Legal_Knowledge_API integration (Kebutuhan 3) is credit-metered: each
``baca_isi_pasal_batch`` (read Pasal) call to the Aturan.org MCP spends account
credit. The grounding step (``app/services/mcp_grounding.py``) only skips a read
when a ``RegulationDocument`` already exists for ``(canonical_id, pasal)`` — but
~2/3 of read Pasal never persist (missing norm text, name-regex miss, or 0
chunks), so the read is re-issued every run and the user keeps paying for a Pasal
the system already read.

This table caches the DISCOVERY step's sibling — the raw *read* — so that a Pasal
is paid for **at most once per TTL window**, decoupled from whether it later gets
stored as a ``RegulationDocument``. The lookup key is the normalized
``(regulation_id, pasal)`` pair (one row per Pasal, enforced by a UNIQUE
constraint); the raw successful ``PasalReadResult.data`` payload is stored as
``JSONB`` so a cache hit can reconstruct ``PasalReadResult(ok=True, ...)``.

Data model:

| Field          | Tipe        | Keterangan                                       |
|----------------|-------------|--------------------------------------------------|
| id             | UUID        | Identifier unik (UUIDPrimaryKeyMixin)            |
| regulation_id  | string(6)   | normalized aturan.org regulation id (6 digits)   |
| pasal          | string(16)  | normalized Pasal number (``^[0-9]+[A-Z]{0,3}$``) |
| payload        | JSONB       | raw successful ``PasalReadResult.data``          |
| created_at     | timestamp   | when the row was cached (TTL anchor, ms prec.)   |

Modelling choices (consistent with ``mcp_discovery_cache``):

- ``id`` is the server-generated UUID primary key (:class:`UUIDPrimaryKeyMixin`).
- ``(regulation_id, pasal)`` is UNIQUE so an identical Pasal collapses onto one
  row; the service upserts to refresh the payload + ``created_at`` (TTL reset).
- ``payload`` is ``JSONB`` following the ``app/models/audit_log.py`` convention
  for structured, schema-free payloads.
- ``created_at`` is ``TIMESTAMP(timezone=True, precision=3)`` with a ``now()``
  server default, matching the discovery cache / Audit_Log timestamps; freshness
  is computed in Python so TTL expiry stays deterministically testable.
- Only *successful* reads (``ok=True``) are cached; see
  ``app/services/mcp_read_cache.py`` for the write policy.
"""

from __future__ import annotations

import datetime
from typing import Any

from sqlalchemy import String, UniqueConstraint, text as sa_text
from sqlalchemy import func as sa_func
from sqlalchemy.dialects.postgresql import JSONB, TIMESTAMP
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.models.mixins import UUIDPrimaryKeyMixin


class MCPReadCache(UUIDPrimaryKeyMixin, Base):
    """A cached Legal_Knowledge_API read result keyed by (regulation_id, pasal)."""

    __tablename__ = "mcp_read_cache"

    __table_args__ = (
        UniqueConstraint(
            "regulation_id", "pasal", name="uq_mcp_read_cache_reg_pasal"
        ),
    )

    # -- Lookup key (one row per Pasal) ------------------------------------
    # Normalized aturan.org identifiers as PasalRef.of(...) guarantees them:
    # regulation_id is exactly 6 digits; pasal matches ^[0-9]+[A-Z]{0,3}$.
    regulation_id: Mapped[str] = mapped_column(String(6), nullable=False)
    pasal: Mapped[str] = mapped_column(String(16), nullable=False)

    # -- Cached payload ----------------------------------------------------
    # The raw successful PasalReadResult.data (norm text + identity metadata),
    # enough to reconstruct PasalReadResult(ok=True, ...) on a hit.
    payload: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=sa_text("'{}'::jsonb")
    )

    # -- Timestamp (TTL anchor, millisecond precision) ---------------------
    created_at: Mapped[datetime.datetime] = mapped_column(
        TIMESTAMP(timezone=True, precision=3),
        nullable=False,
        server_default=sa_func.now(),
    )
