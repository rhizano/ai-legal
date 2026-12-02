"""Tests for the Legal_Knowledge_API READ-result cache (Kebutuhan 3).

Covers ``app.services.mcp_read_cache`` (pure serialization + best-effort write
policy) and the read-level cache wired into
``app.services.mcp_grounding.ground_discovery_result``.

The point of the cache (Kebutuhan 3): re-running "Run Analysis" must NOT re-call
``client.read_pasal_batch`` for a Pasal already read within the TTL window, even
when that Pasal was never persisted as a ``RegulationDocument`` (the reason the
old "already stored → reuse" check kept missing). A fresh cache hit reconstructs
the read and still flows through the store path; a cache MISS / expiry / disabled
TTL falls back to a live read.

Environment note
----------------
These tests do NOT require a live PostgreSQL or any network. The models use
PostgreSQL-specific column types, so the service is exercised with a lightweight
fake ``Session`` (mirroring ``test_mcp_discovery_cache.py``) that scans its
``added`` list to satisfy both the ``RegulationDocument`` "already stored?" check
and the read-cache ``(regulation_id, pasal)`` lookup, plus a fake MCP client
whose ``read_pasal_batch`` counts its calls.
"""

from __future__ import annotations

import datetime
import uuid

import app.services.mcp_grounding as grounding
from app.models.mcp_read_cache import MCPReadCache
from app.services import mcp_read_cache as read_cache
from app.services.legal_knowledge_api_client import (
    CandidateDoc,
    FetchResult,
    PasalReadResult,
)

_ENDPOINT = "https://mcp.aturan.org/mcp"
_REG = "000011"
_PASAL = "1"


# ---------------------------------------------------------------------------
# Test doubles
# ---------------------------------------------------------------------------


class _FakeExecuteResult:
    def __init__(self, value):
        self._value = value

    def scalar_one_or_none(self):
        return self._value

    def first(self):
        return self._value


class _FakeSavepoint:
    def __init__(self, session: "_FakeSession") -> None:
        self._session = session

    def commit(self) -> None:
        self._session.savepoint_commits += 1

    def rollback(self) -> None:
        self._session.savepoint_rollbacks += 1


class _FakeSession:
    """Serves the RegulationDocument "already stored?" check and read-cache lookup.

    ``stored_pasal`` holds ``(canonical_id, pasal_label)`` pairs reported as an
    existing ``RegulationDocument`` (so the ref short-circuits to ``reused``).
    The read-cache lookup is served from the ``added`` list by matching the
    compiled statement's ``regulation_id`` / ``pasal`` bind params.
    """

    def __init__(self, *, stored_pasal: set[tuple[str, str]] | None = None) -> None:
        self.added: list[object] = []
        self.flushed = 0
        self.savepoint_commits = 0
        self.savepoint_rollbacks = 0
        self.stored_pasal = stored_pasal or set()

    def add(self, obj: object) -> None:
        self.added.append(obj)

    def flush(self) -> None:
        self.flushed += 1
        for obj in self.added:
            if getattr(obj, "id", None) is None:
                obj.id = uuid.uuid4()

    def begin_nested(self):
        return _FakeSavepoint(self)

    def execute(self, statement):
        try:
            compiled = statement.compile()
            params = compiled.params
        except Exception:  # pragma: no cover - defensive
            params = {}

        # RegulationDocument "already stored?" check binds canonical_id + pasal_1.
        canonical = params.get("canonical_id_1")
        if canonical is not None:
            label = params.get("pasal_1")
            hit = (canonical, label) in self.stored_pasal
            return _FakeExecuteResult(object() if hit else None)

        # Read-cache lookup binds regulation_id_1 + pasal_1.
        reg = params.get("regulation_id_1")
        pas = params.get("pasal_1")
        if reg is not None:
            for obj in self.added:
                if (
                    isinstance(obj, MCPReadCache)
                    and obj.regulation_id == reg
                    and obj.pasal == pas
                ):
                    return _FakeExecuteResult(obj)
            return _FakeExecuteResult(None)

        return _FakeExecuteResult(None)

    @property
    def read_rows(self) -> list[MCPReadCache]:
        return [o for o in self.added if isinstance(o, MCPReadCache)]


class _FakeClient:
    """Fake MCP client counting read_pasal_batch calls (no network)."""

    def __init__(self, reads: list[PasalReadResult]) -> None:
        self._reads = reads
        self.read_calls = 0

    def read_pasal_batch(self, refs):
        self.read_calls += 1
        return list(self._reads)


def _candidate(canonical_id: str = _REG, pasal: str = _PASAL) -> CandidateDoc:
    return CandidateDoc(
        title="UU No. 11 Tahun 2008",
        doc_type="regulation",
        canonical_id=canonical_id,
        pasal=pasal,
        metadata={},
    )


def _fetch_result(candidates=None) -> FetchResult:
    cands = (_candidate(),) if candidates is None else tuple(candidates)
    return FetchResult(
        candidates=cands,
        fallback=False,
        attempts=1,
        endpoint=_ENDPOINT,
        tool="discover_for_clause",
    )


def _read_ok(reg: str = _REG, pasal: str = _PASAL, data=None) -> PasalReadResult:
    # Minimal payload: no norm text, so _store_read_pasal returns False (skip)
    # without touching the real indexer/DB — the store PATH still runs.
    return PasalReadResult(
        regulation_id=reg,
        pasal=pasal,
        ok=True,
        data={"regulation_name": "UU Nomor 11 Tahun 2008"} if data is None else data,
        error=None,
    )


def _set_ttl(monkeypatch, hours: float) -> None:
    """Point get_settings().llm.mcp_read_cache_ttl_hours at ``hours``."""

    class _LLM:
        mcp_read_cache_ttl_hours = hours

    class _Settings:
        llm = _LLM()

    monkeypatch.setattr(grounding, "get_settings", lambda: _Settings())


