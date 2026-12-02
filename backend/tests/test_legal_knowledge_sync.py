"""Tests for Legal_Knowledge_API result storage, dedup, Status update & sync cycle (Task 7.3).

Covers ``app.services.legal_knowledge_sync`` — the module that runs the
Aturan.org MCP sync cycle (``discover → read → store``) and persists the *read*
Pasal (``ok=True`` :class:`PasalReadResult` payloads from ``baca_isi_pasal`` /
``baca_isi_pasal_batch``) into the Knowledge_Base, deduplicates, updates
regulation Status from the source, forwards successful saves to the Indexer, and
summarises the cycle.

Requirements under test (Task 7.3 → Kebutuhan 3.7, 3.9, 3.11, 3.12, 3.13, 3.14)
-------------------------------------------------------------------------------
- **3.7** — a new *read* result is stored as a Regulation_Document /
  Legal_Article with structured metadata and ``source=legal_knowledge_api``;
  missing required fields flag the record ``metadata_incomplete`` + list them.
- **3.9** — a result identical by Jenis+Nomor+Tahun OR by Regulation_Id /
  canonical identifier is skipped: the existing record is kept, no second
  record is created.
- **3.11** — the sync cycle appends exactly one summary audit entry with the
  MCP_Tool list + new/updated/skipped/failures + a millisecond-precision
  timestamp (never the API Key) and returns the structured summary.
- **3.12** — a source Status change to Diubah/Dicabut updates the matched
  regulation and audits the previous/new Status + endpoint.
- **3.13** — every successfully stored record is forwarded to the Indexer.
- **3.14** — a storage failure (or a failed read) discards the partial output,
  is not indexed, is counted as a failure + audited, and the rest of the batch
  continues; read-before-cite means an ``ok=False`` read is never stored.

Environment note
----------------
These tests do NOT require a live PostgreSQL or any network. The Knowledge_Base
models use PostgreSQL-specific column types and the Indexer needs a database, so
the service is exercised with a lightweight fake ``Session`` plus injectable
fake ``KnowledgeLookup`` / ``DocumentIndexer`` seams — mirroring the Task 5.2 /
6.2 / 7.2 test style.
"""

from __future__ import annotations

import datetime
import uuid

from app.models.audit_log import AuditLog
from app.models.enums import IndexSourceType, RecordSource, RegulationStatus
from app.models.legal_article import LegalArticle
from app.models.regulation_document import RegulationDocument
from app.services.legal_knowledge_api_client import (
    TOOL_BACA_PASAL_BATCH,
    TOOL_CARI_PASAL,
    PasalReadResult,
)
from app.services.legal_knowledge_sync import (
    ResultStorageError,
    StoredRecord,
    SyncCycleSummary,
    read_result_to_candidate,
    run_knowledge_sync_cycle,
    store_read_result,
)

_ENDPOINT = "https://mcp.aturan.org/mcp"
_TOOLS = (TOOL_CARI_PASAL, TOOL_BACA_PASAL_BATCH)


# ---------------------------------------------------------------------------
# Test doubles
# ---------------------------------------------------------------------------


class _FakeSession:
    """Records add/flush/commit and simulates server-generated UUID ids."""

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

    @property
    def regulations(self) -> list[RegulationDocument]:
        return [o for o in self.added if isinstance(o, RegulationDocument)]

    @property
    def articles(self) -> list[LegalArticle]:
        return [o for o in self.added if isinstance(o, LegalArticle)]


class _FakeLookup:
    """Programmable KnowledgeLookup.

    ``by_identity`` maps (jenis, nomor, tahun) → existing RegulationDocument;
    ``by_canonical`` maps canonical_id → existing record.
    """

    def __init__(
        self,
        *,
        by_identity: dict[tuple[str, str, int], RegulationDocument] | None = None,
        by_canonical: dict[str, object] | None = None,
    ) -> None:
        self._by_identity = by_identity or {}
        self._by_canonical = by_canonical or {}

    def find_regulation_by_identity(self, *, jenis, nomor, tahun):
        return self._by_identity.get((jenis, nomor, tahun))

    def find_by_canonical_id(self, canonical_id):
        return self._by_canonical.get(canonical_id)


class _FakeIndexer:
    """Records every index() call so a test can assert what was forwarded."""

    def __init__(self) -> None:
        self.calls: list[dict] = []

    def index(self, *, text, source_id, source_type):
        self.calls.append(
            {"text": text, "source_id": source_id, "source_type": source_type}
        )


