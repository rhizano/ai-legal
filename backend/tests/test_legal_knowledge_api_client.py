"""Tests for the Legal_Knowledge_API MCP client (Task 7.2).

Covers ``app.services.legal_knowledge_api_client`` — the Aturan.org **MCP
client** the Analysis_Engine uses to *discover* and *read* regulations / Pasal
for a Clause (MCP over Streamable HTTP, API Key Bearer auth).

Requirements under test (Task 7.2 → Kebutuhan 3.3, 3.4, 3.5, 3.6, 3.8, 3.10)
----------------------------------------------------------------------------
- **3.3** — discovery query must have ≥3 words and be 1–2000 chars; the five
  MCP_Tool wrappers forward the validated query and return parsed candidates.
- **3.4 / read-before-cite** — ``read_pasal`` / ``read_pasal_batch`` read full
  norm text; the batch result is per-item (``ok`` / ``data`` / ``error``) and
  may partially succeed.
- **3.5 / no-fabrication** — ``regulation_id`` must be exactly 6 digits and
  ``pasal`` ``^[0-9]+[A-Z]{0,3}$``; malformed identifiers are rejected, not
  guessed; identifiers are normalised (strip / uppercase).
- **3.6** — ``baca_isi_pasal_batch`` accepts ≤20 items, rejects duplicates after
  normalisation, and reports per-item success.
- **3.8** — the rate limiter spaces successive calls by the configured minimum
  interval (default ≤1 call / s); the configured timeout (≤30 s) is passed to
  the transport on every call; one batch call is a single slot.
- **3.10** — on error / timeout the client retries exactly up to ``max_retries``
  times, then discovery falls back (``fallback=True``, no exception) and the
  failure is recorded to the Audit_Log — without ever leaking the API Key.

Environment note
----------------
These tests do NOT touch the network, a clock, or real sleep: the MCP transport,
clock, and sleeper seams are all injected with fakes. The Audit_Log is exercised
with the same lightweight fake ``Session`` used by the Task 7.1 config tests, so
no PostgreSQL instance is required.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from typing import Any

import pytest

from app.models.audit_log import AuditLog
from app.services.legal_knowledge_api_client import (
    TOOL_BACA_PASAL,
    TOOL_BACA_PASAL_BATCH,
    TOOL_CARI_PASAL,
    TOOL_CARI_PERATURAN,
    CandidateDoc,
    ClauseContext,
    ClientConfig,
    FabricationError,
    FetchResult,
    MCPClient,
    McpError,
    McpTimeoutError,
    PasalReadResult,
    PasalRef,
    RateLimiter,
    ValidationError,
    interval_from_rate_limit,
    normalize_batch_items,
    normalize_pasal,
    normalize_regulation_id,
    validate_query,
)

_SECRET = "vault://legal-knowledge-api/prod#api-key"
_ENDPOINT = "https://mcp.aturan.org/mcp"


# ---------------------------------------------------------------------------
# Test doubles
# ---------------------------------------------------------------------------


class _FakeSession:
    """Records add/flush/commit; simulates server-generated UUID ids on flush."""

    def __init__(self) -> None:
        self.added: list[object] = []
        self.flushed = 0
        self.committed = 0

    def add(self, obj: object) -> None:
        self.added.append(obj)

    def flush(self) -> None:
        self.flushed += 1
        for obj in self.added:
            if getattr(obj, "id", None) is None:
                obj.id = uuid.uuid4()

    def commit(self) -> None:
        self.committed += 1

    @property
    def audit_entries(self) -> list[AuditLog]:
        return [o for o in self.added if isinstance(o, AuditLog)]


class _FakeClock:
    """A controllable monotonic clock; time only advances when told to."""

    def __init__(self, start: float = 0.0) -> None:
        self.now = float(start)

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class _FakeSleeper:
    """Records sleep calls and advances a bound clock instead of really waiting."""

    def __init__(self, clock: _FakeClock | None = None) -> None:
        self.calls: list[float] = []
        self._clock = clock

    def __call__(self, seconds: float) -> None:
        self.calls.append(seconds)
        if self._clock is not None:
            self._clock.advance(seconds)


class _FakeTransport:
    """Programmable MCP transport seam.

    ``outcomes`` is a list consumed one per tool call; each item is either a
    mapping (the decoded tool result to return) or an exception instance to
    raise. Records every call so tests can assert the attempt count, the tool,
    the arguments, and the timeout used.
    """

    def __init__(self, outcomes: list[Any]) -> None:
        self._outcomes = list(outcomes)
        self.calls: list[dict[str, Any]] = []

    def call_tool(
        self,
        tool: str,
        arguments: Mapping[str, Any],
        *,
        timeout: float,
    ) -> Mapping[str, Any]:
        self.calls.append({"tool": tool, "arguments": dict(arguments), "timeout": timeout})
        if not self._outcomes:
            raise AssertionError("transport called more times than programmed")
        outcome = self._outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    @property
    def attempts(self) -> int:
        return len(self.calls)


def _config(**overrides: Any) -> ClientConfig:
    base: dict[str, Any] = {
        "endpoint": _ENDPOINT,
        "credentials": _SECRET,
        "rate_limit": 1.0,  # ≤1 call / s
        "timeout_seconds": 30,
        "max_retries": 3,
    }
    base.update(overrides)
    return ClientConfig(**base)


def _client(
    transport: _FakeTransport,
    *,
    config: ClientConfig | None = None,
    clock: _FakeClock | None = None,
    sleeper: _FakeSleeper | None = None,
    audit_session: _FakeSession | None = None,
) -> MCPClient:
    clock = clock or _FakeClock()
    sleeper = sleeper or _FakeSleeper(clock)
    return MCPClient(
        config or _config(),
        transport,
        clock=clock,
        sleeper=sleeper,
        audit_session=audit_session,
    )


def _clause() -> ClauseContext:
    return ClauseContext(
        text="Para Pihak wajib menjaga kerahasiaan informasi rahasia.",
        clause_type="Confidentiality",
        clause_id="clause-1",
    )


# ===========================================================================
# interval_from_rate_limit
# ===========================================================================


@pytest.mark.parametrize(
    ("rps", "expected"),
    [(1.0, 1.0), (0.5, 2.0), (2.0, 0.5), (0.0, 0.0), (-1.0, 0.0)],
)
def test_interval_from_rate_limit(rps, expected):
    assert interval_from_rate_limit(rps) == expected


# ===========================================================================
# Input validation (Kebutuhan 3.3, 3.5, 3.6)
# ===========================================================================


def test_validate_query_accepts_three_words():
    assert validate_query("  kerahasiaan informasi rahasia  ") == (
        "kerahasiaan informasi rahasia"
    )


@pytest.mark.parametrize("query", ["", "satu dua", "   kata   "])
def test_validate_query_rejects_fewer_than_three_words(query):
    with pytest.raises(ValidationError):
        validate_query(query)


def test_validate_query_rejects_over_2000_chars():
    long_query = " ".join(["kata"] * 700)  # > 2000 chars
    with pytest.raises(ValidationError):
        validate_query(long_query)


def test_normalize_regulation_id_strips_and_requires_six_digits():
    assert normalize_regulation_id("  123456 ") == "123456"


@pytest.mark.parametrize("bad", ["12345", "1234567", "12a456", "uu-11-2008", ""])
def test_normalize_regulation_id_rejects_non_six_digit(bad):
    with pytest.raises(FabricationError):
        normalize_regulation_id(bad)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [(" 28 ", "28"), ("28a", "28A"), ("12ABC", "12ABC"), ("5", "5")],
)
def test_normalize_pasal_strips_spaces_and_uppercases(raw, expected):
    assert normalize_pasal(raw) == expected


@pytest.mark.parametrize("bad", ["", "A28", "28ABCD", "28-1", "pasal 28"])
def test_normalize_pasal_rejects_bad_format(bad):
    with pytest.raises(FabricationError):
        normalize_pasal(bad)


def test_normalize_batch_items_accepts_mapping_tuple_and_ref():
    items = normalize_batch_items(
        [
            {"regulation_id": "123456", "pasal": "28a"},
            ("654321", "5"),
            PasalRef(regulation_id="111111", pasal="1"),
        ]
    )
    assert [(i.regulation_id, i.pasal) for i in items] == [
        ("123456", "28A"),
        ("654321", "5"),
        ("111111", "1"),
    ]


def test_normalize_batch_items_rejects_empty():
    with pytest.raises(ValidationError):
        normalize_batch_items([])


def test_normalize_batch_items_rejects_over_twenty():
    items = [{"regulation_id": f"{i:06d}", "pasal": "1"} for i in range(21)]
    with pytest.raises(ValidationError):
        normalize_batch_items(items)


def test_normalize_batch_items_rejects_duplicates_after_normalization():
    with pytest.raises(ValidationError):
        normalize_batch_items(
            [
                {"regulation_id": "123456", "pasal": "28a"},
                {"regulation_id": " 123456 ", "pasal": "28A"},
            ]
        )


# ===========================================================================
# RateLimiter (Kebutuhan 3.8)
# ===========================================================================


def test_rate_limiter_first_acquire_does_not_sleep():
    clock = _FakeClock()
    sleeper = _FakeSleeper(clock)
    limiter = RateLimiter(1.0, clock=clock, sleeper=sleeper)
    assert limiter.acquire() == 0.0
    assert sleeper.calls == []


def test_rate_limiter_second_immediate_acquire_sleeps_full_interval():
    clock = _FakeClock()
    sleeper = _FakeSleeper(clock)
    limiter = RateLimiter(1.0, clock=clock, sleeper=sleeper)

    limiter.acquire()  # t=0, no wait
    slept = limiter.acquire()  # immediately again → must wait the full 1 s

    assert slept == 1.0
    assert sleeper.calls == [1.0]


def test_rate_limiter_partial_elapsed_sleeps_remaining_only():
    clock = _FakeClock()
    sleeper = _FakeSleeper(clock)
    limiter = RateLimiter(2.0, clock=clock, sleeper=sleeper)

    limiter.acquire()  # t=0
    clock.advance(0.5)  # 0.5 s elapsed naturally
    slept = limiter.acquire()  # should only wait the remaining 1.5 s

    assert slept == pytest.approx(1.5)
    assert sleeper.calls == [pytest.approx(1.5)]


def test_rate_limiter_enough_elapsed_does_not_sleep():
    clock = _FakeClock()
    sleeper = _FakeSleeper(clock)
    limiter = RateLimiter(2.0, clock=clock, sleeper=sleeper)

    limiter.acquire()
    clock.advance(5.0)  # more than the interval has passed
    assert limiter.acquire() == 0.0
    assert sleeper.calls == []


# ===========================================================================
# Discovery (Kebutuhan 3.3, 3.5) + auth + timeout (3.2, 3.8)
# ===========================================================================


def test_cari_pasal_terkait_forwards_validated_query_auth_and_timeout():
    transport = _FakeTransport([{"results": []}])
    client = _client(transport, config=_config(timeout_seconds=30))

    client.cari_pasal_terkait("kerahasiaan informasi rahasia", top_k=10)

    call = transport.calls[0]
    assert call["tool"] == TOOL_CARI_PASAL
    assert call["arguments"]["query"] == "kerahasiaan informasi rahasia"
    assert call["arguments"]["top_k"] == 10
    # Timeout configured from config (≤30 s) is applied on every call (3.8).
    assert call["timeout"] == 30.0
    # The API Key is NEVER part of the tool arguments (3.2).
    assert _SECRET not in str(call["arguments"])


def test_discovery_rejects_query_with_too_few_words_before_any_call():
    transport = _FakeTransport([])  # must never be called
    client = _client(transport)
    with pytest.raises(ValidationError):
        client.cari_pasal_terkait("satu dua")
    assert transport.attempts == 0


def test_discover_for_clause_parses_pasal_candidates_with_regulation_id():
    result = {
        "results": [
            {"regulation_id": "011208", "pasal": "28a", "title": "UU ITE"},
            {"regulation_id": "bogus", "pasal": "5"},  # malformed id → dropped
        ]
    }
    transport = _FakeTransport([result])
    client = _client(transport)

    fetch = client.discover_for_clause(_clause())

    assert isinstance(fetch, FetchResult)
    assert fetch.ok is True
    assert fetch.fallback is False
    assert fetch.tool == TOOL_CARI_PASAL
    assert fetch.attempts == 1
    first = fetch.candidates[0]
    assert isinstance(first, CandidateDoc)
    assert first.canonical_id == "011208"  # only tool-provided id used (3.5)
    assert first.pasal == "28A"  # normalised (3.5)
    # The malformed regulation_id is not reshaped into a fake id (3.5).
    assert fetch.candidates[1].canonical_id is None


def test_discover_for_clause_parses_regulation_groups_with_semantic_hits():
    result = {
        "groups": [
            {
                "regulation_id": "011208",
                "title": "UU No. 11 Tahun 2008",
                "semantic_hit_pasals": [{"pasal": "28A"}, {"pasal": "27"}],
            }
        ]
    }
    transport = _FakeTransport([result])
    client = _client(transport)

    fetch = client.discover_for_clause(_clause(), tool=TOOL_CARI_PERATURAN)

    # The regulation + its two semantic Pasal hits become candidates.
    assert fetch.tool == TOOL_CARI_PERATURAN
    assert len(fetch.candidates) == 3
    assert fetch.candidates[0].doc_type == "regulation"
    assert fetch.candidates[0].canonical_id == "011208"
    # Pasal hits inherit the group's regulation_id (3.5).
    assert fetch.candidates[1].canonical_id == "011208"
    assert fetch.candidates[1].pasal == "28A"


def test_discover_for_clause_parses_items_from_aturan_org_response():
    """Test that Aturan.org's "items" key is recognized (not just "results")."""
    result = {
        "items": [
            {"regulation_id": "011208", "pasal": "28a", "title": "UU ITE"},
            {"regulation_id": "011209", "pasal": "29", "title": "UU ITE Amended"},
        ]
    }
    transport = _FakeTransport([result])
    client = _client(transport)

    fetch = client.discover_for_clause(_clause())

    assert isinstance(fetch, FetchResult)
    assert fetch.ok is True
    assert fetch.fallback is False
    assert len(fetch.candidates) == 2
    assert fetch.candidates[0].canonical_id == "011208"
    assert fetch.candidates[0].pasal == "28A"
    assert fetch.candidates[1].canonical_id == "011209"
    assert fetch.candidates[1].pasal == "29"


