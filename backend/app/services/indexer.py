"""Indexer — embed chunks and write them to the Hybrid_Search_Index (Task 6.2).

This module implements the embedding + write slice of the Indexer component
(design.md §4). It builds on the hierarchy-aware chunker (Task 6.1,
``app.services.chunking``): given a Regulation_Document's text it chunks the
document, creates a dense embedding and a BM25/``tsvector`` representation for
each chunk, and writes the chunks to the Hybrid_Search_Index (Kebutuhan 5.5).
The combined dense+sparse *retrieval* query is Task 6.3.

Requirements covered (Task 6.2)
-------------------------------
- **Kebutuhan 5.5** — for each produced chunk, create a dense embedding (Vertex
  AI on-cloud / Ollama on-prem) *and* a BM25/``tsvector`` sparse representation,
  and write both to the index (pgvector column + full-text index).
- **Kebutuhan 5.6** — if embedding a single chunk fails, that chunk is
  **skipped** (not written), the index is left unchanged for that chunk, the
  error is recorded (returned in ``errors`` and appended to the Audit_Log), and
  indexing **continues** with the remaining chunks.
- **Kebutuhan 5.2** (via the chunker) — when the document has no parseable
  Pasal/Ayat hierarchy, no chunk is added and the hierarchy error is propagated.

Repository abstraction & testability
-------------------------------------
The ``vector`` and ``tsvector`` columns are PostgreSQL-specific and need a live
database to materialise. To keep the indexer unit-testable without PostgreSQL,
the write path is hidden behind the :class:`ChunkRepository` protocol. The
production implementation (:class:`SqlAlchemyChunkRepository`) persists ``Chunk``
rows and builds the ``tsvector`` with ``to_tsvector`` in the database; tests
pass a fake repository that records the rows in memory.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Protocol

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models.chunk import Chunk
from app.models.enums import IndexSourceType
from app.services.audit_log import Actor, AuditLogEntry, append
from app.services.chunking import Chunk as ProducedChunk
from app.services.chunking import chunk_plain_text, chunk_regulation_text
from app.services.embeddings import EmbeddingProvider, get_embedding_provider

#: Default PostgreSQL text-search configuration used to build the BM25/tsvector
#: representation. ``simple`` avoids a language-specific stemmer, which is a safe
#: default for mixed Indonesian legal text; it can be revisited in Task 6.3.
DEFAULT_TS_CONFIG = "simple"

#: Audit event types recorded by the indexer.
EVENT_CHUNK_EMBED_FAILED = "index.chunk.embed_failed"
EVENT_HIERARCHY_ERROR = "index.document.hierarchy_error"


@dataclass(frozen=True, slots=True)
class ChunkToWrite:
    """A fully-prepared chunk row ready to be persisted by a repository.

    Carries the embedded vector and the raw ``text`` (the repository turns the
    text into a ``tsvector`` at write time), plus the source reference and the
    hierarchical locators mirroring the produced chunk.
    """

    source_type: IndexSourceType
    source_id: uuid.UUID
    pasal: str
    ayat: str | None
    order_index: int
    text: str
    embedding: list[float]


class ChunkRepository(Protocol):
    """Write path for Hybrid_Search_Index chunks.

    Abstracts the PostgreSQL-specific ``vector`` / ``tsvector`` write so the
    indexer can be exercised without a live database. Implementations persist
    one chunk per call and build the sparse ``tsvector`` from ``chunk.text``.
    """

    def add_chunk(self, chunk: ChunkToWrite) -> uuid.UUID:
        """Persist one chunk and return its new id."""
        ...


class SqlAlchemyChunkRepository:
    """Production :class:`ChunkRepository` backed by a SQLAlchemy ``Session``.

    Persists a ``Chunk`` row, storing the dense embedding in the pgvector column
    and building the sparse ``tsvector`` in the database with
    ``to_tsvector(:config, :text)`` (Kebutuhan 5.5). The insert is flushed so a
    failure surfaces immediately; the caller owns the commit boundary (so the
    chunk write and the Audit_Log entry commit together).
    """

    def __init__(self, session: Session, ts_config: str = DEFAULT_TS_CONFIG) -> None:
        self._session = session
        self._ts_config = ts_config

    def add_chunk(self, chunk: ChunkToWrite) -> uuid.UUID:
        record = Chunk(
            source_type=chunk.source_type.value,
            source_id=chunk.source_id,
            pasal=chunk.pasal,
            ayat=chunk.ayat,
            order_index=chunk.order_index,
            text=chunk.text,
            embedding=chunk.embedding,
            # Build the BM25/tsvector representation in the database so it uses
            # PostgreSQL's full-text machinery (GIN-indexed in migration 0005).
            text_search=func.to_tsvector(self._ts_config, chunk.text),
        )
        self._session.add(record)
        self._session.flush()
        return record.id


@dataclass(frozen=True, slots=True)
class IndexingError:
    """One per-chunk (or document-level) indexing error (Kebutuhan 5.6, 5.2)."""

    message: str
    order_index: int | None = None
    pasal: str | None = None
    ayat: str | None = None


@dataclass(frozen=True, slots=True)
class IndexResult:
    """The outcome of indexing one document.

    - ``chunks_added`` — number of chunks successfully embedded and written.
    - ``errors`` — per-chunk embedding failures that were skipped (Kebutuhan
      5.6), or a single document-level hierarchy error (Kebutuhan 5.2). When a
      hierarchy error occurs, ``chunks_added`` is 0 and no chunk is written.
    """

    chunks_added: int = 0
    errors: list[IndexingError] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        """True when at least one chunk was written and no errors occurred."""
        return self.chunks_added > 0 and not self.errors


def index_document(
    session: Session,
    *,
    text: str,
    source_id: uuid.UUID,
    source_type: IndexSourceType = IndexSourceType.REGULATION_DOCUMENT,
    embedding_provider: EmbeddingProvider | None = None,
    repository: ChunkRepository | None = None,
    actor: Actor | None = None,
) -> IndexResult:
    """Chunk, embed, and write a document's chunks to the Hybrid_Search_Index.

    Pipeline (Kebutuhan 5.5):

    1. Chunk ``text`` along its Pasal/Ayat hierarchy (Task 6.1).
    2. For each chunk, create a dense embedding and (via the repository) a
       BM25/``tsvector`` representation, then write the chunk.

    Failure handling:

    - **Hierarchy indeterminate (Kebutuhan 5.2):** if chunking returns an error,
      no chunk is written, a single document-level error is returned, and the
      event is recorded to the Audit_Log.
    - **Per-chunk embedding failure (Kebutuhan 5.6):** if embedding a chunk
      raises, that chunk is skipped (not written), the error is appended to
      ``errors`` and to the Audit_Log, and indexing continues with the rest. The
      index is left unchanged for the skipped chunk.

    ``embedding_provider`` / ``repository`` default to the configured provider
    and a :class:`SqlAlchemyChunkRepository` over ``session``; tests override
    both so no network/database is required. The caller owns the transaction:
    this function flushes writes but does not commit.
    """
    provider = (
        embedding_provider
        if embedding_provider is not None
        else get_embedding_provider()
    )
    repo = repository if repository is not None else SqlAlchemyChunkRepository(session)
    actor = actor if actor is not None else Actor(component="Indexer")
    resource_ref = f"{source_type.value}:{source_id}"

    # A Legal_Article is prose without Pasal/Ayat; chunk it by paragraph.
    chunking = (
        chunk_plain_text(text)
        if source_type is IndexSourceType.LEGAL_ARTICLE
        else chunk_regulation_text(text)
    )
    if chunking.error is not None:
        # Kebutuhan 5.2: no parseable hierarchy → add nothing, record the error.
        append(
            session,
            AuditLogEntry(
                event_type=EVENT_HIERARCHY_ERROR,
                actor=actor,
                resource_ref=resource_ref,
                new_value={"error": chunking.error},
            ),
        )
        return IndexResult(chunks_added=0, errors=[IndexingError(message=chunking.error)])

    errors: list[IndexingError] = []
    chunks_added = 0
    batched = _embed_all(provider, chunking.chunks)
    for position, produced in enumerate(chunking.chunks):
        embedding = (
            batched[position] if batched is not None else _embed_chunk(provider, produced)
        )
        if embedding is None:
            # Kebutuhan 5.6: skip this chunk, leave the index unchanged for it,
            # record the error, and continue with the remaining chunks.
            error = IndexingError(
                message=f"gagal membuat embedding untuk chunk {produced.source_ref}",
                order_index=produced.order,
                pasal=produced.pasal,
                ayat=produced.ayat,
            )
            errors.append(error)
            append(
                session,
                AuditLogEntry(
                    event_type=EVENT_CHUNK_EMBED_FAILED,
                    actor=actor,
                    resource_ref=resource_ref,
                    new_value={
                        "order_index": produced.order,
                        "pasal": produced.pasal,
                        "ayat": produced.ayat,
                    },
                ),
            )
            continue

        repo.add_chunk(
            ChunkToWrite(
                source_type=source_type,
                source_id=source_id,
                pasal=produced.pasal,
                ayat=produced.ayat,
                order_index=produced.order,
                text=produced.text,
                embedding=embedding,
            )
        )
        chunks_added += 1

    return IndexResult(chunks_added=chunks_added, errors=errors)


def _embed_all(
    provider: EmbeddingProvider, chunks: list[ProducedChunk]
) -> list[list[float]] | None:
    """Embed every chunk in one provider call, or ``None`` to fall back per chunk.

    One batched request is much faster than one request per chunk for network
    providers. Any failure or malformed result returns ``None`` so the caller
    falls back to :func:`_embed_chunk`, which keeps the per-chunk skip semantics
    of Kebutuhan 5.6.
    """
    if len(chunks) < 2:
        return None
    try:
        vectors = provider.embed([c.text for c in chunks])
    except Exception:
        return None
    if len(vectors) != len(chunks) or any(len(v) != provider.dim for v in vectors):
        return None
    return vectors


def _embed_chunk(
    provider: EmbeddingProvider, chunk: ProducedChunk
) -> list[float] | None:
    """Embed one chunk, returning ``None`` when the provider fails (Kebutuhan 5.6).

    Any exception from the provider (an :class:`EmbeddingError`, a network
    error, or a malformed response) is treated as a per-chunk failure so the
    indexer can skip the chunk and continue. A provider that returns a vector of
    the wrong width is also treated as a failure, since the stored column has a
    fixed dimension.
    """
    try:
        vectors = provider.embed([chunk.text])
    except Exception:
        return None
    if not vectors:
        return None
    vector = vectors[0]
    if len(vector) != provider.dim:
        return None
    return vector