class _RaisingIndexer:
    """A DocumentIndexer that raises, to simulate a storage/index failure (3.14)."""

    def __init__(self) -> None:
        self.calls = 0

    def index(self, *, text, source_id, source_type):
        self.calls += 1
        raise RuntimeError("indexer boom")


def _seed_regulation(**overrides) -> RegulationDocument:
    """Build an existing RegulationDocument with a known id (no DB)."""
    defaults = dict(
        jenis_peraturan="UU",
        nomor="11",
        tahun=2008,
        judul="UU No. 11 Tahun 2008",
        status=RegulationStatus.AKTIF.value,
        tanggal_berlaku=datetime.date(2008, 1, 1),
        canonical_id="000011",
        source=RecordSource.LEGAL_KNOWLEDGE_API.value,
        file_ref="",
        metadata_incomplete=False,
        missing_fields=[],
    )
    defaults.update(overrides)
    reg = RegulationDocument(**defaults)
    reg.id = uuid.uuid4()
    return reg


def _read_result(
    *,
    regulation_id: str = "000011",
    pasal: str = "1",
    ok: bool = True,
    error: str | None = None,
    **meta_overrides,
) -> PasalReadResult:
    """Build a read (``baca_isi_pasal``) result carrying norm text + metadata.

    The ``data`` payload mirrors what the MCP read tools return: the full norm
    text plus the regulation's identity metadata. ``meta_overrides`` patch /
    extend that payload (e.g. ``status="Dicabut"``).
    """
    if not ok:
        return PasalReadResult(
            regulation_id=regulation_id,
            pasal=pasal,
            ok=False,
            error=error or "no_norm_text",
        )
    data = {
        "jenis": "UU",
        "nomor": "11",
        "tahun": "2008",
        "judul": "UU No. 11 Tahun 2008 tentang ITE",
        "status": "Aktif",
        "tanggal_berlaku": "2008-04-21",
        "text": "Pasal 1 ... bunyi norma lengkap yang telah dibaca ...",
    }
    data.update(meta_overrides)
    return PasalReadResult(
        regulation_id=regulation_id, pasal=pasal, ok=True, data=data
    )


# ===========================================================================
# New read result stored + indexed + counted new (Kebutuhan 3.7, 3.13)
# ===========================================================================


def test_new_regulation_stored_indexed_and_counted_new():
    session = _FakeSession()
    lookup = _FakeLookup()
    indexer = _FakeIndexer()

    summary = run_knowledge_sync_cycle(
        session,
        endpoint=_ENDPOINT,
        read_results=[_read_result()],
        tools_used=_TOOLS,
        lookup=lookup,
        indexer=indexer,
    )

    assert summary.new == 1
    assert summary.updated == 0
    assert summary.skipped == 0
    assert summary.failures == 0

    # Exactly one Regulation_Document persisted with the right source + metadata.
    assert len(session.regulations) == 1
    reg = session.regulations[0]
    assert reg.source == RecordSource.LEGAL_KNOWLEDGE_API.value
    assert reg.jenis_peraturan == "UU"
    assert reg.nomor == "11"
    assert reg.tahun == 2008
    assert reg.canonical_id == "000011"
    assert reg.metadata_incomplete is False
    assert reg.missing_fields == []

    # Forwarded to the Indexer (3.13) with the regulation source type and the
    # norm text that was actually read (read-before-cite).
    assert len(indexer.calls) == 1
    assert indexer.calls[0]["source_id"] == reg.id
    assert indexer.calls[0]["source_type"] is IndexSourceType.REGULATION_DOCUMENT
    assert "bunyi norma lengkap" in indexer.calls[0]["text"]


def test_new_article_stored_and_indexed():
    session = _FakeSession()
    indexer = _FakeIndexer()
    result = PasalReadResult(
        regulation_id="000042",
        pasal="5",
        ok=True,
        data={
            "doc_type": "article",
            "judul": "Artikel Kerahasiaan Data",
            "sumber": "Hukumonline",
            "tahun": "2021",
            "text": "isi artikel yang telah dibaca",
        },
    )

    summary = run_knowledge_sync_cycle(
        session,
        endpoint=_ENDPOINT,
        read_results=[result],
        tools_used=_TOOLS,
        lookup=_FakeLookup(),
        indexer=indexer,
    )

    assert summary.new == 1
    assert len(session.articles) == 1
    art = session.articles[0]
    assert art.source == RecordSource.LEGAL_KNOWLEDGE_API.value
    assert art.metadata_incomplete is False
    assert len(indexer.calls) == 1
    assert indexer.calls[0]["source_id"] == art.id