def test_cari_judul_rejects_invalid_sort():
    transport = _FakeTransport([])
    client = _client(transport)
    with pytest.raises(ValidationError):
        client.cari_judul_peraturan("kerahasiaan informasi rahasia", sort="weird")
    assert transport.attempts == 0


# ===========================================================================
# Read-before-cite (Kebutuhan 3.4, 3.5, 3.6)
# ===========================================================================


def test_read_pasal_rejects_fabricated_identifier_before_any_call():
    transport = _FakeTransport([])  # must never be called
    client = _client(transport)
    with pytest.raises(FabricationError):
        client.read_pasal("12345", "28")  # 5-digit id → fabrication guard (3.5)
    assert transport.attempts == 0


def test_read_pasal_returns_ok_with_norm_text():
    transport = _FakeTransport(
        [{"data": {"pasal": "28A", "text": "Setiap orang ..."}}]
    )
    client = _client(transport)

    read = client.read_pasal("011208", "28a")

    assert isinstance(read, PasalReadResult)
    assert read.ok is True
    assert read.regulation_id == "011208"
    assert read.pasal == "28A"  # normalised (3.5)
    assert read.data["text"].startswith("Setiap orang")
    assert transport.calls[0]["tool"] == TOOL_BACA_PASAL


def test_read_pasal_batch_is_per_item_and_partially_succeeds():
    # One item reads fine; the other is reported failed by the server (3.6).
    result = {
        "items": [
            {"regulation_id": "011208", "pasal": "28A", "data": {"text": "bunyi"}},
            {"regulation_id": "654321", "pasal": "5", "ok": False, "error": "not_found"},
        ]
    }
    transport = _FakeTransport([result])
    client = _client(transport)

    reads = client.read_pasal_batch(
        [
            {"regulation_id": "011208", "pasal": "28a"},
            {"regulation_id": "654321", "pasal": "5"},
        ]
    )

    assert [r.ok for r in reads] == [True, False]
    assert reads[0].data["text"] == "bunyi"
    assert reads[1].error == "not_found"
    # One batch call → a single transport call / slot (3.8).
    assert transport.attempts == 1
    assert transport.calls[0]["tool"] == TOOL_BACA_PASAL_BATCH


