"""Legal_Knowledge_API MCP client — Aturan.org MCP over Streamable HTTP (Task 7.2).

Implements the Task 7.2 slice of the *Legal_Knowledge_API Integration* component
(design.md §3, "Legal_Knowledge_API Integration — Aturan.org MCP"): the **MCP
client** (not a crawler, not a generic REST client) that the Analysis_Engine
uses to *discover* and *read* regulations / Pasal relevant to a Clause as
grounding, following the ``DISCOVER → IDENTIFY → READ → ANALYZE`` discipline.

The client talks to the Aturan_MCP server (MCP over Streamable HTTP at
``https://mcp.aturan.org/mcp``) authenticated with an API Key sent as
``Authorization: Bearer <API_KEY>`` (Kebutuhan 3.2). It wraps the five
documented MCP_Tool calls with typed, input-validated methods:

- ``cari_peraturan_terkait(query, top_k=40)`` — regulation discovery.
- ``cari_pasal_terkait(query, top_k=10)`` — norm (Pasal) discovery.
- ``cari_judul_peraturan(query, top_k=10, sort="relevance")`` — identity resolution.
- ``baca_isi_pasal(regulation_id, pasal)`` — read one Pasal's full text.
- ``baca_isi_pasal_batch(items[1..20])`` — read up to 20 Pasal, partial success.

Scope (Task 7.2 only)
---------------------
This module covers the **MCP client** exclusively — it does *not* persist
results, deduplicate, update Status, or run the sync cycle (that is Task 7.3 in
``legal_knowledge_sync``). ``discover_for_clause`` returns the raw candidates
(or a fallback signal); ``read_pasal`` / ``read_pasal_batch`` return the read
Pasal (per-item ``ok`` / ``data`` / ``error``); callers decide what to do next.

Design — testability
---------------------
Everything that would otherwise touch the network, the wall clock, or real
sleep is hidden behind small ``Protocol`` seams so tests can inject fakes and
run deterministically with **no real network and no real sleeping**:

- :class:`McpTransport` — the MCP transport seam
  (``call_tool(tool, arguments, *, timeout)`` → a decoded JSON-RPC *result*
  payload). A fake can simulate a tool result, a server error, a transport
  error, or a timeout, and count attempts. There is **no** installed Kiro power
  that exposes the aturan.org tools, so production wires an httpx-backed
  Streamable-HTTP adapter behind this seam and tests mock it.
- :class:`Clock` / :class:`Sleeper` — the time seam used by :class:`RateLimiter`.
  A fake clock + sleeper let a test assert the limiter sleeps for the right
  duration without any real delay.

No-fabrication contract (Kebutuhan 3.5)
---------------------------------------
The client never synthesises a ``regulation_id``, Pasal number, title, number,
year, or norm text. Reads require a ``regulation_id`` that matches the documented
aturan.org format (6 digits) and a ``pasal`` that matches ``^[0-9]+[A-Z]{0,3}$``;
anything else is rejected with a clear :class:`FabricationError` rather than
guessed. Callers obtain these identifiers from a prior discovery tool result; if
a ``regulation_id`` is no longer available at read time they must re-run
discovery instead of inventing one.

Resilience contract (Kebutuhan 3.4, 3.8, 3.10)
----------------------------------------------
- **Rate limit:** at most one tool call per ``min_interval`` seconds *per
  account* (default ≤1 call / s → ``rate_limit`` 1.0 rps). A batch call counts
  as a single slot. Enforced by :class:`RateLimiter` before each attempt.
- **Timeout:** each call is issued with the configured timeout (≤30 s from the
  config). A transport timeout is treated as a retryable failure.
- **Retry:** on unavailability / error / timeout the client retries up to
  ``max_retries`` times (so ``1 + max_retries`` total attempts). When every
  discovery attempt fails it does **not** raise — ``discover_for_clause`` returns
  a :class:`FetchResult` with ``fallback=True`` and ``candidates=()`` so the
  Analysis_Engine can continue evaluating the Clause against the existing
  Knowledge_Base. The failure is recorded to the Audit_Log (endpoint + tool +
  attempt count, **never** the API Key) when an ``audit_session`` is supplied.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from sqlalchemy.orm import Session

from app.models.legal_knowledge_api_config import (
    DEFAULT_MAX_RETRIES,
    DEFAULT_RATE_LIMIT_PER_SEC,
    DEFAULT_TIMEOUT_SECONDS,
    LegalKnowledgeApiConfig,
)
from app.services.audit_log import Actor, AuditLogEntry, append

# Audit event emitted when an MCP tool call ultimately fails after exhausting
# retries (Kebutuhan 3.10). The entry records the endpoint, the tool, and the
# attempt count only — never the API Key value.
_MCP_CALL_FAILED_EVENT = "legal_knowledge_api.mcp_call_failed"

# Component recorded as the Audit_Log actor for an automated MCP call failure.
_ACTOR_COMPONENT = "Legal_Knowledge_API"

# The five MCP_Tool names consumed by this client (design.md §3).
TOOL_CARI_PERATURAN = "cari_peraturan_terkait"
TOOL_CARI_PASAL = "cari_pasal_terkait"
TOOL_CARI_JUDUL = "cari_judul_peraturan"
TOOL_BACA_PASAL = "baca_isi_pasal"
TOOL_BACA_PASAL_BATCH = "baca_isi_pasal_batch"

# --- aturan.org server-side top_k bounds (from the live tools/list schema) --
# cari_pasal_terkait / cari_judul_peraturan accept top_k >= 8; cari_peraturan_-
# terkait requires 50..200. Requests outside these bounds are rejected by the
# server with a pydantic validation error, so the client clamps into range.
PASAL_TOP_K_MIN = 8
PASAL_TOP_K_MAX = 200
PASAL_TOP_K_DEFAULT = 10
PERATURAN_TOP_K_MIN = 50
PERATURAN_TOP_K_MAX = 200
PERATURAN_TOP_K_DEFAULT = 100


def _clamp(value: int, low: int, high: int) -> int:
    """Clamp ``value`` into ``[low, high]`` (server-side top_k bounds)."""
    return max(low, min(high, int(value)))


# --- aturan.org input contract (Kebutuhan 3.3, 3.4, 3.5, 3.6) --------------
# Discovery query: 1..2000 chars and at least 3 words (Kebutuhan 3.3).
_QUERY_MIN_LEN = 1
_QUERY_MAX_LEN = 2000
_QUERY_MIN_WORDS = 3
# regulation_id is exactly 6 digits; pasal is digits + up to 3 trailing letters.
_REGULATION_ID_RE = re.compile(r"^[0-9]{6}$")
_PASAL_RE = re.compile(r"^[0-9]+[A-Z]{0,3}$")
# baca_isi_pasal_batch accepts at most 20 items per call (Kebutuhan 3.6).
MAX_BATCH_ITEMS = 20
# Sort modes accepted by cari_judul_peraturan.
_VALID_SORTS: frozenset[str] = frozenset({"relevance", "year_desc", "year_asc"})


# ---------------------------------------------------------------------------
# Transport seam (MCP over Streamable HTTP)
# ---------------------------------------------------------------------------


class McpError(Exception):
    """A non-timeout transport / protocol failure from the MCP seam.

    Raised by a :class:`McpTransport` implementation for connection errors,
    unreachable hosts, a JSON-RPC error response, or other transport problems.
    Treated as a retryable failure by the client's retry loop (Kebutuhan 3.10).
    """


class McpInsufficientCreditError(Exception):
    """The Aturan.org account has no credit left to run the tool.

    The server answers an otherwise valid ``tools/call`` with
    ``{"ok": false, "error": {"code": "insufficient_credit", ...}}`` and does
    NOT bill the account. This is a **non-retryable business error** (retrying
    cannot make credit appear), so it is deliberately not an
    :class:`McpError` — the retry loop must let it surface immediately. The
    caller converts it into a non-fatal fallback and a clear log/audit line, so
    the operator learns the real cause instead of a vague "no legal basis".
    """

    def __init__(self, tool: str, message: str) -> None:
        self.tool = tool
        self.server_message = message
        super().__init__(f"MCP '{tool}': {message}")


class McpTimeoutError(McpError):
    """An MCP tool call exceeded its configured timeout (Kebutuhan 3.8/3.10).

    A subclass of :class:`McpError` so a timeout is retried like any other
    transport failure, while still being distinguishable when a caller wants to
    branch on it.
    """


@runtime_checkable
class McpTransport(Protocol):
    """The MCP transport seam (one JSON-RPC ``tools/call`` per invocation).

    ``call_tool`` issues a single MCP tool call with an explicit ``timeout`` and
    returns the decoded tool *result* payload (a mapping — the JSON-RPC
    ``result`` content already unwrapped), or raises :class:`McpError` /
    :class:`McpTimeoutError` on a transport / protocol failure. Production wires
    an httpx-backed Streamable-HTTP adapter that sends
    ``Authorization: Bearer <API_KEY>`` and never logs the key; tests inject a
    fake that simulates each outcome without any network access.
    """

    def call_tool(
        self,
        tool: str,
        arguments: Mapping[str, Any],
        *,
        timeout: float,
    ) -> Mapping[str, Any]: ...


# ---------------------------------------------------------------------------
# Time seam + rate limiter
# ---------------------------------------------------------------------------


@runtime_checkable
class Clock(Protocol):
    """Monotonic time source (seconds). Defaults to :func:`time.monotonic`."""

    def __call__(self) -> float: ...


@runtime_checkable
class Sleeper(Protocol):
    """Sleep seam (seconds). Defaults to :func:`time.sleep`."""

    def __call__(self, seconds: float) -> None: ...


class RateLimiter:
    """Token-less per-account rate limiter (Kebutuhan 3.8).

    Ensures successive acquisitions are spaced by at least ``min_interval``
    seconds. ``acquire`` sleeps for exactly the remaining interval when called
    too soon, then records the new acquisition time. One MCP tool call —
    including one ``baca_isi_pasal_batch`` call — consumes exactly one slot.

    The clock and sleeper are injectable so a test can drive the limiter with a
    fake clock + sleeper and assert the sleep duration deterministically,
    without any real delay.
    """

    def __init__(
        self,
        min_interval: float,
        *,
        clock: Clock | None = None,
        sleeper: Sleeper | None = None,
    ) -> None:
        if min_interval < 0:
            raise ValueError("min_interval must be non-negative")
        self._min_interval = float(min_interval)
        self._clock: Clock = clock or time.monotonic
        self._sleep: Sleeper = sleeper or time.sleep
        # ``None`` until the first acquisition — the first call never waits.
        self._last_acquired_at: float | None = None

    @property
    def min_interval(self) -> float:
        return self._min_interval

    def acquire(self) -> float:
        """Block (via the sleeper) until another call is allowed.

        Returns the number of seconds slept (``0.0`` when no wait was needed) so
        callers/tests can observe the throttling decision.
        """
        now = self._clock()
        slept = 0.0
        if self._last_acquired_at is not None and self._min_interval > 0:
            elapsed = now - self._last_acquired_at
            remaining = self._min_interval - elapsed
            if remaining > 0:
                self._sleep(remaining)
                slept = remaining
                now = now + remaining
        self._last_acquired_at = now
        return slept


def interval_from_rate_limit(rate_limit: float) -> float:
    """Convert a calls-per-second rate limit to a minimum interval (seconds).

    ``rate_limit`` is stored as calls/second (default 1.0 → one call every
    second, i.e. ≤1 call / s per account, Kebutuhan 3.8). A non-positive value
    disables throttling (interval 0).
    """
    if rate_limit <= 0:
        return 0.0
    return 1.0 / rate_limit


# ---------------------------------------------------------------------------
# Client configuration
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ClientConfig:
    """Resolved client knobs for an MCP session (from Legal_Knowledge_API Config).

    Mirrors the persisted
    :class:`~app.models.legal_knowledge_api_config.LegalKnowledgeApiConfig` but
    keeps ``credentials`` as a **secret reference** used only to build the
    request ``Authorization: Bearer`` header; it is never logged or returned
    (Kebutuhan 3.2).

    - ``endpoint`` — the Aturan_MCP Streamable-HTTP endpoint
      (default ``https://mcp.aturan.org/mcp``).
    - ``rate_limit`` — calls/second cap (default ≤1 / s, Kebutuhan 3.8).
    - ``timeout_seconds`` — per-call timeout (≤30 s, Kebutuhan 3.8).
    - ``max_retries`` — retry budget on failure (≤3, Kebutuhan 3.10).
    """

    endpoint: str
    credentials: str | None = None
    rate_limit: float = DEFAULT_RATE_LIMIT_PER_SEC
    timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS
    max_retries: int = DEFAULT_MAX_RETRIES

    @classmethod
    def from_model(
        cls,
        config: LegalKnowledgeApiConfig,
        *,
        credentials: str | None = None,
    ) -> ClientConfig:
        """Build client knobs from a persisted config row.

        ``credentials`` is the resolved secret value (looked up from the secret
        manager using ``config.api_key`` as a reference) that will populate the
        ``Authorization`` header; pass ``None`` in tests / offline. The API Key
        reference on the model is never logged here.
        """
        return cls(
            endpoint=config.endpoint,
            credentials=credentials,
            rate_limit=float(config.rate_limit_per_sec),
            timeout_seconds=int(config.timeout_seconds),
            max_retries=int(config.max_retries),
        )


# ---------------------------------------------------------------------------
# Input validation (aturan.org contract — Kebutuhan 3.3, 3.5, 3.6)
# ---------------------------------------------------------------------------


class ValidationError(ValueError):
    """An input violates the aturan.org MCP_Tool contract (Kebutuhan 3.3/3.6)."""


class FabricationError(ValidationError):
    """A ``regulation_id`` / ``pasal`` is not a tool-provided, well-formed value.

    Raised when a read is attempted with an identifier that does not match the
    documented aturan.org format, enforcing no-fabrication (Kebutuhan 3.5): the
    client never guesses an identifier — the caller must supply one obtained
    from a prior discovery tool result (and re-run discovery if it is gone).
    """


def validate_query(query: str) -> str:
    """Validate a discovery query (Kebutuhan 3.3).

    The query must be 1–2000 characters and contain at least 3 words. Returns
    the (stripped) query on success; raises :class:`ValidationError` otherwise.
    """
    if not isinstance(query, str):
        raise ValidationError("query harus berupa string")
    stripped = query.strip()
    if len(stripped) < _QUERY_MIN_LEN or len(stripped) > _QUERY_MAX_LEN:
        raise ValidationError(
            f"query harus 1–{_QUERY_MAX_LEN} karakter (panjang={len(stripped)})"
        )
    words = [w for w in stripped.split() if w]
    if len(words) < _QUERY_MIN_WORDS:
        raise ValidationError(
            f"query harus memuat paling sedikit {_QUERY_MIN_WORDS} kata "
            f"(jumlah kata={len(words)})"
        )
    return stripped


def normalize_regulation_id(regulation_id: str) -> str:
    """Normalise + validate a ``regulation_id`` (Kebutuhan 3.5).

    Strips surrounding whitespace and requires exactly 6 digits
    (``^[0-9]{6}$``). Raises :class:`FabricationError` for anything else — the
    client never invents an identifier.
    """
    if not isinstance(regulation_id, str):
        raise FabricationError("regulation_id harus berupa string")
    normalized = regulation_id.strip()
    if not _REGULATION_ID_RE.fullmatch(normalized):
        raise FabricationError(
            "regulation_id harus tepat 6 digit (format aturan.org); "
            "gunakan nilai dari hasil MCP_Tool, jangan menebak"
        )
    return normalized


def normalize_pasal(pasal: str) -> str:
    """Normalise + validate a ``pasal`` number (Kebutuhan 3.5).

    Strips whitespace, uppercases trailing letters, and requires the aturan.org
    format ``^[0-9]+[A-Z]{0,3}$`` (digits followed by up to 3 letters, e.g.
    ``28``, ``28A``). Raises :class:`FabricationError` for anything else.
    """
    if not isinstance(pasal, str):
        raise FabricationError("pasal harus berupa string")
    normalized = pasal.strip().replace(" ", "").upper()
    if not _PASAL_RE.fullmatch(normalized):
        raise FabricationError(
            "pasal harus cocok dengan ^[0-9]+[A-Z]{0,3}$ (format aturan.org); "
            "gunakan nilai dari hasil MCP_Tool, jangan menebak"
        )
    return normalized


def normalize_batch_items(
    items: Sequence[Mapping[str, Any] | tuple[str, str] | PasalRef],
) -> list[PasalRef]:
    """Normalise + validate a batch of ``(regulation_id, pasal)`` refs (Kebutuhan 3.6).

    Accepts each item as a :class:`PasalRef`, a mapping with
    ``regulation_id`` / ``pasal`` keys, or a 2-tuple. Normalises each
    identifier, rejects a batch of more than :data:`MAX_BATCH_ITEMS` (20) items
    or an empty batch, and rejects duplicate ``(regulation_id, pasal)`` pairs
    *after* normalisation. Returns the normalised refs.
    """
    normalized_items: list[PasalRef] = []
    materialized = list(items)
    if not materialized:
        raise ValidationError("batch tidak boleh kosong")
    if len(materialized) > MAX_BATCH_ITEMS:
        raise ValidationError(
            f"batch paling banyak {MAX_BATCH_ITEMS} item (diberikan={len(materialized)}); "
            "bagi pembacaan menjadi beberapa batch"
        )

    seen: set[tuple[str, str]] = set()
    for item in materialized:
        if isinstance(item, PasalRef):
            raw_reg, raw_pasal = item.regulation_id, item.pasal
        elif isinstance(item, Mapping):
            raw_reg = item.get("regulation_id")
            raw_pasal = item.get("pasal")
        elif isinstance(item, (tuple, list)) and len(item) == 2:
            raw_reg, raw_pasal = item[0], item[1]
        else:
            raise ValidationError(
                "setiap item batch harus PasalRef, mapping {regulation_id, pasal}, "
                "atau tuple (regulation_id, pasal)"
            )
        reg = normalize_regulation_id(str(raw_reg))
        pasal = normalize_pasal(str(raw_pasal))
        key = (reg, pasal)
        if key in seen:
            raise ValidationError(
                f"item batch duplikat setelah normalisasi: {reg}/{pasal}"
            )
        seen.add(key)
        normalized_items.append(PasalRef(regulation_id=reg, pasal=pasal))
    return normalized_items


# ---------------------------------------------------------------------------
# I/O DTOs
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ClauseContext:
    """The Clause context used to build an MCP discovery query (Kebutuhan 3.3).

    A small, transport-neutral projection of a Clause: enough for the discovery
    tools to retrieve relevant regulations / Pasal without shipping the whole
    ORM object. ``text`` is the clause body; ``clause_type`` and ``keywords``
    are optional hints folded into the semantic query.
    """

    text: str
    clause_type: str | None = None
    clause_id: str | None = None
    keywords: Sequence[str] = field(default_factory=tuple)
    #: Optional predicate over discovery candidates applied before reading
    #: (e.g. the contract's territorial jurisdiction). Not part of the query, so
    #: it never changes the discovery cache key.
    candidate_filter: Callable[[Any], bool] | None = field(default=None, compare=False)
    #: Optional regional search prefix (e.g. "Peraturan Daerah Provinsi DKI
    #: Jakarta") for the extra regional discovery of the contract's domicile.
    #: Used only by :meth:`build_query` when ``prefix`` is requested.
    region_hint: str | None = field(default=None, compare=False)

    def build_query(self, prefix: str | None = None) -> str:
        """Build the semantic discovery query from the context (Kebutuhan 3.3).

        Combines the clause type (as a hint), the clause body, and any keywords
        into one semantic query string. The result is validated by
        :func:`validate_query` at call time (≥3 words, 1–2000 chars).

        ``prefix`` (e.g. a region hint) is placed first so it survives the
        length cut of a long clause.
        """
        parts: list[str] = []
        if prefix:
            parts.append(prefix)
        if self.clause_type:
            parts.append(self.clause_type)
        if self.text:
            parts.append(self.text)
        if self.keywords:
            parts.extend(self.keywords)
        query = " ".join(p.strip() for p in parts if p and p.strip())
        # Aturan.org rejects queries over _QUERY_MAX_LEN chars (Kebutuhan 3.3).
        # Long clauses are cut at the last word boundary within the limit; the
        # clause opening (heading + first obligations) carries the topic.
        if len(query) > _QUERY_MAX_LEN:
            cut = query[:_QUERY_MAX_LEN]
            space = cut.rfind(" ")
            query = cut[:space] if space > 0 else cut
        return query


@dataclass(frozen=True, slots=True)
class PasalRef:
    """A tool-provided reference to a specific Pasal (Kebutuhan 3.4, 3.5).

    ``regulation_id`` (6 digits) and ``pasal`` (``^[0-9]+[A-Z]{0,3}$``) always
    originate from a discovery tool result — never fabricated. Construct via the
    normalising helpers (:func:`normalize_regulation_id` / :func:`normalize_pasal`)
    or :meth:`of` so the format is guaranteed.
    """

    regulation_id: str
    pasal: str

    @classmethod
    def of(cls, regulation_id: str, pasal: str) -> PasalRef:
        """Build a normalised, validated :class:`PasalRef` (Kebutuhan 3.5)."""
        return cls(
            regulation_id=normalize_regulation_id(regulation_id),
            pasal=normalize_pasal(pasal),
        )


@dataclass(frozen=True, slots=True)
class CandidateDoc:
    """A raw discovery candidate returned by an MCP discovery tool (Kebutuhan 3.3).

    Deliberately permissive: Task 7.2 only *discovers* / *reads*; validation,
    metadata-completeness flagging, dedup, and storage are Task 7.3. ``metadata``
    carries the structured fields (Jenis/Nomor/Tahun/Judul/Status/Tanggal
    Berlaku, ...) exactly as returned so the storage step can inspect them.

    - ``canonical_id`` holds the aturan.org ``regulation_id`` (6 digits) when the
      tool returned one — the only legitimate source of that identifier
      (Kebutuhan 3.5). ``pasal`` is the candidate Pasal number when the hit is at
      Pasal granularity (a *preview* / semantic hit, not the final norm text —
      read-before-cite still applies, Kebutuhan 3.4).
    """

    title: str | None = None
    doc_type: str | None = None
    canonical_id: str | None = None
    pasal: str | None = None
    metadata: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class FetchResult:
    """Outcome of :meth:`MCPClient.discover_for_clause`.

    - ``candidates`` — the discovery candidates returned on success (possibly
      empty if the service genuinely had no matches).
    - ``fallback`` — ``True`` when every attempt failed and the caller should
      fall back to the existing Knowledge_Base (Kebutuhan 3.10). ``candidates``
      is always empty in that case.
    - ``attempts`` — how many calls were actually issued (1..1+max_retries).
    - ``endpoint`` — the endpoint that was called (for logging/traceability).
    - ``tool`` — the discovery tool used.
    """

    candidates: tuple[CandidateDoc, ...] = ()
    fallback: bool = False
    attempts: int = 0
    endpoint: str = ""
    tool: str = ""

    @property
    def ok(self) -> bool:
        """True when discovery succeeded (no fallback)."""
        return not self.fallback


@dataclass(frozen=True, slots=True)
class PasalReadResult:
    """Per-item result of reading a Pasal (Kebutuhan 3.4, 3.6).

    ``baca_isi_pasal_batch`` may partially succeed, so each read is reported
    individually with an ``ok`` / ``data`` / ``error`` shape. Callers MUST use
    only items with ``ok=True`` as a source of norm text (Kebutuhan 3.6); a
    failed item carries a human-readable ``error`` and no ``data``.

    - ``regulation_id`` / ``pasal`` — the tool-provided ref that was read.
    - ``ok`` — whether this Pasal was read successfully.
    - ``data`` — the read payload (norm text + metadata) when ``ok``; else ``None``.
    - ``error`` — a short reason when not ``ok``; else ``None``.
    """

    regulation_id: str
    pasal: str
    ok: bool
    data: Mapping[str, Any] | None = None
    error: str | None = None


# ---------------------------------------------------------------------------
# Response parsing
# ---------------------------------------------------------------------------


def _as_mapping(value: Any) -> Mapping[str, Any] | None:
    return value if isinstance(value, Mapping) else None


def _parse_discovery_candidates(
    result: Mapping[str, Any] | None,
) -> tuple[CandidateDoc, ...]:
    """Parse a discovery tool result into raw :class:`CandidateDoc` records.

    Tolerates the documented aturan.org discovery shapes:

    - ``cari_peraturan_terkait`` → ``{"groups": [{regulation..., "semantic_hit_pasals": [...]}]}``
    - ``cari_pasal_terkait`` → ``{"results"|"pasals"|"items": [{regulation_id, pasal, ...}]}``
    - ``cari_judul_peraturan`` → ``{"results"|"regulations": [{regulation_id, ...}]}``

    Every entry keeps its full ``metadata`` so Task 7.3 can inspect the
    structured fields. An unknown / empty result yields no candidates rather
    than raising — the call still *succeeded*, it simply returned nothing.
    """
    if not result:
        return ()

    candidates: list[CandidateDoc] = []

    # Regulation discovery: groups with nested semantic Pasal hits.
    groups = result.get("groups")
    if isinstance(groups, (list, tuple)):
        for group in groups:
            group_map = _as_mapping(group)
            if group_map is None:
                continue
            reg_id = _coerce_regulation_id(
                group_map.get("regulation_id") or group_map.get("id")
            )
            base_meta = {k: v for k, v in group_map.items() if k != "semantic_hit_pasals"}
            # The regulation itself is a candidate.
            candidates.append(
                CandidateDoc(
                    title=group_map.get("title") or group_map.get("judul"),
                    doc_type="regulation",
                    canonical_id=reg_id,
                    metadata=dict(base_meta),
                )
            )
            # Each semantic Pasal hit is a (preview) candidate Pasal.
            for hit in group_map.get("semantic_hit_pasals") or []:
                hit_map = _as_mapping(hit)
                if hit_map is None:
                    continue
                candidates.append(_pasal_candidate(hit_map, default_reg_id=reg_id))

    # Flat Pasal / regulation discovery lists.
    for list_key in ("results", "pasals", "regulations", "candidates", "documents", "items"):
        raw_list = result.get(list_key)
        if not isinstance(raw_list, (list, tuple)):
            continue
        for item in raw_list:
            item_map = _as_mapping(item)
            if item_map is None:
                continue
            candidates.append(_pasal_candidate(item_map, default_reg_id=None))

    return tuple(candidates)


def _pasal_candidate(
    item: Mapping[str, Any], *, default_reg_id: str | None
) -> CandidateDoc:
    """Build a :class:`CandidateDoc` from a discovery list / Pasal-hit entry."""
    reg_id = _coerce_regulation_id(
        item.get("regulation_id") or item.get("id") or item.get("canonical_id")
    )
    pasal_raw = item.get("pasal")
    pasal = None
    if pasal_raw is not None:
        try:
            pasal = normalize_pasal(str(pasal_raw))
        except FabricationError:
            pasal = None
    nested_meta = _as_mapping(item.get("metadata"))
    metadata = dict(nested_meta) if nested_meta is not None else dict(item)
    return CandidateDoc(
        title=item.get("title") or item.get("judul"),
        doc_type=item.get("type") or item.get("doc_type"),
        canonical_id=reg_id or default_reg_id,
        pasal=pasal,
        metadata=metadata,
    )


def _coerce_regulation_id(raw: Any) -> str | None:
    """Return a 6-digit ``regulation_id`` from a tool result, or ``None``.

    Only accepts a value already matching the aturan.org format — the client
    never reshapes a malformed id into a plausible one (Kebutuhan 3.5).
    """
    if raw is None:
        return None
    text = str(raw).strip()
    return text if _REGULATION_ID_RE.fullmatch(text) else None


def _auth_headers(credentials: str | None) -> dict[str, str]:
    """Build request headers from the credential reference (Kebutuhan 3.2).

    The credential is used only to populate the ``Authorization: Bearer`` header
    for the outbound MCP request; it is never logged or returned.
    """
    if not credentials:
        return {}
    return {"Authorization": f"Bearer {credentials}"}


# ---------------------------------------------------------------------------
# MCP client
# ---------------------------------------------------------------------------


class MCPClient:
    """Aturan.org MCP client wrapping the five MCP_Tool calls (design.md §3).

    Enforces the aturan.org input contract (Kebutuhan 3.3, 3.5, 3.6), the API
    Key Bearer auth without ever logging the key (Kebutuhan 3.2), and the
    resilience policy — rate limit, timeout, retry, and non-fatal fallback with
    an Audit_Log entry (Kebutuhan 3.4, 3.8, 3.10).

    The ``transport``, ``clock``, and ``sleeper`` seams make the client fully
    deterministic and offline-testable; the :class:`RateLimiter` state is shared
    across every tool call on this client instance so the ≤1 call/s cap holds
    for the account, with one batch call counting as one slot.
    """

    def __init__(
        self,
        config: ClientConfig,
        transport: McpTransport,
        *,
        clock: Clock | None = None,
        sleeper: Sleeper | None = None,
        rate_limiter: RateLimiter | None = None,
        audit_session: Session | None = None,
    ) -> None:
        self._config = config
        self._transport = transport
        self._audit_session = audit_session
        self._rate_limiter = rate_limiter or RateLimiter(
            interval_from_rate_limit(config.rate_limit),
            clock=clock,
            sleeper=sleeper,
        )
        self._headers = _auth_headers(config.credentials)

    # -- Low-level tool call (rate limit + timeout + retry) -----------------

    def _call(self, tool: str, arguments: Mapping[str, Any]) -> Mapping[str, Any]:
        """Call one MCP tool with the full resilience policy.

        Applies the per-account rate limit before each attempt (Kebutuhan 3.8),
        issues the call with the configured timeout (≤30 s), and retries up to
        ``max_retries`` times on any :class:`McpError` / timeout (Kebutuhan
        3.10). Raises :class:`McpCallFailed` (carrying the attempt count) when
        every attempt fails — discovery converts that into a non-fatal fallback;
        read surfaces a per-item error.

        The API Key is passed to the transport via the pre-built
        ``Authorization`` header only and is never part of ``arguments`` or any
        log line (Kebutuhan 3.2).
        """
        timeout = float(self._config.timeout_seconds)
        max_attempts = 1 + max(0, self._config.max_retries)
        attempts = 0
        last_error: str = "unavailable"

        for _ in range(max_attempts):
            # Enforce the per-account rate limit *before* every attempt (3.8).
            # One batch call is a single acquire → a single scheduler slot.
            self._rate_limiter.acquire()
            attempts += 1
            try:
                result = self._transport.call_tool(
                    tool,
                    dict(arguments),
                    timeout=timeout,
                )
            except McpError as exc:
                # Transport error / timeout / JSON-RPC error → retryable (3.10).
                last_error = type(exc).__name__
                continue
            return result if isinstance(result, Mapping) else {}

        # Every attempt failed: surface a structured failure the callers convert
        # into a fallback (discovery) or a per-item error (read) (3.10).
        raise McpCallFailed(tool=tool, attempts=attempts, reason=last_error)

    # -- Discovery tools (DISCOVER) -----------------------------------------

    def cari_peraturan_terkait(
        self, query: str, *, top_k: int = PERATURAN_TOP_K_DEFAULT
    ) -> Mapping[str, Any]:
        """Regulation discovery (Kebutuhan 3.3). Query validated (≥3 words).

        The aturan.org server requires ``top_k`` in [50, 200]; the value is
        clamped so an out-of-range request is never rejected at the server.
        """
        top_k = _clamp(top_k, PERATURAN_TOP_K_MIN, PERATURAN_TOP_K_MAX)
        return self._call(
            TOOL_CARI_PERATURAN,
            {"query": validate_query(query), "top_k": top_k},
        )

    def cari_pasal_terkait(
        self, query: str, *, top_k: int = PASAL_TOP_K_DEFAULT
    ) -> Mapping[str, Any]:
        """Norm (Pasal) discovery (Kebutuhan 3.3). Query validated (≥3 words).

        The aturan.org server requires ``top_k`` >= 8; the value is clamped so
        a too-small request is never rejected at the server.
        """
        top_k = _clamp(top_k, PASAL_TOP_K_MIN, PASAL_TOP_K_MAX)
        return self._call(
            TOOL_CARI_PASAL,
            {"query": validate_query(query), "top_k": top_k},
        )

    def cari_judul_peraturan(
        self, query: str, *, top_k: int = PASAL_TOP_K_DEFAULT, sort: str = "relevance"
    ) -> Mapping[str, Any]:
        """Identity resolution by title (Kebutuhan 3.3). Query validated (≥3 words)."""
        if sort not in _VALID_SORTS:
            raise ValidationError(
                f"sort tidak valid: {sort!r} (pilih dari {sorted(_VALID_SORTS)})"
            )
        top_k = _clamp(top_k, PASAL_TOP_K_MIN, PASAL_TOP_K_MAX)
        return self._call(
            TOOL_CARI_JUDUL,
            {"query": validate_query(query), "top_k": top_k, "sort": sort},
        )

    # -- Read tools (READ — read-before-cite) -------------------------------

    def baca_isi_pasal(self, regulation_id: str, pasal: str) -> Mapping[str, Any]:
        """Read one Pasal's full norm text (Kebutuhan 3.4, 3.5).

        ``regulation_id`` / ``pasal`` are normalised + format-validated; a
        malformed / fabricated identifier raises :class:`FabricationError`
        *before* any call.
        """
        reg = normalize_regulation_id(regulation_id)
        pas = normalize_pasal(pasal)
        return self._call(TOOL_BACA_PASAL, {"regulation_id": reg, "pasal": pas})

    def baca_isi_pasal_batch(
        self,
        items: Sequence[Mapping[str, Any] | tuple[str, str] | PasalRef],
    ) -> Mapping[str, Any]:
        """Read up to 20 Pasal in one call (Kebutuhan 3.6).

        Items are normalised + validated (≤20, no duplicates). Returns the raw
        batch result; use :meth:`read_pasal_batch` for the per-item
        :class:`PasalReadResult` projection.
        """
        normalized = normalize_batch_items(items)
        payload = [
            {"regulation_id": ref.regulation_id, "pasal": ref.pasal}
            for ref in normalized
        ]
        return self._call(TOOL_BACA_PASAL_BATCH, {"items": payload})

    # -- High-level workflow API --------------------------------------------

    def discover_for_clause(
        self,
        clause_context: ClauseContext,
        *,
        tool: str = TOOL_CARI_PASAL,
        top_k: int = PASAL_TOP_K_DEFAULT,
        prefix: str | None = None,
    ) -> FetchResult:
        """Discover candidate regulations / Pasal for a Clause (Kebutuhan 3.3, 3.10).

        ``prefix`` is prepended to the query (see :meth:`ClauseContext.build_query`),
        e.g. for the regional discovery of the contract parties' domicile.

        Builds a semantic query from ``clause_context`` (≥3 words, 1–2000 chars)
        and calls the chosen discovery tool. On success returns the parsed
        candidates (each carrying its tool-provided ``regulation_id`` when
        present — the only legitimate source, Kebutuhan 3.5). On repeated failure
        it does **not** raise: it returns ``FetchResult(fallback=True)`` so the
        Analysis_Engine continues on the existing Knowledge_Base, and records the
        failure to the Audit_Log (endpoint + tool + attempts, never the API Key)
        when an ``audit_session`` was provided (Kebutuhan 3.10).
        """
        if tool not in (TOOL_CARI_PERATURAN, TOOL_CARI_PASAL, TOOL_CARI_JUDUL):
            raise ValidationError(f"tool discovery tidak valid: {tool!r}")

        query = validate_query(clause_context.build_query(prefix))
        try:
            if tool == TOOL_CARI_PERATURAN:
                result = self.cari_peraturan_terkait(query, top_k=top_k)
            elif tool == TOOL_CARI_JUDUL:
                result = self.cari_judul_peraturan(query, top_k=top_k)
            else:
                result = self.cari_pasal_terkait(query, top_k=top_k)
        except McpCallFailed as failure:
            # Repeated failure → non-fatal fallback + audit (Kebutuhan 3.10).
            if self._audit_session is not None:
                _log_call_failure(
                    self._audit_session,
                    endpoint=self._config.endpoint,
                    tool=tool,
                    attempts=failure.attempts,
                )
            return FetchResult(
                candidates=(),
                fallback=True,
                attempts=failure.attempts,
                endpoint=self._config.endpoint,
                tool=tool,
            )
        except McpInsufficientCreditError as credit:
            # Out of Aturan.org credit: non-fatal, but record the real cause so
            # it is not mistaken for "no relevant regulation" (Kebutuhan 3.10).
            if self._audit_session is not None:
                _log_call_failure(
                    self._audit_session,
                    endpoint=self._config.endpoint,
                    tool=tool,
                    attempts=1,
                    reason=f"insufficient_credit: {credit.server_message}",
                )
            return FetchResult(
                candidates=(),
                fallback=True,
                attempts=1,
                endpoint=self._config.endpoint,
                tool=tool,
            )

        return FetchResult(
            candidates=_parse_discovery_candidates(result),
            fallback=False,
            attempts=1,
            endpoint=self._config.endpoint,
            tool=tool,
        )

    def read_pasal(self, regulation_id: str, pasal: str) -> PasalReadResult:
        """Read one Pasal, returning a per-item result (Kebutuhan 3.4, 3.6).

        Normalises + validates the ref first (no-fabrication, Kebutuhan 3.5). A
        repeated transport failure is surfaced as ``ok=False`` with an ``error``
        and logged to the Audit_Log (when a session was supplied) rather than
        raising, so a single unreadable Pasal does not abort the caller.
        """
        reg = normalize_regulation_id(regulation_id)
        pas = normalize_pasal(pasal)
        try:
            result = self._call(TOOL_BACA_PASAL, {"regulation_id": reg, "pasal": pas})
        except McpCallFailed as failure:
            if self._audit_session is not None:
                _log_call_failure(
                    self._audit_session,
                    endpoint=self._config.endpoint,
                    tool=TOOL_BACA_PASAL,
                    attempts=failure.attempts,
                )
            return PasalReadResult(
                regulation_id=reg,
                pasal=pas,
                ok=False,
                error=f"mcp_unavailable:{failure.reason}",
            )
        except McpInsufficientCreditError as credit:
            if self._audit_session is not None:
                _log_call_failure(
                    self._audit_session,
                    endpoint=self._config.endpoint,
                    tool=TOOL_BACA_PASAL,
                    attempts=1,
                    reason=f"insufficient_credit: {credit.server_message}",
                )
            return PasalReadResult(
                regulation_id=reg, pasal=pas, ok=False, error="insufficient_credit"
            )
        return _parse_single_read(reg, pas, result)

    def read_pasal_batch(
        self,
        items: Sequence[Mapping[str, Any] | tuple[str, str] | PasalRef],
    ) -> list[PasalReadResult]:
        """Read up to 20 Pasal, returning per-item results (Kebutuhan 3.6).

        Items are normalised + validated (≤20 items, no duplicate
        ``(regulation_id, pasal)`` after normalisation). The batch result MAY
        partially succeed: each returned :class:`PasalReadResult` carries its own
        ``ok`` / ``data`` / ``error`` and callers MUST use only ``ok=True`` items
        as norm text. A repeated transport failure for the whole batch is
        surfaced as a failed result per requested item (and logged), not raised.
        """
        normalized = normalize_batch_items(items)
        payload = [
            {"regulation_id": ref.regulation_id, "pasal": ref.pasal}
            for ref in normalized
        ]
        try:
            result = self._call(TOOL_BACA_PASAL_BATCH, {"items": payload})
        except McpCallFailed as failure:
            if self._audit_session is not None:
                _log_call_failure(
                    self._audit_session,
                    endpoint=self._config.endpoint,
                    tool=TOOL_BACA_PASAL_BATCH,
                    attempts=failure.attempts,
                )
            return [
                PasalReadResult(
                    regulation_id=ref.regulation_id,
                    pasal=ref.pasal,
                    ok=False,
                    error=f"mcp_unavailable:{failure.reason}",
                )
                for ref in normalized
            ]
        except McpInsufficientCreditError as credit:
            if self._audit_session is not None:
                _log_call_failure(
                    self._audit_session,
                    endpoint=self._config.endpoint,
                    tool=TOOL_BACA_PASAL_BATCH,
                    attempts=1,
                    reason=f"insufficient_credit: {credit.server_message}",
                )
            return [
                PasalReadResult(
                    regulation_id=ref.regulation_id,
                    pasal=ref.pasal,
                    ok=False,
                    error="insufficient_credit",
                )
                for ref in normalized
            ]
        return _parse_batch_read(normalized, result)


# ---------------------------------------------------------------------------
# Failure signalling + read-result parsing
# ---------------------------------------------------------------------------


class McpCallFailed(Exception):
    """Internal signal that an MCP tool call exhausted its retry budget.

    Carries the tool, the attempt count, and a short reason so the caller can
    convert it into a non-fatal discovery fallback or a per-item read error and
    record it to the Audit_Log (Kebutuhan 3.10).
    """

    def __init__(self, *, tool: str, attempts: int, reason: str) -> None:
        self.tool = tool
        self.attempts = attempts
        self.reason = reason
        super().__init__(f"MCP tool {tool!r} failed after {attempts} attempt(s)")


def _parse_single_read(
    regulation_id: str, pasal: str, result: Mapping[str, Any] | None
) -> PasalReadResult:
    """Project a ``baca_isi_pasal`` result into a :class:`PasalReadResult`.

    A result carrying an explicit ``ok``/``error`` is honoured; otherwise a
    non-empty payload with a norm-text field is treated as a success, and an
    empty / absent payload as a (non-fatal) miss.
    """
    if not result:
        return PasalReadResult(
            regulation_id=regulation_id, pasal=pasal, ok=False, error="empty_result"
        )
    if result.get("ok") is False or result.get("error"):
        return PasalReadResult(
            regulation_id=regulation_id,
            pasal=pasal,
            ok=False,
            error=str(result.get("error") or "not_found"),
        )
    data = _as_mapping(result.get("data")) or dict(result)
    has_text = any(
        isinstance(data.get(k), str) and data.get(k)
        for k in ("text", "isi", "bunyi", "content", "body")
    )
    if not has_text and "data" not in result:
        return PasalReadResult(
            regulation_id=regulation_id, pasal=pasal, ok=False, error="no_norm_text"
        )
    return PasalReadResult(
        regulation_id=regulation_id, pasal=pasal, ok=True, data=dict(data)
    )


def _parse_batch_read(
    requested: Sequence[PasalRef], result: Mapping[str, Any] | None
) -> list[PasalReadResult]:
    """Project a ``baca_isi_pasal_batch`` result into per-item results (Kebutuhan 3.6).

    Correlates each returned item back to its requested ref by
    ``(regulation_id, pasal)``. A requested item with no corresponding entry in
    the response is reported as a failure. Each entry's own ``ok`` / ``error``
    is honoured so partial success is preserved.
    """
    by_key: dict[tuple[str, str], Mapping[str, Any]] = {}
    if result:
        raw_items = result.get("items") or result.get("results") or []
        if isinstance(raw_items, (list, tuple)):
            for entry in raw_items:
                entry_map = _as_mapping(entry)
                if entry_map is None:
                    continue
                reg = _coerce_regulation_id(entry_map.get("regulation_id"))
                pasal_raw = entry_map.get("pasal")
                try:
                    pasal = normalize_pasal(str(pasal_raw)) if pasal_raw else None
                except FabricationError:
                    pasal = None
                if reg is not None and pasal is not None:
                    by_key[(reg, pasal)] = entry_map

    out: list[PasalReadResult] = []
    for ref in requested:
        entry = by_key.get((ref.regulation_id, ref.pasal))
        if entry is None:
            out.append(
                PasalReadResult(
                    regulation_id=ref.regulation_id,
                    pasal=ref.pasal,
                    ok=False,
                    error="missing_in_response",
                )
            )
            continue
        out.append(
            _parse_single_read(ref.regulation_id, ref.pasal, entry)
        )
    return out


def _log_call_failure(
    session: Session,
    *,
    endpoint: str,
    tool: str,
    attempts: int,
    reason: str | None = None,
) -> None:
    """Record an MCP call failure to the Audit_Log (Kebutuhan 3.10).

    The entry carries the endpoint, the tool, the number of attempts, and an
    optional ``reason`` (e.g. ``insufficient_credit: ...``) — never the API Key
    value. It is appended and committed within the given session so the failure
    is durably recorded independently of the caller's own work.
    """
    new_value: dict[str, Any] = {
        "endpoint": endpoint,
        "tool": tool,
        "attempts": attempts,
        "outcome": "fallback",
    }
    if reason is not None:
        new_value["reason"] = reason
    append(
        session,
        AuditLogEntry(
            event_type=_MCP_CALL_FAILED_EVENT,
            actor=Actor(component=_ACTOR_COMPONENT),
            resource_ref=f"legal_knowledge_api:{endpoint}",
            new_value=new_value,
        ),
    )
    session.commit()


__all__ = [
    "MAX_BATCH_ITEMS",
    "TOOL_BACA_PASAL",
    "TOOL_BACA_PASAL_BATCH",
    "TOOL_CARI_JUDUL",
    "TOOL_CARI_PASAL",
    "TOOL_CARI_PERATURAN",
    "CandidateDoc",
    "ClauseContext",
    "ClientConfig",
    "Clock",
    "FabricationError",
    "FetchResult",
    "MCPClient",
    "McpCallFailed",
    "McpError",
    "McpInsufficientCreditError",
    "McpTimeoutError",
    "McpTransport",
    "PasalReadResult",
    "PasalRef",
    "RateLimiter",
    "Sleeper",
    "ValidationError",
    "interval_from_rate_limit",
    "normalize_batch_items",
    "normalize_pasal",
    "normalize_regulation_id",
    "validate_query",
]