# ===========================================================================
# Read-before-cite — a failed read is never stored, counted failure (3.14)
# ===========================================================================


def test_failed_read_is_not_stored_and_counted_failure():
    session = _FakeSession()
    indexer = _FakeIndexer()

    summary = run_knowledge_sync_cycle(
        session,
        endpoint=_ENDPOINT,
        read_results=[_read_result(ok=False, error="no_norm_text")],
        tools_used=_TOOLS,
        lookup=_FakeLookup(),
        indexer=indexer,
    )

    assert summary.failures == 1
    assert summary.new == 0
    # Nothing stored, nothing indexed, nothing fabricated.
    assert session.regulations == []
    assert indexer.calls == []

    fail_entries = [
        e
        for e in session.audit_entries
        if e.event_type == "legal_knowledge_api.store_failed"
    ]
    assert len(fail_entries) == 1
    assert fail_entries[0].new_value["outcome"] == "discarded"
    assert fail_entries[0].new_value["regulation_id"] == "000011"
    assert fail_entries[0].new_value["error"] == "no_norm_text"


def test_store_read_result_rejects_failed_read():
    session = _FakeSession()
    try:
        store_read_result(
            session,
            _read_result(ok=False),
            endpoint=_ENDPOINT,
            lookup=_FakeLookup(),
            indexer=_FakeIndexer(),
        )
    except ResultStorageError:
        pass
    else:  # pragma: no cover
        raise AssertionError("expected ResultStorageError for an ok=False read")


def test_read_result_to_candidate_uses_regulation_id_as_canonical_id():
    candidate = read_result_to_candidate(_read_result(regulation_id="000011", pasal="28"))
    assert candidate.canonical_id == "000011"
    assert candidate.pasal == "28"
    assert candidate.doc_type == "regulation"


# ===========================================================================
# Dedup — Jenis+Nomor+Tahun and Regulation_Id / canonical_id (Kebutuhan 3.9)
# ===========================================================================


def test_duplicate_by_identity_triple_is_skipped_no_second_record():
    existing = _seed_regulation(canonical_id=None)
    session = _FakeSession()
    lookup = _FakeLookup(by_identity={("UU", "11", 2008): existing})
    indexer = _FakeIndexer()

    # Read result whose payload omits a canonical id → identity-triple dedup.
    result = PasalReadResult(
        regulation_id="000011",
        pasal="1",
        ok=True,
        data={
            "jenis": "UU",
            "nomor": "11",
            "tahun": "2008",
            "judul": "UU No. 11 Tahun 2008 tentang ITE",
            "status": "Aktif",
            "tanggal_berlaku": "2008-04-21",
            "text": "isi",
        },
    )
    # Clear the canonical match so only the identity triple applies.
    lookup._by_canonical = {}

    summary = run_knowledge_sync_cycle(
        session,
        endpoint=_ENDPOINT,
        read_results=[result],
        tools_used=_TOOLS,
        lookup=lookup,
        indexer=indexer,
    )

    assert summary.skipped == 1
    assert summary.new == 0
    assert session.regulations == []
    assert indexer.calls == []


def test_duplicate_by_canonical_id_is_skipped():
    existing = _seed_regulation()
    session = _FakeSession()
    lookup = _FakeLookup(by_canonical={"000011": existing})
    indexer = _FakeIndexer()

    summary = run_knowledge_sync_cycle(
        session,
        endpoint=_ENDPOINT,
        read_results=[_read_result()],
        tools_used=_TOOLS,
        lookup=lookup,
        indexer=indexer,
    )

    assert summary.skipped == 1
    assert session.regulations == []
    assert indexer.calls == []


# ===========================================================================
# Status change to Diubah/Dicabut updates + audits (Kebutuhan 3.12)
# ===========================================================================