def test_read_pasal_batch_missing_item_in_response_is_failure():
    # The server returns only one of the two requested items.
    result = {"items": [{"regulation_id": "011208", "pasal": "28A", "data": {"text": "x"}}]}
    transport = _FakeTransport([result])
    client = _client(transport)

    reads = client.read_pasal_batch(
        [
            {"regulation_id": "011208", "pasal": "28A"},
            {"regulation_id": "654321", "pasal": "5"},
        ]
    )
    assert reads[0].ok is True
    assert reads[1].ok is False
    assert reads[1].error == "missing_in_response"


def test_read_pasal_batch_rejects_over_twenty_before_any_call():
    transport = _FakeTransport([])
    client = _client(transport)
    items = [{"regulation_id": f"{i:06d}", "pasal": "1"} for i in range(21)]
    with pytest.raises(ValidationError):
        client.read_pasal_batch(items)
    assert transport.attempts == 0


# ===========================================================================
# Resilience: retry + fallback + audit (Kebutuhan 3.8, 3.10)
# ===========================================================================


def test_discover_timeout_retries_up_to_max_then_fallback_and_audits():
    # Every attempt times out → 1 + max_retries(3) = 4 attempts, then fallback.
    outcomes = [McpTimeoutError("timed out")] * 4
    transport = _FakeTransport(outcomes)
    session = _FakeSession()
    client = _client(transport, config=_config(max_retries=3), audit_session=session)

    fetch = client.discover_for_clause(_clause())

    # No fatal error; fallback signalled so the caller uses the Knowledge_Base.
    assert fetch.fallback is True
    assert fetch.candidates == ()
    assert fetch.attempts == 4
    assert transport.attempts == 4

    # Failure recorded to the Audit_Log without leaking the API Key (3.10).
    assert len(session.audit_entries) == 1
    entry = session.audit_entries[0]
    assert entry.event_type == "legal_knowledge_api.mcp_call_failed"
    assert entry.new_value["endpoint"] == _ENDPOINT
    assert entry.new_value["tool"] == TOOL_CARI_PASAL
    assert entry.new_value["attempts"] == 4
    assert _SECRET not in str(entry.new_value)
    assert _SECRET not in str(entry.resource_ref)
    assert session.committed == 1


