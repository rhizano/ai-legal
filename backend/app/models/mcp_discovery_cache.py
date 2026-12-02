"""ORM model for the Legal_Knowledge_API discovery-result cache (Kebutuhan 3).

The opt-in Legal_Knowledge_API integration (Kebutuhan 3) is credit-metered: each
``discover_for_clause`` call to the Aturan.org MCP spends account credit. The
grounding step (``app/services/mcp_grounding.py``) already reuses stored
``RegulationDocument`` rows by ``(canonical_id, pasal)`` so the READ step is
credit-free for already-grounded Pasal — but the *discovery* call itself was
still re-issued every time "Run Analysis" ran on the same Clause, re-spending
credit for an answer the system had already seen.

This table caches the DISCOVERY step so that re-analysing the same Clause (or a
Clause whose text/type/keywords produce an identical normalised query) reuses the
previously discovered candidates instead of calling the MCP again. The lookup key
is a sha256 hash of ``ClauseContext.build_query()`` — the stable, normalised query
string actually sent to discovery — so identical queries collapse onto one row and
the raw clause text is never stored as the key.

Data model:

| Field       | Tipe        | Keterangan                                        |
|-------------|-------------|---------------------------------------------------|
| id          | UUID        | Identifier unik (UUIDPrimaryKeyMixin)             |
| query_hash  | string(64)  | sha256 hex of build_query() — the UNIQUE lookup key|
| candidates  | JSONB       | serialized discovery candidates (array of objects)|
| tool        | string      | discovery tool used (e.g. ``discover_for_clause``)|
| endpoint    | string      | endpoint called (for traceability)               |
| created_at  | timestamp   | when the row was cached (millisecond precision)   |

Modelling choices (consistent with the existing Knowledge_Base models):

- ``id`` is the server-generated UUID primary key (:class:`UUIDPrimaryKeyMixin`).
- ``candidates`` is ``JSONB`` following the ``app/models/audit_log.py`` convention
  for storing structured, schema-free payloads. It holds a JSON array of candidate
  objects (``title``, ``doc_type``, ``canonical_id``, ``pasal``, ``metadata``) —
  enough to rebuild ``tuple[CandidateDoc, ...]`` on a cache hit.
- ``created_at`` is ``TIMESTAMP(timezone=True, precision=3)`` with a
  ``now()`` server default, matching the Audit_Log / Contract_Document timestamps.
- Only *successful* discoveries are cached (never a ``fallback=True`` MCP failure);
  see ``app/services/mcp_discovery_cache.py`` for the write policy.
"""

from __future__ import annotations

import datetime
from typing import Any

from sqlalchemy import String, text as sa_text
from sqlalchemy import func as sa_func
from sqlalchemy.dialects.postgresql import JSONB, TIMESTAMP
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.models.mixins import UUIDPrimaryKeyMixin


class MCPDiscoveryCache(UUIDPrimaryKeyMixin, Base):
    """A cached Legal_Knowledge_API discovery result keyed by query hash (Kebutuhan 3)."""

    __tablename__ = "mcp_discovery_cache"

    # -- Lookup key --------------------------------------------------------
    # sha256 hex (64 chars) of ClauseContext.build_query(); UNIQUE so an
    # identical query collapses onto a single cache row.
    query_hash: Mapped[str] = mapped_column(
        String(64), nullable=False, unique=True, index=True
    )

    # -- Cached payload ----------------------------------------------------
    # Serialized tuple[CandidateDoc, ...] as a JSON array of candidate objects.
    candidates: Mapped[list[Any]] = mapped_column(
        JSONB, nullable=False, server_default=sa_text("'[]'::jsonb")
    )

    # -- Provenance (to reconstruct FetchResult.tool / .endpoint) ----------
    tool: Mapped[str] = mapped_column(String, nullable=False)
    endpoint: Mapped[str] = mapped_column(
        String, nullable=False, server_default=""
    )

    # -- Timestamp (millisecond precision) ---------------------------------
    created_at: Mapped[datetime.datetime] = mapped_column(
        TIMESTAMP(timezone=True, precision=3),
        nullable=False,
        server_default=sa_func.now(),
    )
