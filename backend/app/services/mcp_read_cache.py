"""Persistent read-result cache for the Legal_Knowledge_API (Kebutuhan 3).

Supports the opt-in Legal_Knowledge_API integration (Kebutuhan 3) by caching the
*read* step (``baca_isi_pasal_batch``) so that re-running "Run Analysis" does not
re-call ``client.read_pasal_batch`` and re-spend MCP account credit on a Pasal
the system already read. This mirrors ``app/services/mcp_discovery_cache.py`` one
layer later (the raw read), and — crucially — is decoupled from whether the read
ends up stored as a ``RegulationDocument``: a Pasal is paid for at most once per
TTL window regardless of storage success.

The lookup key is the normalized ``(regulation_id, pasal)`` pair, exactly as
``PasalRef.of(...)`` produces it (6-digit regulation id, Pasal
``^[0-9]+[A-Z]{0,3}$``). On a FRESH hit (``now - created_at <= ttl``) the cached
``PasalReadResult.data`` payload reconstructs a successful ``PasalReadResult``;
an expired row is a miss (overwrite-on-write renews it). TTL is a
``datetime.timedelta`` supplied by the caller (from
``get_settings().llm.mcp_read_cache_ttl_hours``); a non-positive TTL **disables**
the cache (lookup always misses, write is a no-op → always read live).

Resilience (Kebutuhan 3.10): the cache is best-effort and non-fatal. A read that
errors is treated as a miss (the caller then issues a live read), and a write
that errors is swallowed (logged only) — a cache problem must never break
analysis. The pure serialization helpers (:func:`serialize_payload` /
:func:`deserialize_payload`) are unit-testable in isolation without a database.
"""

from __future__ import annotations

import datetime
import json
import logging
from collections.abc import Mapping
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.mcp_read_cache import MCPReadCache
from app.services.legal_knowledge_api_client import (
    PasalReadResult,
    normalize_pasal,
    normalize_regulation_id,
)

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Pure helpers (no database, unit-testable in isolation)
# ---------------------------------------------------------------------------


def _normalize_key(regulation_id: str, pasal: str) -> tuple[str, str]:
    """Return the normalized ``(regulation_id, pasal)`` cache key.

    Reuses the client's own normalizers so the stored key exactly matches what
    ``read_pasal_batch`` was called with (no format drift). Raises the client's
    ``FabricationError`` / ``ValueError`` on a malformed identifier; callers treat
    that as a miss / no-op.
    """
    return (
        normalize_regulation_id(str(regulation_id)),
        normalize_pasal(str(pasal)),
    )


def _json_safe(value: Any) -> Any:
    """Round-trip ``value`` through JSON, degrading non-serializable leaves.

    The read payload is normally JSON-safe (it comes straight off the MCP JSON
    response), but if a non-serializable leaf slipped in (e.g. a ``set`` or
    ``datetime``), coerce it with ``str(...)`` rather than raising — the cache
    degrades gracefully and never breaks analysis (Kebutuhan 3.10).
    """
    try:
        return json.loads(json.dumps(value))
    except (TypeError, ValueError):
        return _coerce(value)


