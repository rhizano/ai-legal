"""Tests for the Legal_Knowledge_API discovery-result cache (Kebutuhan 3).

Covers ``app.services.mcp_discovery_cache`` (pure serialization / hashing / write
policy) and the discovery-level cache wired into
``app.services.legal_knowledge_mcp_factory.build_clause_fetcher._fetch``.

The point of the cache (Kebutuhan 3): re-running "Run Analysis" on the same
Clause — or a Clause whose text / type / keywords produce an identical normalised
query — must NOT re-call ``client.discover_for_clause`` and re-spend MCP credit.
On a cache hit the discovery network call is skipped and the result is rebuilt
from the stored candidates, while grounding (``ground_discovery_result``) still
runs on both hits and misses.

Environment note
----------------
These tests do NOT require a live PostgreSQL or any network. The models use
PostgreSQL-specific column types, so the service is exercised with a lightweight
fake ``Session`` (mirroring ``test_legal_knowledge_sync.py``) that scans its
``added`` list to satisfy the cache lookup, plus a fake MCP client whose
``discover_for_clause`` / ``read_pasal_batch`` count their calls.
"""

from __future__ import annotations

import datetime
import uuid

import app.services.legal_knowledge_mcp_factory as factory
from app.models.mcp_discovery_cache import MCPDiscoveryCache
from app.services import mcp_discovery_cache as cache
from app.services.legal_knowledge_api_client import (
    CandidateDoc,
    ClauseContext,
    FetchResult,
)

_ENDPOINT = "https://mcp.aturan.org/mcp"


# ---------------------------------------------------------------------------
# Test doubles
# ---------------------------------------------------------------------------


class _FakeExecuteResult:
    """Minimal stand-in for a SQLAlchemy ``Result``.

    Supports ``scalar_one_or_none`` (used by the cache lookup) and ``first``
    (used by ``ground_discovery_result``'s "already stored?" check — the fake
    session never stores regulations, so ``first`` returns ``None`` and grounding
    always attempts a live read).
    """

    def __init__(self, value):
        self._value = value

    def scalar_one_or_none(self):
        return self._value

    def first(self):
        return self._value


class _FakeSession:
    """Records add/flush/commit, assigns UUID ids, and serves cache lookups.

    ``execute`` is intentionally minimal: it inspects the compiled statement's
    bind parameters for the ``query_hash`` value and returns a previously-added
    :class:`MCPDiscoveryCache` row whose ``query_hash`` matches (cache HIT), or
    ``None`` (MISS). This mirrors the ``select(...).where(query_hash == ...)``
    lookup in ``mcp_discovery_cache.lookup`` without a real database.
    """

    def __init__(self) -> None:
        self.added: list[object] = []
        self.flushed = 0
        self.committed = 0
        self.expired = 0

    def add(self, obj: object) -> None:
        self.added.append(obj)

    def flush(self) -> None:
        self.flushed += 1
        for obj in self.added:
            if getattr(obj, "id", None) is None:
                obj.id = uuid.uuid4()

    def commit(self) -> None:
        self.committed += 1

    def expire_all(self) -> None:
        self.expired += 1

    def execute(self, statement):
        wanted = None
        params = getattr(statement, "compile", None)
        if params is not None:
            try:
                compiled = statement.compile()
                wanted = compiled.params.get("query_hash_1")
            except Exception:  # pragma: no cover - defensive
                wanted = None
        row = None
        if wanted is not None:
            for obj in self.added:
                if (
                    isinstance(obj, MCPDiscoveryCache)
                    and obj.query_hash == wanted
                ):
                    row = obj
                    break
        return _FakeExecuteResult(row)

    @property
    def cache_rows(self) -> list[MCPDiscoveryCache]:
        return [o for o in self.added if isinstance(o, MCPDiscoveryCache)]


class _FakeClient:
    """Fake MCP client counting discover / read calls (no network)."""

    def __init__(self, result: FetchResult) -> None:
        self._result = result
        self.discover_calls = 0
        self.read_calls = 0
        self.discover_kwargs: list[dict] = []

    def discover_for_clause(self, context: ClauseContext, **kwargs) -> FetchResult:
        self.discover_calls += 1
        self.discover_kwargs.append(kwargs)
        return self._result

    def read_pasal_batch(self, refs):
        self.read_calls += 1
        return []


def _candidate(**overrides) -> CandidateDoc:
    defaults = dict(
        title="UU No. 11 Tahun 2008",
        doc_type="regulation",
        canonical_id="000011",
        pasal="1",
        metadata={"jenis": "UU", "nomor": "11", "tahun": 2008},
    )
    defaults.update(overrides)
    return CandidateDoc(**defaults)


