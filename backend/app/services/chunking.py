"""Hierarchy-aware chunking for Regulation_Document text (Task 6.1).

This module implements the *chunking* slice of the Indexer component
(design.md §4). It turns the raw text of a Regulation_Document into a list of
hierarchy-aware chunks following the legal Pasal/Ayat structure, so that a later
task (6.2) can embed each chunk and write it to the Hybrid_Search_Index.

Scope (Task 6.1 only)
---------------------
This module is responsible for chunking **and nothing else**. Embedding
generation and writing to the Hybrid_Search_Index are Task 6.2; query retrieval
is Task 6.3. Audit/error *logging* to a store is left to the Indexer wiring in
Task 6.2 — here we only surface a clear, structured error signal the Indexer
will consume.

Requirements covered (Task 6.1)
-------------------------------
- **Kebutuhan 5.1** — chunk a Regulation_Document along its Pasal/Ayat
  boundaries so that each chunk corresponds to exactly one Ayat, or to one Pasal
  when that Pasal has no Ayat.
- **Kebutuhan 5.2** — when a document has no parseable Pasal/Ayat boundary,
  produce **no** chunks and return an error signal indicating that the legal
  hierarchy could not be determined. The caller (Indexer, Task 6.2) uses this
  signal to reject the document without adding any chunk and to log the error.
- **Kebutuhan 5.3** — attach the source provision's Pasal and Ayat identifiers
  to every produced chunk.
- **Kebutuhan 5.4** — when a source provision has no Ayat identifier, attach the
  Pasal identifier and mark the Ayat identifier as absent (``ayat=None``).

Recognised patterns
--------------------
The parser is deliberately small, deterministic, and documented so its behaviour
is testable.

- **Pasal boundary** — a line that starts (after optional whitespace) with the
  word ``Pasal`` followed by a number, optionally with a trailing letter suffix
  (e.g. ``Pasal 1``, ``Pasal 12A``). Matching is case-insensitive on the keyword
  but the canonical identifier is normalised to ``Pasal <N>`` (preserving a
  letter suffix, upper-cased). The match must be the first token on the line so
  that in-prose mentions like "... sebagaimana dimaksud dalam Pasal 5 ..." do
  **not** start a new Pasal.
- **Ayat boundary** — a line that starts (after optional whitespace) with an
  Ayat marker in one of the common Indonesian forms:
    * ``(1)`` / ``(2)`` ... — a parenthesised number, the dominant legislative
      form; the canonical identifier is ``(N)``.
    * ``Ayat (1)`` / ``ayat 1`` — the explicit keyword form; normalised to
      ``(N)``.
  As with Pasal, the marker must be the first token on the line so parenthesised
  references inside prose do not create spurious Ayat.

Any text appearing under a Pasal heading *before* its first Ayat marker (a
"chapeau"/opening sentence) is retained and merged into that Pasal's first Ayat
chunk when Ayat exist, or forms the Pasal-level chunk when no Ayat exist, so no
source text is dropped.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

# ---------------------------------------------------------------------------
# Recognised boundary patterns (documented above)
# ---------------------------------------------------------------------------

#: A Pasal heading: the keyword ``Pasal`` as the first token on a line followed
#: by a number and an optional single-letter suffix (e.g. ``Pasal 12A``).
_PASAL_RE = re.compile(r"^\s*Pasal\s+(\d+[A-Za-z]?)\s*$", re.IGNORECASE)

#: An Ayat marker as the first token on a line. Two accepted forms:
#:   - a bare parenthesised number: ``(1)`` possibly followed by text.
#:   - the keyword form ``Ayat (1)`` / ``ayat 1`` possibly followed by text.
#: The capturing group isolates the Ayat number used to build the ``(N)``
#: canonical identifier.
_AYAT_PAREN_RE = re.compile(r"^\s*\((\d+)\)\s*(.*)$", re.DOTALL)
_AYAT_KEYWORD_RE = re.compile(r"^\s*Ayat\s+\(?(\d+)\)?\s*(.*)$", re.IGNORECASE | re.DOTALL)


class ChunkingError(Exception):
    """Base class for chunking failures."""


class HierarchyNotFoundError(ChunkingError):
    """Raised when a Regulation_Document has no parseable Pasal/Ayat boundary.

    Signals Kebutuhan 5.2: the legal hierarchy could not be determined, so **no**
    chunk may be produced. The Indexer (Task 6.2) catches this to reject the
    document without adding any chunk to the Hybrid_Search_Index and to record an
    error indicating the hierarchy is indeterminate.
    """

    def __init__(self, message: str | None = None) -> None:
        super().__init__(
            message
            or (
                "Hierarki hukum tidak dapat ditentukan: dokumen tidak memiliki "
                "batas Pasal/Ayat yang dapat di-parse."
            )
        )


@dataclass(frozen=True, slots=True)
class Chunk:
    """A single hierarchy-aware chunk of a Regulation_Document (Kebutuhan 5.1, 5.3, 5.4).

    - ``text`` — the provision text carried by this chunk (one Ayat's text, or a
      whole Pasal's text when the Pasal has no Ayat).
    - ``pasal`` — the canonical Pasal identifier of the source provision
      (e.g. ``"Pasal 5"``); always present (Kebutuhan 5.3).
    - ``ayat`` — the canonical Ayat identifier (e.g. ``"(2)"``) or ``None`` when
      the source provision has no Ayat, in which case the Ayat is *absent*
      (Kebutuhan 5.4).
    - ``order`` — the zero-based sequential position of this chunk in the
      document, preserving source order for stable downstream indexing.
    """

    text: str
    pasal: str
    ayat: str | None
    order: int

    @property
    def ayat_absent(self) -> bool:
        """True when this chunk's source provision has no Ayat (Kebutuhan 5.4)."""
        return self.ayat is None

    @property
    def source_ref(self) -> str:
        """A human-readable source locator, e.g. ``"Pasal 5 (2)"`` or ``"Pasal 5"``."""
        return f"{self.pasal} {self.ayat}" if self.ayat is not None else self.pasal


@dataclass(frozen=True, slots=True)
class ChunkingResult:
    """The outcome of chunking a Regulation_Document.

    - ``chunks`` — the produced chunks in source order (one per Ayat, or one per
      Pasal without Ayat). Empty only together with an ``error``.
    - ``error`` — ``None`` on success; otherwise a short message describing why
      no chunk could be produced (Kebutuhan 5.2). When set, ``chunks`` is always
      empty so a caller can treat a non-``None`` error as "reject, add nothing".
    """

    chunks: list[Chunk] = field(default_factory=list)
    error: str | None = None

    @property
    def ok(self) -> bool:
        """True when chunking succeeded and at least one chunk was produced."""
        return self.error is None


# ---------------------------------------------------------------------------
# Internal parsing helpers
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class _PasalBlock:
    """A Pasal heading and the raw lines that belong to it (pre-Ayat split)."""

    pasal: str
    lines: list[str] = field(default_factory=list)


def _normalise_pasal(raw_number: str) -> str:
    """Return the canonical Pasal identifier ``"Pasal <N>"`` for a matched number.

    A trailing letter suffix (``12a``) is upper-cased (``Pasal 12A``) so the
    identifier is stable regardless of the source's casing.
    """
    return f"Pasal {raw_number.upper()}"


def _match_ayat(line: str) -> tuple[str, str] | None:
    """Return ``(ayat_identifier, remainder_text)`` if ``line`` opens an Ayat.

    Recognises the parenthesised form ``(N)`` and the keyword form
    ``Ayat (N)`` / ``ayat N`` (see module docstring). Returns ``None`` when the
    line does not start with an Ayat marker, so parenthesised references inside
    prose are not mistaken for Ayat boundaries.
    """
    paren = _AYAT_PAREN_RE.match(line)
    if paren is not None:
        return f"({paren.group(1)})", paren.group(2)
    keyword = _AYAT_KEYWORD_RE.match(line)
    if keyword is not None:
        return f"({keyword.group(1)})", keyword.group(2)
    return None


def _split_into_pasal_blocks(text: str) -> list[_PasalBlock]:
    """Group the document lines into per-Pasal blocks in source order.

    Lines appearing before the first Pasal heading are discarded (they are the
    document preamble/title, not provision text). A Pasal heading line itself is
    not retained in the block body; only the lines under it are.
    """
    blocks: list[_PasalBlock] = []
    current: _PasalBlock | None = None
    for line in text.splitlines():
        pasal_match = _PASAL_RE.match(line)
        if pasal_match is not None:
            current = _PasalBlock(pasal=_normalise_pasal(pasal_match.group(1)))
            blocks.append(current)
            continue
        if current is not None:
            current.lines.append(line)
    return blocks


def _chunk_pasal_block(block: _PasalBlock, next_order: int) -> list[Chunk]:
    """Turn one Pasal block into chunks (one per Ayat, or one for the Pasal).

    Splits the block's lines on Ayat markers. Any lines preceding the first Ayat
    marker (the Pasal chapeau) are prepended to the first Ayat's text so no
    source text is lost. When the block contains no Ayat marker, the whole block
    becomes a single Pasal-level chunk with ``ayat=None`` (Kebutuhan 5.1, 5.4).
    """
    # Partition the block lines into an optional leading chapeau and a list of
    # (ayat_id, [lines]) segments.
    chapeau: list[str] = []
    segments: list[tuple[str, list[str]]] = []
    for line in block.lines:
        matched = _match_ayat(line)
        if matched is not None:
            ayat_id, remainder = matched
            segments.append((ayat_id, [remainder] if remainder else []))
        elif segments:
            segments[-1][1].append(line)
        else:
            chapeau.append(line)

    order = next_order
    if not segments:
        # No Ayat in this Pasal → a single Pasal-level chunk (Kebutuhan 5.1/5.4).
        text = _join_lines(chapeau)
        return [Chunk(text=text, pasal=block.pasal, ayat=None, order=order)]

    chunks: list[Chunk] = []
    chapeau_text = _join_lines(chapeau)
    for index, (ayat_id, lines) in enumerate(segments):
        body = _join_lines(lines)
        # Merge the Pasal chapeau into the first Ayat chunk so opening text under
        # the Pasal heading is preserved rather than dropped.
        if index == 0 and chapeau_text:
            text = f"{chapeau_text}\n{body}".strip() if body else chapeau_text
        else:
            text = body
        chunks.append(
            Chunk(text=text, pasal=block.pasal, ayat=ayat_id, order=order)
        )
        order += 1
    return chunks


def _join_lines(lines: list[str]) -> str:
    """Join lines, trimming trailing blank lines and surrounding whitespace."""
    return "\n".join(lines).strip()


def chunk_regulation_text(text: str) -> ChunkingResult:
    """Chunk a Regulation_Document's text along Pasal/Ayat boundaries.

    Produces one :class:`Chunk` per Ayat, or one chunk per Pasal when a Pasal has
    no Ayat (Kebutuhan 5.1). Every chunk carries its source Pasal identifier, and
    its Ayat identifier when present or ``None`` to mark the Ayat absent
    (Kebutuhan 5.3, 5.4). Chunks are returned in source order via ``Chunk.order``.

    When no Pasal boundary can be parsed from ``text``, returns a
    :class:`ChunkingResult` with an ``error`` and **no** chunks (Kebutuhan 5.2);
    the Indexer uses that signal to reject the document and log a hierarchy error.
    """
    blocks = _split_into_pasal_blocks(text)
    if not blocks:
        # No parseable Pasal boundary at all → hierarchy indeterminate.
        return ChunkingResult(
            chunks=[],
            error=(
                "Hierarki hukum tidak dapat ditentukan: tidak ditemukan batas "
                "Pasal yang dapat di-parse."
            ),
        )

    chunks: list[Chunk] = []
    for block in blocks:
        chunks.extend(_chunk_pasal_block(block, next_order=len(chunks)))

    return ChunkingResult(chunks=chunks, error=None)


#: Target size of a plain-text (article) chunk, in characters.
PLAIN_CHUNK_MAX_CHARS = 1200


def chunk_plain_text(text: str, max_chars: int = PLAIN_CHUNK_MAX_CHARS) -> ChunkingResult:
    """Chunk prose without a Pasal/Ayat hierarchy (e.g. a Legal_Article).

    Paragraphs (blank-line separated, or single lines when there are no blank
    lines) are packed into chunks of at most ``max_chars``; a longer paragraph
    is split on whitespace. Each chunk is labelled ``"Bagian N"`` in ``pasal``
    and has no Ayat. Returns an error and no chunks for empty text.
    """
    raw = (text or "").replace("\r\n", "\n")
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", raw) if p.strip()]
    if len(paragraphs) <= 1:
        paragraphs = [p.strip() for p in raw.split("\n") if p.strip()]
    pieces: list[str] = []
    for para in paragraphs:
        para = " ".join(para.split())
        while len(para) > max_chars:
            cut = para.rfind(" ", 0, max_chars)
            cut = cut if cut > 0 else max_chars
            pieces.append(para[:cut].strip())
            para = para[cut:].strip()
        if para:
            pieces.append(para)
    texts: list[str] = []
    for piece in pieces:
        if texts and len(texts[-1]) + 1 + len(piece) <= max_chars:
            texts[-1] = f"{texts[-1]}\n{piece}"
        else:
            texts.append(piece)
    if not texts:
        return ChunkingResult(chunks=[], error="Teks dokumen kosong.")
    return ChunkingResult(
        chunks=[
            Chunk(text=t, pasal=f"Bagian {i + 1}", ayat=None, order=i)
            for i, t in enumerate(texts)
        ],
        error=None,
    )


def chunk_regulation_text_or_raise(text: str) -> list[Chunk]:
    """Like :func:`chunk_regulation_text` but raise on an indeterminate hierarchy.

    Convenience wrapper for callers that prefer an exception to an error-bearing
    result. Raises :class:`HierarchyNotFoundError` when no Pasal/Ayat boundary is
    parseable (Kebutuhan 5.2); otherwise returns the produced chunks.
    """
    result = chunk_regulation_text(text)
    if result.error is not None:
        raise HierarchyNotFoundError(result.error)
    return result.chunks