def _coerce(value: Any) -> Any:
    """Recursively coerce non-JSON-serializable leaves to ``str``."""
    if isinstance(value, dict):
        return {str(k): _coerce(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_coerce(v) for v in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def serialize_payload(data: Mapping[str, Any] | None) -> dict:
    """Serialize a read ``data`` payload to a JSON-storable dict.

    ``data`` is round-tripped through JSON defensively (see :func:`_json_safe`)
    so a non-serializable value degrades gracefully instead of raising. ``None``
    becomes an empty dict.
    """
    return _json_safe(dict(data or {}))


def deserialize_payload(raw: Any) -> dict:
    """Rebuild a read ``data`` dict from the JSON-stored payload.

    Tolerant of a missing / non-dict payload (returns ``{}``). Inverse of
    :func:`serialize_payload`.
    """
    return dict(raw) if isinstance(raw, dict) else {}


# ---------------------------------------------------------------------------
# Database-backed lookup / write (best-effort, non-fatal — Kebutuhan 3.10)
# ---------------------------------------------------------------------------


def lookup(
    session: Session,
    regulation_id: str,
    pasal: str,
    *,
    ttl: datetime.timedelta,
    now: datetime.datetime | None = None,
) -> PasalReadResult | None:
    """Return a reconstructed read result for a FRESH cached Pasal, else ``None``.

    Returns ``None`` (miss) when: the cache is disabled (``ttl <= 0``); the key
    is malformed; no row exists; the row is expired (``now - created_at > ttl``);
    or any error occurs (a read failure is treated as a miss so the caller issues
    a live read — Kebutuhan 3.10). On a fresh hit returns
    ``PasalReadResult(ok=True, ...)`` rebuilt from the cached payload.

    ``now`` defaults to the current UTC time; it is injectable so TTL expiry is
    deterministically testable without touching the DB clock.
    """
    if ttl <= datetime.timedelta(0):
        return None
    try:
        reg, pas = _normalize_key(regulation_id, pasal)
    except Exception:  # noqa: BLE001 - malformed key → treat as miss
        return None
    try:
        row = session.execute(
            select(MCPReadCache)
            .where(
                MCPReadCache.regulation_id == reg,
                MCPReadCache.pasal == pas,
            )
            .limit(1)
        ).scalar_one_or_none()
        if row is None:
            return None
        moment = now or datetime.datetime.now(datetime.timezone.utc)
        created_at = row.created_at
        if created_at is not None and moment - created_at > ttl:
            # Expired → miss. A fresh re-read overwrites + renews the TTL window.
            return None
        return PasalReadResult(
            regulation_id=reg,
            pasal=pas,
            ok=True,
            data=deserialize_payload(row.payload),
            error=None,
        )
    except Exception as exc:  # noqa: BLE001 - cache read failure → treat as miss
        logger.warning(
            "MCP read cache: lookup failed (%s); treating as miss",
            type(exc).__name__,
        )
        return None


def write(
    session: Session,
    *,
    read_result: PasalReadResult,
    ttl: datetime.timedelta,
    now: datetime.datetime | None = None,
) -> bool:
    """Persist a SUCCESSFUL read so the next run within the TTL reuses it.

    No-op (returns ``False``) when the cache is disabled (``ttl <= 0``), when the
    read failed (``ok=False`` is NEVER cached), or when the key is malformed.
    Otherwise upserts on ``(regulation_id, pasal)``: an existing row has its
    ``payload`` + ``created_at`` refreshed (so a re-read after expiry resets the
    TTL); a new row is added. Uses the caller's ``session`` and flushes; the
    caller owns the commit (same convention as ``ground_discovery_result``). Any
    write failure is swallowed and logged — a cache problem must never break
    analysis (Kebutuhan 3.10).

    ``now`` defaults to the current UTC time; it is injectable for tests.
    """
    if ttl <= datetime.timedelta(0):
        return False
    if not read_result.ok:
        return False
    try:
        reg, pas = _normalize_key(read_result.regulation_id, read_result.pasal)
    except Exception:  # noqa: BLE001 - malformed key → do not cache
        return False
    try:
        moment = now or datetime.datetime.now(datetime.timezone.utc)
        payload = serialize_payload(read_result.data)
        existing = session.execute(
            select(MCPReadCache)
            .where(
                MCPReadCache.regulation_id == reg,
                MCPReadCache.pasal == pas,
            )
            .limit(1)
        ).scalar_one_or_none()
        if existing is not None:
            existing.payload = payload
            existing.created_at = moment
        else:
            session.add(
                MCPReadCache(
                    regulation_id=reg,
                    pasal=pas,
                    payload=payload,
                    created_at=moment,
                )
            )
        session.flush()
        return True
    except Exception as exc:  # noqa: BLE001 - cache write must be non-fatal (3.10)
        logger.warning(
            "MCP read cache: write failed (%s); analysis continues",
            type(exc).__name__,
        )
        return False


__all__ = [
    "MCPReadCache",
    "deserialize_payload",
    "lookup",
    "serialize_payload",
    "write",
]
