"""Tests for the Indexer embedding + write path (Task 6.2).

Covers ``app.services.indexer``: chunking a Regulation_Document, embedding each
chunk, and writing it to the Hybrid_Search_Index, plus the failure contracts.

Requirements under test:
- Kebutuhan 5.5 — each successful chunk yields a row with a correctly-sized
  dense embedding and a text/BM25 representation.
- Kebutuhan 5.6 — a chunk whose embedding fails is skipped (not written) and
  recorded, while the other chunks are still written.
- Kebutuhan 5.2 — a document with no parseable hierarchy yields no chunk and an
  error.

Environment note
----------------
These tests do not use PostgreSQL. The PostgreSQL-specific ``vector`` /
``tsvector`` write is abstracted behind a fake :class:`ChunkRepository`, and the
Audit_Log ``append`` call is driven through a fake session, so the whole
indexing pipeline runs offline with a deterministic fake embedding provider.
"""

from __future__ import annotations

import uuid

from app.models.enums import IndexSourceType
from app.services.embeddings import EmbeddingError
from app.services.indexer import (
    ChunkToWrite,
    IndexResult,
    index_document,
)

# A regulation with two Pasal: Pasal 1 has two Ayat, Pasal 2 has none → 3 chunks.
THREE_CHUNK_TEXT = (
    "Pasal 1\n"
    "(1) Ketentuan pertama tentang definisi.\n"
    "(2) Ketentuan kedua tentang ruang lingkup.\n"
    "Pasal 2\n"
    "Pasal tanpa ayat yang berdiri sendiri.\n"
)

NO_HIERARCHY_TEXT = "Dokumen bebas tanpa penanda Pasal atau Ayat apa pun.\n"


# ---------------------------------------------------------------------------
# Test doubles
# ---------------------------------------------------------------------------