# ===========================================================================
# Pure serialization round-trip
# ===========================================================================


def test_serialize_deserialize_payload_roundtrip():
    data = {
        "isi_pasal": "Setiap orang berhak ...",
        "regulation_name": "UU Nomor 11 Tahun 2008",
        "nested": {"a": 1, "b": [2, 3]},
    }
    rebuilt = read_cache.deserialize_payload(read_cache.serialize_payload(data))
    assert rebuilt == data


def test_serialize_payload_degrades_non_json_leaves():
    data = {
        "ok": "keep-me",
        "weird_set": {1, 2, 3},
        "when": datetime.datetime(2020, 1, 1, 12, 0, 0),
    }
    serialized = read_cache.serialize_payload(data)  # must not raise
    assert serialized["ok"] == "keep-me"
    assert "weird_set" in serialized
    assert isinstance(serialized["when"], str)
    rebuilt = read_cache.deserialize_payload(serialized)
    assert set(rebuilt) == {"ok", "weird_set", "when"}


def test_serialize_payload_none_is_empty_dict():
    assert read_cache.serialize_payload(None) == {}
    assert read_cache.deserialize_payload(None) == {}


# ===========================================================================
# write() policy (service-level, best-effort)
# ===========================================================================


def test_write_skips_failed_read():
    session = _FakeSession()
    wrote = read_cache.write(
        session,
        read_result=PasalReadResult(_REG, _PASAL, ok=False, error="boom"),
        ttl=datetime.timedelta(hours=1),
    )
    assert wrote is False
    assert session.read_rows == []


def test_write_noop_when_ttl_disabled():
    session = _FakeSession()
    wrote = read_cache.write(
        session,
        read_result=_read_ok(),
        ttl=datetime.timedelta(0),
    )
    assert wrote is False
    assert session.read_rows == []


def test_lookup_miss_when_ttl_disabled():
    session = _FakeSession()
    session.add(
        MCPReadCache(
            regulation_id=_REG,
            pasal=_PASAL,
            payload={"x": 1},
            created_at=datetime.datetime.now(datetime.timezone.utc),
        )
    )
    assert (
        read_cache.lookup(session, _REG, _PASAL, ttl=datetime.timedelta(0)) is None
    )


# ===========================================================================
# Grounding wiring: MISS → HIT, TTL expiry, disabled, failed reads, short-circuit
# ===========================================================================


def test_read_cache_miss_then_hit_within_ttl(monkeypatch):
    _set_ttl(monkeypatch, 720.0)
    session = _FakeSession()  # never stores a RegulationDocument
    client = _FakeClient([_read_ok()])

    first = grounding.ground_discovery_result(session, client, _fetch_result())
    assert client.read_calls == 1  # live read on first pass
    assert first.read_cache_hits == 0
    assert len(session.read_rows) == 1  # successful read cached

    second = grounding.ground_discovery_result(session, client, _fetch_result())
    # No second live read: the Pasal is served from the read cache (still NOT
    # stored as a RegulationDocument), yet credit is not re-spent.
    assert client.read_calls == 1
    assert second.read_cache_hits == 1
    # The store path still ran on the cache hit (skipped — no norm text).
    assert second.skipped == 1


def test_read_cache_expiry_triggers_live_read(monkeypatch):
    _set_ttl(monkeypatch, 1.0)  # 1-hour TTL
    session = _FakeSession()
    client = _FakeClient([_read_ok()])

    # Seed an expired cache row (created 2 hours ago).
    session.add(
        MCPReadCache(
            regulation_id=_REG,
            pasal=_PASAL,
            payload={"regulation_name": "UU Nomor 11 Tahun 2008"},
            created_at=datetime.datetime.now(datetime.timezone.utc)
            - datetime.timedelta(hours=2),
        )
    )

    summary = grounding.ground_discovery_result(session, client, _fetch_result())
    assert client.read_calls == 1  # expired → live read
    assert summary.read_cache_hits == 0


def test_ttl_disabled_always_reads_live(monkeypatch):
    _set_ttl(monkeypatch, 0.0)  # disabled
    session = _FakeSession()
    client = _FakeClient([_read_ok()])

    grounding.ground_discovery_result(session, client, _fetch_result())
    grounding.ground_discovery_result(session, client, _fetch_result())

    # Disabled cache: write is a no-op and lookup always misses, so every pass
    # issues a live read.
    assert client.read_calls == 2
    assert session.read_rows == []


def test_failed_read_is_not_cached(monkeypatch):
    _set_ttl(monkeypatch, 720.0)
    session = _FakeSession()
    client = _FakeClient([PasalReadResult(_REG, _PASAL, ok=False, error="boom")])

    summary = grounding.ground_discovery_result(session, client, _fetch_result())
    assert summary.failed == 1
    assert session.read_rows == []  # ok=False never cached
    # A second pass still has to read live (nothing cached).
    grounding.ground_discovery_result(session, client, _fetch_result())
    assert client.read_calls == 2


def test_stored_regulation_short_circuits_to_reused(monkeypatch):
    _set_ttl(monkeypatch, 720.0)
    # Report the Pasal as already stored as a RegulationDocument.
    label = grounding._pasal_label(_PASAL)
    session = _FakeSession(stored_pasal={(_REG, label)})
    client = _FakeClient([_read_ok()])

    summary = grounding.ground_discovery_result(session, client, _fetch_result())

    assert summary.reused == 1
    # A stored Pasal consults neither the read cache nor read_pasal_batch.
    assert client.read_calls == 0
    assert summary.read_cache_hits == 0
    assert session.read_rows == []