def test_discover_transport_error_then_success_recovers():
    outcomes = [
        McpError("connection refused"),
        {"results": [{"regulation_id": "011208", "pasal": "1", "title": "OK"}]},
    ]
    transport = _FakeTransport(outcomes)
    client = _client(transport)

    fetch = client.discover_for_clause(_clause())

    assert fetch.fallback is False
    # discover_for_clause reports attempts=1 on success (one successful call).
    assert transport.attempts == 2
    assert len(fetch.candidates) == 1
    assert fetch.candidates[0].title == "OK"


def test_discover_fallback_without_audit_session_does_not_raise():
    transport = _FakeTransport([McpTimeoutError("t")] * 4)
    client = _client(transport, config=_config(max_retries=3), audit_session=None)
    fetch = client.discover_for_clause(_clause())
    assert fetch.fallback is True
    assert fetch.attempts == 4


def test_zero_retries_single_attempt_then_fallback():
    transport = _FakeTransport([McpTimeoutError("t")])
    client = _client(transport, config=_config(max_retries=0))
    fetch = client.discover_for_clause(_clause())
    assert fetch.fallback is True
    assert fetch.attempts == 1


def test_read_pasal_failure_is_non_fatal_per_item_and_audits():
    transport = _FakeTransport([McpTimeoutError("t")] * 4)
    session = _FakeSession()
    client = _client(transport, config=_config(max_retries=3), audit_session=session)

    read = client.read_pasal("011208", "28A")

    assert read.ok is False
    assert read.error.startswith("mcp_unavailable")
    assert len(session.audit_entries) == 1
    assert session.audit_entries[0].new_value["tool"] == TOOL_BACA_PASAL


