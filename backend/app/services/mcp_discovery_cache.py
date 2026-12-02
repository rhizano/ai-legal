"""Persistent discovery-result cache for the Legal_Knowledge_API (Kebutuhan 3).

Supports the opt-in Legal_Knowledge_API integration (Kebutuhan 3) by caching the
*discovery* step so that re-running "Run Analysis" on the same Clause does not
re-call ``client.discover_for_clause`` and re-spend MCP account credit. The reuse
intent mirrors ``app/services/mcp_grounding.py`` — which already reuses stored
``RegulationDocument`` rows so the READ step is credit-free — but applied one
layer earlier, to discovery itself.

The lookup key is a sha256 hash of ``ClauseContext.build_query()``: the stable,
normalised query string (clause_type + text + keywords) actually sent to the MCP.
Two clauses with identical text / type / keywords hash to the same key and reuse
one cache row. The raw clause text is never stored as the key.

Resilience (Kebutuhan 3.10): the cache is best-effort and non-fatal. A read that
errors is treated as a miss (the caller then issues a live discovery), and a write
that errors is swallowed (logged only) — a cache problem must never break analysis.

The pure serialization helpers (:func:`serialize_candidates` /
:func:`deserialize_candidates` / :func:`hash_query`) are unit-testable in
isolation without a database.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import logging
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.mcp_discovery_cache import MCPDiscoveryCache
from app.services.legal_knowledge_api_client import CandidateDoc, FetchResult

logger = logging.getLogger(__name__)

#: Tool name recorded / reconstructed when a row does not carry one.
_DEFAULT_TOOL = "discover_for_clause"


# ---------------------------------------------------------------------------
# Pure helpers (no database, unit-testable in isolation)
# ---------------------------------------------------------------------------


def hash_query(query: str) -> str:
    """Return the sha256 hex digest of the normalised discovery ``query``.

    The digest is the cache lookup key. Hashing keeps the table lean and avoids
    storing raw contract text as a key (Kebutuhan 3).
    """
    return hashlib.sha256(query.encode("utf-8")).hexdigest()


def _json_safe(value: Any) -> Any:
    """Round-trip ``value`` through JSON, degrading non-serializable leaves.

    ``CandidateDoc.metadata`` is a ``Mapping[str, Any]`` populated directly from
    the MCP payload, so it is normally JSON-safe. If a value is not (e.g. a
    ``set`` or ``datetime`` slipped in), coerce the offending leaves with
    ``str(...)`` rather than raising — the cache degrades gracefully and never
    breaks analysis (Kebutuhan 3.10).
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


def serialize_candidates(candidates: tuple[CandidateDoc, ...]) -> list[dict]:
    """Serialize a ``CandidateDoc`` tuple to a JSON-storable list of dicts.

    One dict per candidate with keys ``title``, ``doc_type``, ``canonical_id``,
    ``pasal`` and ``metadata``. ``metadata`` is round-tripped through JSON
    defensively (see :func:`_json_safe`) so a non-serializable value degrades
    gracefully instead of raising.
    """
    serialized: list[dict] = []
    for cand in candidates:
        serialized.append(
            {
                "title": cand.title,
                "doc_type": cand.doc_type,
                "canonical_id": cand.canonical_id,
                "pasal": cand.pasal,
                "metadata": _json_safe(dict(cand.metadata)),
            }
        )
    return serialized


def deserialize_candidates(rows: list[dict] | None) -> tuple[CandidateDoc, ...]:
    """Rebuild a ``CandidateDoc`` tuple from the JSON-stored list.

    Tolerant of missing keys (via ``.get``); ``metadata`` defaults to ``{}`` when
    absent or ``None``. Inverse of :func:`serialize_candidates`.
    """
    if not rows:
        return ()
    candidates: list[CandidateDoc] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        metadata = row.get("metadata")
        candidates.append(
            CandidateDoc(
                title=row.get("title"),
                doc_type=row.get("doc_type"),
                canonical_id=row.get("canonical_id"),
                pasal=row.get("pasal"),
                metadata=dict(metadata) if isinstance(metadata, dict) else {},
            )
        )
    return tuple(candidates)


def build_fetch_result_from_cache(row: MCPDiscoveryCache) -> FetchResult:
    """Reconstruct a successful :class:`FetchResult` from a cached row.

    A cache hit is always a successful discovery (``fallback=False``) — fallbacks
    are never cached (see :func:`write`).
    """
    return FetchResult(
        candidates=deserialize_candidates(row.candidates),
        fallback=False,
        endpoint=row.endpoint or "",
        tool=row.tool or _DEFAULT_TOOL,
    )


# ---------------------------------------------------------------------------
# Database-backed lookup / write (best-effort, non-fatal — Kebutuhan 3.10)
# ---------------------------------------------------------------------------


def lookup(
    session: Session,
    query_hash: str,
    *,
    ttl: datetime.timedelta | None = None,
    now: datetime.datetime | None = None,
) -> MCPDiscoveryCache | None:
    """Return the cached row for ``query_hash``, or ``None`` on miss / error.

    A read failure is treated as a cache miss: the caller then issues a live
    discovery call rather than raising (Kebutuhan 3.10).

    With a positive ``ttl``, a row older than ``ttl`` is expired: it is deleted
    (so the fresh discovery can be written under the same key) and ``None`` is
    returned, so new regulations published on Aturan.org are discovered.
    """
    try:
        row = session.execute(
            select(MCPDiscoveryCache)
            .where(MCPDiscoveryCache.query_hash == query_hash)
            .limit(1)
        ).scalar_one_or_none()
        if (
            row is not None
            and ttl is not None
            and ttl.total_seconds() > 0
            and row.created_at is not None
            and (now or datetime.datetime.now(datetime.UTC)) - row.created_at > ttl
        ):
            session.delete(row)
            session.flush()
            return None
        return row
    except Exception as exc:  # noqa: BLE001 - cache read failure → treat as miss
        logger.warning(
            "MCP discovery cache: lookup failed (%s); treating as miss",
            type(exc).__name__,
        )
        return None


def write(
    session: Session, *, query_hash: str, result: FetchResult
) -> bool:
    """Persist a successful discovery ``result`` under ``query_hash``.

    Never caches a ``fallback=True`` result: that is an MCP *failure* (an empty
    answer is not a real "nothing found"), so caching it would wrongly suppress
    future live discovery attempts. A genuinely-empty *successful* discovery
    (``candidates == ()`` with ``fallback=False``) IS cached, so the system does
    not keep paying to re-learn "nothing found".

    Returns ``True`` when a row was written, ``False`` otherwise. The write uses
    the caller's ``session`` and is flushed; the caller owns the commit (same
    transaction convention as ``ground_discovery_result``). Any write failure is
    swallowed and logged — a cache problem must never break analysis
    (Kebutuhan 3.10).
    """
    if result.fallback:
        return False
    try:
        row = MCPDiscoveryCache(
            query_hash=query_hash,
            candidates=serialize_candidates(result.candidates),
            tool=result.tool or _DEFAULT_TOOL,
            endpoint=result.endpoint or "",
        )
        session.add(row)
        session.flush()
        return True
    except Exception as exc:  # noqa: BLE001 - cache write must be non-fatal (3.10)
        logger.warning(
            "MCP discovery cache: write failed (%s); analysis continues",
            type(exc).__name__,
        )
        return False


__all__ = [
    "MCPDiscoveryCache",
    "build_fetch_result_from_cache",
    "deserialize_candidates",
    "hash_query",
    "lookup",
    "serialize_candidates",
    "write",
]