class FakeEmbeddingProvider:
    """Deterministic provider that can be told to fail for specific texts.

    Returns a fixed-width vector derived from the text length. If a chunk's text
    contains any ``fail_substring`` the provider raises, exercising the
    per-chunk embedding-failure path (Kebutuhan 5.6).
    """

    def __init__(self, dim: int = 8, fail_substrings: list[str] | None = None) -> None:
        self._dim = dim
        self._fail_substrings = fail_substrings or []

    @property
    def dim(self) -> int:
        return self._dim

    def embed(self, texts: list[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for text in texts:
            if any(token in text for token in self._fail_substrings):
                raise EmbeddingError(f"forced failure for: {text!r}")
            seed = float(len(text) % 7) + 1.0
            vectors.append([seed] * self._dim)
        return vectors


class WrongWidthProvider:
    """A provider that returns vectors of the wrong dimension (invalid output)."""

    @property
    def dim(self) -> int:
        return 8

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [[0.1, 0.2, 0.3] for _ in texts]  # width 3 != dim 8


class FakeChunkRepository:
    """In-memory :class:`ChunkRepository` recording the rows written."""

    def __init__(self) -> None:
        self.written: list[ChunkToWrite] = []

    def add_chunk(self, chunk: ChunkToWrite) -> uuid.UUID:
        self.written.append(chunk)
        return uuid.uuid4()


class FakeSession:
    """Minimal stand-in for a SQLAlchemy ``Session`` used by ``audit_log.append``.

    ``append`` only calls ``session.add`` then ``session.flush`` and reads the
    record's ``id``; the record's ``id`` is a server default on a real DB, so we
    assign one on flush to mimic that.
    """

    def __init__(self) -> None:
        self.added: list[object] = []
        self.flush_count = 0

    def add(self, obj: object) -> None:
        self.added.append(obj)

    def flush(self) -> None:
        self.flush_count += 1
        for obj in self.added:
            if getattr(obj, "id", None) is None:
                obj.id = uuid.uuid4()


# ---------------------------------------------------------------------------
# Kebutuhan 5.5 — every successful chunk is written with the right embedding
# ---------------------------------------------------------------------------


def test_all_chunks_written_with_correct_embedding_and_text() -> None:
    session = FakeSession()
    repo = FakeChunkRepository()
    provider = FakeEmbeddingProvider(dim=8)
    source_id = uuid.uuid4()

    result = index_document(
        session,
        text=THREE_CHUNK_TEXT,
        source_id=source_id,
        embedding_provider=provider,
        repository=repo,
    )

    assert isinstance(result, IndexResult)
    assert result.ok
    assert result.chunks_added == 3
    assert result.errors == []
    assert len(repo.written) == 3

    # Each written row carries the right source reference, locators, text, and a
    # correctly-sized embedding (Kebutuhan 5.5, 5.3, 5.4).
    for row in repo.written:
        assert row.source_type is IndexSourceType.REGULATION_DOCUMENT
        assert row.source_id == source_id
        assert row.pasal.startswith("Pasal ")
        assert row.text != ""
        assert len(row.embedding) == provider.dim

    pasal1_ayat = [r for r in repo.written if r.pasal == "Pasal 1"]
    pasal2 = [r for r in repo.written if r.pasal == "Pasal 2"]
    assert {r.ayat for r in pasal1_ayat} == {"(1)", "(2)"}
    # The Pasal without an Ayat marks the Ayat absent (Kebutuhan 5.4).
    assert len(pasal2) == 1
    assert pasal2[0].ayat is None


def test_written_order_index_matches_source_order() -> None:
    session = FakeSession()
    repo = FakeChunkRepository()
    result = index_document(
        session,
        text=THREE_CHUNK_TEXT,
        source_id=uuid.uuid4(),
        embedding_provider=FakeEmbeddingProvider(dim=4),
        repository=repo,
    )
    assert result.chunks_added == 3
    assert [r.order_index for r in repo.written] == [0, 1, 2]


# ---------------------------------------------------------------------------
# Kebutuhan 5.6 — a chunk whose embedding fails is skipped and recorded
# ---------------------------------------------------------------------------


def test_failed_embedding_chunk_is_skipped_but_others_written() -> None:
    session = FakeSession()
    repo = FakeChunkRepository()
    # Force the second Ayat ("ruang lingkup") chunk to fail embedding.
    provider = FakeEmbeddingProvider(dim=8, fail_substrings=["ruang lingkup"])

    result = index_document(
        session,
        text=THREE_CHUNK_TEXT,
        source_id=uuid.uuid4(),
        embedding_provider=provider,
        repository=repo,
    )

    # The failed chunk is not written; the other two are (Kebutuhan 5.6).
    assert result.chunks_added == 2
    assert len(repo.written) == 2
    assert all("ruang lingkup" not in r.text for r in repo.written)

    # Exactly one error was recorded, identifying the skipped chunk.
    assert len(result.errors) == 1
    error = result.errors[0]
    assert error.pasal == "Pasal 1"
    assert error.ayat == "(2)"
    assert error.order_index == 1

    # The failure was also appended to the Audit_Log (one entry).
    assert session.flush_count >= 1
    assert len(session.added) == 1


def test_invalid_embedding_width_is_treated_as_failure() -> None:
    session = FakeSession()
    repo = FakeChunkRepository()

    result = index_document(
        session,
        text=THREE_CHUNK_TEXT,
        source_id=uuid.uuid4(),
        embedding_provider=WrongWidthProvider(),
        repository=repo,
    )

    # Every chunk's embedding has the wrong width → all skipped, none written.
    assert result.chunks_added == 0
    assert len(repo.written) == 0
    assert len(result.errors) == 3


# ---------------------------------------------------------------------------
# Kebutuhan 5.2 — no parseable hierarchy → no chunk + error
# ---------------------------------------------------------------------------


def test_document_without_hierarchy_adds_no_chunk_and_reports_error() -> None:
    session = FakeSession()
    repo = FakeChunkRepository()

    result = index_document(
        session,
        text=NO_HIERARCHY_TEXT,
        source_id=uuid.uuid4(),
        embedding_provider=FakeEmbeddingProvider(),
        repository=repo,
    )

    assert result.chunks_added == 0
    assert repo.written == []
    assert len(result.errors) == 1
    assert "hierarki" in result.errors[0].message.lower()
    # A document-level hierarchy error is recorded to the Audit_Log.
    assert len(session.added) == 1


def test_result_not_ok_when_errors_present() -> None:
    session = FakeSession()
    repo = FakeChunkRepository()
    provider = FakeEmbeddingProvider(fail_substrings=["definisi"])

    result = index_document(
        session,
        text=THREE_CHUNK_TEXT,
        source_id=uuid.uuid4(),
        embedding_provider=provider,
        repository=repo,
    )
    assert not result.ok
    assert result.chunks_added == 2
    assert len(result.errors) == 1


def test_approved_document_source_type_is_honoured() -> None:
    session = FakeSession()
    repo = FakeChunkRepository()
    source_id = uuid.uuid4()

    result = index_document(
        session,
        text=THREE_CHUNK_TEXT,
        source_id=source_id,
        source_type=IndexSourceType.APPROVED_DOCUMENT,
        embedding_provider=FakeEmbeddingProvider(),
        repository=repo,
    )
    assert result.chunks_added == 3
    assert all(
        r.source_type is IndexSourceType.APPROVED_DOCUMENT for r in repo.written
    )