def test_status_change_to_dicabut_updates_and_audits():
    existing = _seed_regulation(status=RegulationStatus.AKTIF.value)
    session = _FakeSession()
    lookup = _FakeLookup(by_canonical={"000011": existing})
    indexer = _FakeIndexer()

    result = _read_result(status="Dicabut")

    summary = run_knowledge_sync_cycle(
        session,
        endpoint=_ENDPOINT,
        read_results=[result],
        tools_used=_TOOLS,
        lookup=lookup,
        indexer=indexer,
    )

    assert summary.updated == 1
    assert summary.skipped == 0
    assert summary.new == 0
    # Existing record Status updated to the source value.
    assert existing.status == RegulationStatus.DICABUT.value
    # No *new* record created — only the existing record was re-added (dirty),
    # and an update is not forwarded to the Indexer.
    assert session.regulations == [existing]
    assert indexer.calls == []

    # Status-change audit entry with previous/new + endpoint.
    status_entries = [
        e
        for e in session.audit_entries
        if e.event_type == "legal_knowledge_api.status_changed"
    ]
    assert len(status_entries) == 1
    entry = status_entries[0]
    assert entry.previous_value == {"status": "Aktif"}
    assert entry.new_value["status"] == "Dicabut"
    assert entry.new_value["endpoint"] == _ENDPOINT


def test_same_status_is_skipped_not_updated():
    existing = _seed_regulation(status=RegulationStatus.AKTIF.value)
    session = _FakeSession()
    lookup = _FakeLookup(by_canonical={"000011": existing})

    summary = run_knowledge_sync_cycle(
        session,
        endpoint=_ENDPOINT,
        read_results=[_read_result(status="Aktif")],
        tools_used=_TOOLS,
        lookup=lookup,
        indexer=_FakeIndexer(),
    )

    assert summary.updated == 0
    assert summary.skipped == 1
    assert existing.status == RegulationStatus.AKTIF.value


# ===========================================================================
# Missing required metadata → incomplete + missing_fields (Kebutuhan 3.7)
# ===========================================================================


def test_missing_required_fields_flags_incomplete():
    session = _FakeSession()
    indexer = _FakeIndexer()
    # Norm text read, but Nomor / Tahun / Status / Tanggal Berlaku absent.
    result = PasalReadResult(
        regulation_id="000123",
        pasal="1",
        ok=True,
        data={
            "jenis": "PP",
            "judul": "Peraturan tanpa metadata lengkap",
            "text": "bunyi pasal",
        },
    )

    summary = run_knowledge_sync_cycle(
        session,
        endpoint=_ENDPOINT,
        read_results=[result],
        tools_used=_TOOLS,
        lookup=_FakeLookup(),
        indexer=indexer,
    )

    assert summary.new == 1
    reg = session.regulations[0]
    assert reg.metadata_incomplete is True
    assert "nomor" in reg.missing_fields
    assert "tahun" in reg.missing_fields
    assert "status" in reg.missing_fields
    assert "tanggal_berlaku" in reg.missing_fields
    assert "jenis_peraturan" not in reg.missing_fields
    assert "judul" not in reg.missing_fields


# ===========================================================================
# Storage failure → not indexed, batch continues, counted failure + audited (3.14)
# ===========================================================================


def test_store_failure_is_contained_and_batch_continues():
    session = _FakeSession()
    lookup = _FakeLookup()

    good = _read_result()
    bad = _read_result(
        regulation_id="000099", pasal="2", judul="UU Gagal", tahun="2010", nomor="99"
    )

    # Indexer raises on the FIRST call → the first processed read fails to store;
    # the loop must still process the remaining read successfully.
    class _FailFirstIndexer:
        def __init__(self) -> None:
            self.calls = 0

        def index(self, *, text, source_id, source_type):
            self.calls += 1
            if self.calls == 1:
                raise RuntimeError("indexer boom")

    indexer = _FailFirstIndexer()

    summary = run_knowledge_sync_cycle(
        session,
        endpoint=_ENDPOINT,
        read_results=[bad, good],
        tools_used=_TOOLS,
        lookup=lookup,
        indexer=indexer,
    )

    # One failure, one success (the batch continued past the failure).
    assert summary.failures == 1
    assert summary.new == 1

    # A store-failed audit entry was recorded for the failing result (3.14).
    fail_entries = [
        e
        for e in session.audit_entries
        if e.event_type == "legal_knowledge_api.store_failed"
    ]
    assert len(fail_entries) == 1
    assert fail_entries[0].new_value["endpoint"] == _ENDPOINT
    assert fail_entries[0].new_value["outcome"] == "discarded"