def _success_result(candidates=None) -> FetchResult:
    cands = (_candidate(),) if candidates is None else tuple(candidates)
    return FetchResult(
        candidates=cands,
        fallback=False,
        attempts=1,
        endpoint=_ENDPOINT,
        tool="discover_for_clause",
    )


def _build_fetch(monkeypatch, session, client):
    """Return the real ``_fetch`` closure bound to a fake client + session."""
    monkeypatch.setattr(factory, "build_mcp_client", lambda _session: client)
    fetcher = factory.build_clause_fetcher(session)
    assert fetcher is not None
    return fetcher


# ===========================================================================
# Pure serialization / hashing / write policy
# ===========================================================================


def test_serialize_deserialize_roundtrip_is_lossless():
    candidates = (
        _candidate(
            metadata={
                "jenis": "UU",
                "nested": {"a": 1, "b": [2, 3]},
                "list": ["x", "y"],
            }
        ),
        _candidate(
            title="PP No. 1 Tahun 2020",
            canonical_id="000099",
            pasal="12A",
            doc_type="regulation",
            metadata={},
        ),
    )

    rebuilt = cache.deserialize_candidates(cache.serialize_candidates(candidates))

    assert len(rebuilt) == len(candidates)
    for original, restored in zip(candidates, rebuilt):
        assert restored.title == original.title
        assert restored.doc_type == original.doc_type
        assert restored.canonical_id == original.canonical_id
        assert restored.pasal == original.pasal
        assert dict(restored.metadata) == dict(original.metadata)


def test_serialize_degrades_non_json_metadata():
    # A set and a datetime are not natively JSON-serializable; they must be
    # coerced to str rather than raising, and surviving fields preserved.
    cand = _candidate(
        metadata={
            "ok": "keep-me",
            "weird_set": {1, 2, 3},
            "when": datetime.datetime(2020, 1, 1, 12, 0, 0),
        }
    )

    serialized = cache.serialize_candidates((cand,))  # must not raise

    meta = serialized[0]["metadata"]
    assert meta["ok"] == "keep-me"
    # Non-serializable leaves survive as coerced strings (not dropped).
    assert "weird_set" in meta
    assert "when" in meta
    assert isinstance(meta["when"], str)
    # The whole structure round-trips back to CandidateDoc without loss of keys.
    rebuilt = cache.deserialize_candidates(serialized)
    assert set(rebuilt[0].metadata) == {"ok", "weird_set", "when"}


def test_hash_query_stable_and_distinct():
    a = "perjanjian sewa menyewa gudang"
    b = "klausula pembayaran denda keterlambatan"
    assert cache.hash_query(a) == cache.hash_query(a)
    assert cache.hash_query(a) != cache.hash_query(b)
    # 64-char sha256 hex.
    assert len(cache.hash_query(a)) == 64


def test_write_refuses_fallback_result():
    session = _FakeSession()
    wrote = cache.write(
        session,
        query_hash="deadbeef",
        result=FetchResult(candidates=(), fallback=True),
    )
    assert wrote is False
    assert session.cache_rows == []


def test_write_caches_empty_successful_result():
    # A genuinely-empty successful discovery IS cached (don't re-pay for "nothing").
    session = _FakeSession()
    wrote = cache.write(
        session,
        query_hash="abc123",
        result=_success_result(candidates=()),
    )
    assert wrote is True
    assert len(session.cache_rows) == 1
    assert session.cache_rows[0].candidates == []


# ===========================================================================
# _fetch discovery cache: miss → hit, no-cache-on-fallback, grounding, keys
# ===========================================================================


def test_discovery_miss_then_hit_calls_discover_once(monkeypatch):
    session = _FakeSession()
    client = _FakeClient(_success_result())
    fetch = _build_fetch(monkeypatch, session, client)

    ctx_a = ClauseContext(text="perjanjian sewa menyewa gudang", clause_type="sewa")
    # Same text / type / keywords → identical build_query() → same cache key.
    ctx_b = ClauseContext(text="perjanjian sewa menyewa gudang", clause_type="sewa")

    first = fetch(ctx_a)
    second = fetch(ctx_b)

    # discover_for_clause issued exactly once across the two fetches.
    assert client.discover_calls == 1
    # A cache row was written after the first (live) fetch.
    assert len(session.cache_rows) == 1

    # The cached fetch returns an equivalent successful result.
    assert second.fallback is False
    assert len(second.candidates) == len(first.candidates)
    assert second.candidates[0].canonical_id == first.candidates[0].canonical_id
    assert second.candidates[0].pasal == first.candidates[0].pasal


def test_fallback_result_is_not_cached(monkeypatch):
    session = _FakeSession()
    client = _FakeClient(FetchResult(candidates=(), fallback=True, tool="discover_for_clause"))
    fetch = _build_fetch(monkeypatch, session, client)

    ctx = ClauseContext(text="klausula pembayaran denda keterlambatan", clause_type="pembayaran")

    fetch(ctx)
    fetch(ctx)

    # No cache row written for a fallback, so the second fetch calls discovery again.
    assert session.cache_rows == []
    assert client.discover_calls == 2