def test_read_batch_failure_marks_all_requested_items_failed():
    transport = _FakeTransport([McpError("boom")] * 4)
    client = _client(transport, config=_config(max_retries=3))

    reads = client.read_pasal_batch(
        [{"regulation_id": "011208", "pasal": "28A"}, {"regulation_id": "654321", "pasal": "5"}]
    )
    assert all(r.ok is False for r in reads)
    assert {r.regulation_id for r in reads} == {"011208", "654321"}


def test_rate_limits_between_retry_attempts():
    # Two failing attempts (max_retries=1) → the second attempt must wait the
    # full 1 s interval before firing, observed via the fake sleeper.
    transport = _FakeTransport([McpTimeoutError("t"), McpTimeoutError("t")])
    clock = _FakeClock()
    sleeper = _FakeSleeper(clock)
    client = _client(
        transport,
        config=_config(rate_limit=1.0, max_retries=1),
        clock=clock,
        sleeper=sleeper,
    )

    fetch = client.discover_for_clause(_clause())

    assert fetch.fallback is True
    assert fetch.attempts == 2
    # First acquire: no wait. Second acquire (immediately after): waits 1 s.
    assert sleeper.calls == [1.0]


def test_single_batch_call_consumes_one_slot_not_per_item():
    # A single batch read performs exactly one transport call (one slot), even
    # though it covers multiple Pasal (Kebutuhan 3.8 — batch = one slot).
    result = {
        "items": [
            {"regulation_id": "011208", "pasal": "1", "data": {"text": "a"}},
            {"regulation_id": "011208", "pasal": "2", "data": {"text": "b"}},
        ]
    }
    transport = _FakeTransport([result])
    clock = _FakeClock()
    sleeper = _FakeSleeper(clock)
    client = _client(transport, clock=clock, sleeper=sleeper)

    client.read_pasal_batch(
        [{"regulation_id": "011208", "pasal": "1"}, {"regulation_id": "011208", "pasal": "2"}]
    )

    assert transport.attempts == 1
    assert sleeper.calls == []  # first acquire never waits