def test_store_read_result_raises_result_storage_error_on_failure():
    session = _FakeSession()
    # Direct store call with a raising indexer surfaces ResultStorageError.
    try:
        store_read_result(
            session,
            _read_result(),
            endpoint=_ENDPOINT,
            lookup=_FakeLookup(),
            indexer=_RaisingIndexer(),
        )
    except ResultStorageError:
        pass
    else:  # pragma: no cover
        raise AssertionError("expected ResultStorageError")


# ===========================================================================
# Sync cycle summary — one audit entry + tool list + ms timestamp (Kebutuhan 3.11)
# ===========================================================================


def test_sync_cycle_writes_single_summary_entry_with_tools_counts_and_timestamp():
    session = _FakeSession()
    existing_dup = _seed_regulation(canonical_id="000011")
    existing_upd = _seed_regulation(canonical_id="000520", nomor="5", tahun=2020)
    lookup = _FakeLookup(
        by_canonical={
            "000011": existing_dup,
            "000520": existing_upd,
        }
    )

    results = [
        # new
        PasalReadResult(
            regulation_id="000723",
            pasal="1",
            ok=True,
            data={
                "jenis": "UU",
                "nomor": "7",
                "tahun": "2023",
                "judul": "UU Baru",
                "status": "Aktif",
                "tanggal_berlaku": "2023-01-01",
                "text": "bunyi",
            },
        ),
        # skipped (dup by canonical)
        _read_result(),
        # updated (status change on 000520)
        PasalReadResult(
            regulation_id="000520",
            pasal="3",
            ok=True,
            data={
                "jenis": "PP",
                "nomor": "5",
                "tahun": "2020",
                "status": "Diubah",
                "text": "bunyi",
            },
        ),
    ]

    fixed = datetime.datetime(2024, 3, 1, 12, 30, 45, 123456, tzinfo=datetime.UTC)

    summary = run_knowledge_sync_cycle(
        session,
        endpoint=_ENDPOINT,
        read_results=results,
        tools_used=[TOOL_CARI_PASAL, TOOL_BACA_PASAL_BATCH, TOOL_CARI_PASAL],
        lookup=lookup,
        indexer=_FakeIndexer(),
        now=fixed,
    )

    assert isinstance(summary, SyncCycleSummary)
    assert summary.endpoint == _ENDPOINT
    # Tool list de-duplicated, ordered by first use (Kebutuhan 3.11).
    assert summary.tools_used == (TOOL_CARI_PASAL, TOOL_BACA_PASAL_BATCH)
    assert summary.new == 1
    assert summary.skipped == 1
    assert summary.updated == 1
    assert summary.failures == 0

    # Timestamp truncated to millisecond precision (Kebutuhan 3.11).
    assert summary.timestamp.microsecond == 123000

    # Exactly one summary audit entry carrying the tool list + counts + timestamp.
    cycle_entries = [
        e for e in session.audit_entries if e.event_type == "legal_knowledge_api.sync_cycle"
    ]
    assert len(cycle_entries) == 1
    entry = cycle_entries[0]
    assert entry.new_value["endpoint"] == _ENDPOINT
    assert entry.new_value["tools_used"] == [TOOL_CARI_PASAL, TOOL_BACA_PASAL_BATCH]
    assert entry.new_value["new"] == 1
    assert entry.new_value["updated"] == 1
    assert entry.new_value["skipped"] == 1
    assert entry.new_value["failures"] == 0
    assert entry.new_value["timestamp"] == fixed.replace(microsecond=123000).isoformat()

    # The whole batch + summary committed once.
    assert session.committed == 1


def test_sync_cycle_summary_never_contains_api_key():
    session = _FakeSession()

    summary = run_knowledge_sync_cycle(
        session,
        endpoint=_ENDPOINT,
        read_results=[_read_result()],
        tools_used=_TOOLS,
        lookup=_FakeLookup(),
        indexer=_FakeIndexer(),
    )
    assert summary.failures == 0

    # No audit entry's recorded payload may carry an API key / secret (3.11).
    for entry in session.audit_entries:
        serialized = f"{entry.previous_value}{entry.new_value}".lower()
        assert "api_key" not in serialized
        assert "apikey" not in serialized
        assert "authorization" not in serialized
        assert "bearer" not in serialized


def test_stored_record_dataclass_shape():
    rec = StoredRecord(record_id=uuid.uuid4(), kind="regulation")
    assert rec.metadata_incomplete is False
    assert rec.missing_fields == []