def test_grounding_runs_on_cache_hit(monkeypatch):
    session = _FakeSession()
    # Candidate carries a valid 6-digit canonical_id + numeric pasal so grounding
    # attempts a read (read_pasal_batch) when the Pasal isn't already stored.
    client = _FakeClient(_success_result())
    fetch = _build_fetch(monkeypatch, session, client)

    ctx = ClauseContext(text="perjanjian sewa menyewa gudang", clause_type="sewa")

    fetch(ctx)  # prime the cache (live)
    reads_after_first = client.read_calls
    fetch(ctx)  # cache HIT

    # Grounding ran on BOTH fetches: read_pasal_batch was invoked again on the
    # cache-hit fetch (the fake session never stores regulations, so the Pasal
    # is still "not yet stored" and a read is attempted each time).
    assert reads_after_first >= 1
    assert client.read_calls > reads_after_first
    # discovery was only called once despite two fetches.
    assert client.discover_calls == 1


def test_distinct_queries_produce_distinct_rows(monkeypatch):
    session = _FakeSession()
    client = _FakeClient(_success_result())
    fetch = _build_fetch(monkeypatch, session, client)

    ctx_a = ClauseContext(text="perjanjian sewa menyewa gudang", clause_type="sewa")
    ctx_b = ClauseContext(text="klausula pembayaran denda keterlambatan", clause_type="pembayaran")

    fetch(ctx_a)
    fetch(ctx_b)

    # Two different clause texts → two distinct cache keys / rows, each its own
    # discovery call.
    assert client.discover_calls == 2
    assert len(session.cache_rows) == 2
    hashes = {row.query_hash for row in session.cache_rows}
    assert len(hashes) == 2


# ===========================================================================
# Discovery budget (top_k) + regional pass
# ===========================================================================


def test_clause_pass_uses_configured_top_k_and_no_prefix(monkeypatch):
    session = _FakeSession()
    client = _FakeClient(_success_result())
    fetch = _build_fetch(monkeypatch, session, client)

    fetch(ClauseContext(text="perjanjian sewa menyewa gudang", clause_type="sewa"))

    assert client.discover_kwargs == [{"top_k": 20, "prefix": None}]


def test_cache_key_includes_non_default_top_k():
    # A cached 10-candidate discovery must not stand in for a 20-candidate one,
    # while the legacy key (query only) stays valid for the old default.
    q = "perjanjian sewa menyewa gudang"
    assert factory._cache_query_key(q, 10) == q
    assert factory._cache_query_key(q, 20) != q


def test_regional_pass_runs_with_region_prefix(monkeypatch):
    session = _FakeSession()
    client = _FakeClient(_success_result())
    fetch = _build_fetch(monkeypatch, session, client)

    fetch(
        ClauseContext(
            text="perjanjian sewa menyewa gudang",
            clause_type="sewa",
            region_hint="Peraturan Daerah Provinsi DKI Jakarta",
        )
    )

    assert client.discover_kwargs == [
        {"top_k": 20, "prefix": None},
        {"top_k": 10, "prefix": "Peraturan Daerah Provinsi DKI Jakarta"},
    ]
    # Each pass has its own cache row (different queries).
    assert len(session.cache_rows) == 2


def test_no_regional_pass_without_region_hint(monkeypatch):
    session = _FakeSession()
    client = _FakeClient(_success_result())
    fetch = _build_fetch(monkeypatch, session, client)

    fetch(ClauseContext(text="perjanjian sewa menyewa gudang", clause_type="sewa"))

    assert client.discover_calls == 1


def test_regional_pass_can_be_disabled(monkeypatch):
    from app.config import get_settings

    session = _FakeSession()
    client = _FakeClient(_success_result())
    fetch = _build_fetch(monkeypatch, session, client)
    monkeypatch.setattr(get_settings().llm, "mcp_regional_discovery_enabled", False)

    fetch(
        ClauseContext(
            text="perjanjian sewa menyewa gudang",
            region_hint="Peraturan Daerah Provinsi DKI Jakarta",
        )
    )

    assert client.discover_calls == 1


def test_region_prefix_survives_long_clause_cut():
    ctx = ClauseContext(text="kata " * 1000, region_hint="Peraturan Daerah Provinsi DKI Jakarta")
    assert ctx.build_query(ctx.region_hint).startswith("Peraturan Daerah Provinsi DKI Jakarta")
    # The clause query itself is unchanged by the hint (cache key stays stable).
    assert not ctx.build_query().startswith("Peraturan Daerah")
