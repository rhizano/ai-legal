"""Clause segmentation / partitioning over a parsed :class:`DocumentTree` (Task 12.1).

This module implements the *segmentation* slice of the Contract_Parser component
(design.md §5). Task 11.2 (``app.services.contract_parser``) produced a
hierarchical :class:`~app.services.document_tree.DocumentTree` from an uploaded
Contract_Document — Judul / Pasal / poin berhuruf / Tabel nodes preserving the
source order and parent/child nesting (Kebutuhan 9.1). This module turns that
tree into a *partition* of the document into clause-sized segments, one per
Pasal (Kebutuhan 9.2).

Scope boundary (Task 12.1 vs Task 12.2)
---------------------------------------
Task 12.1 is responsible for **segmentation / partitioning only**: deciding
*which* spans of the document become *which* clause, in order, with no source
text dropped or duplicated. Assigning a ``clause_type`` to each segment
(classification) is Task 12.2. The segments produced here are therefore a
lightweight, DB-free data structure (:class:`ClauseSegment`) carrying only the
information segmentation determines — ``order_index``, merged ``text``, and the
hierarchical ``node_path`` — not an ORM ``Clause`` and not a ``clause_type``.

Requirements covered (Task 12.1)
--------------------------------
- **Kebutuhan 9.1** — the segments preserve source order and nesting.
- **Kebutuhan 9.2** — each Pasal together with its subordinate lettered points
  (and any tables nested under the Pasal / its points) maps to one segment, with
  **no source text ignored** and **no source text duplicated** across segments
  (the partition invariant: the segment texts joined by ``"\\n"`` equal
  ``tree.full_text()``).
- **Kebutuhan 9.6** — a tree with no Pasal node yields an error and no segments.

Text that is not part of a Pasal (analysis scope)
-------------------------------------------------
The parser appends every prose line to the node before it, so text that follows
the last statement of a Pasal ends up *inside* that Pasal: the signature block
and attachments at the end of the document, a "BAB IV ..." chapter heading
between two Pasal, a page number. Left in place, that text is sent to retrieval
and to the judge as if it were part of the Pasal, which pollutes the citation
search for that clause.

The partition invariant forbids dropping it, so it is **split off into its own
segment** instead, flagged ``analyzable=False`` with a ``skip_reason``:

- ``"penutup"`` — closing statement and signature block ("Demikian perjanjian
  ini dibuat ...", "PIHAK PERTAMA / PIHAK KEDUA", city and date line, saksi).
  Only looked for in the **last** Pasal, where such blocks occur.
- ``"lampiran"`` — an attachment heading (Lampiran / Annex / Appendix /
  Schedule / Exhibit) and everything after it. Last Pasal only.
- ``"heading"`` — trailing chapter heading (BAB / BAGIAN / PARAGRAF / BUKU, plus
  its title line) or page marker at the end of any Pasal.
The preamble (title, parties) is **not** split off: it is stored as clause 0
because the parties' domicile, which decides which regional regulations apply, is
read from the clause texts.

Consumers persist and analyze only :attr:`SegmentationResult.analyzable_segments`
(renumbered ``0..N-1``). The Pasal text itself is never shortened except at
these boundaries, and a boundary is only accepted when it is unambiguous (a
heading-shaped line, or two or more signature-like lines in a row), so a Pasal
that merely mentions "Lampiran" in a sentence is untouched.

Text model
----------
Each node contributes its own ``text`` (``DocumentNode.text`` excludes
descendants' text, matching :meth:`DocumentTree.full_text`). A segment's ``text``
is the newline-join of its nodes' non-empty texts **in source (pre-order)
order**.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace

from app.services.document_tree import DocumentNode, DocumentTree, NodeKind

SKIP_HEADING = "heading"
SKIP_CLOSING = "penutup"
SKIP_ATTACHMENT = "lampiran"


class SegmentationError(Exception):
    """Raised when a :class:`DocumentTree` cannot be segmented into clauses.

    Signals Kebutuhan 9.6: the document has no Pasal-level structure, so
    segmentation must stop without producing any (partial) clause. Callers that
    prefer an error-bearing result object over an exception use
    :func:`segment` and branch on :attr:`SegmentationResult.error`; callers that
    prefer exception flow use :func:`segment_or_raise`.
    """

    def __init__(self, message: str | None = None) -> None:
        super().__init__(
            message
            or (
                "Struktur dokumen tidak dapat di-parse: tidak ditemukan "
                "struktur tingkat Pasal untuk disegmentasi."
            )
        )


@dataclass(frozen=True, slots=True)
class ClauseSegment:
    """One segmented span of a Contract_Document (Kebutuhan 9.2).

    - ``order_index`` — zero-based position among **all** segments, in source
      order. Use :attr:`SegmentationResult.analyzable_segments` for the
      renumbered list that is persisted.
    - ``text`` — the merged text of this span.
    - ``node_path`` — a ``>``-joined trail of the source nodes' locators, or a
      short label such as ``"(lampiran)"`` for a split-off span.
    - ``is_preamble`` — ``True`` only for the synthetic leading segment that
      carries pre-Pasal text.
    - ``analyzable`` — ``False`` for text that is not a legal statement of a
      Pasal (see the module docstring). Such a segment is neither stored as a
      Clause nor analyzed.
    - ``skip_reason`` — why it is not analyzable (``SKIP_*``), else ``None``.
    """

    order_index: int
    text: str
    node_path: str
    is_preamble: bool = False
    analyzable: bool = True
    skip_reason: str | None = None


@dataclass(frozen=True, slots=True)
class SegmentationResult:
    """The outcome of segmenting a :class:`DocumentTree`.

    - ``segments`` — every :class:`ClauseSegment` in source order, including the
      non-analyzable ones, so the partition invariant holds. Empty **only**
      together with an ``error`` (Kebutuhan 9.6).
    - ``error`` — ``None`` on success; otherwise a short message indicating the
      document structure could not be parsed.
    """

    segments: list[ClauseSegment] = field(default_factory=list)
    error: str | None = None

    @property
    def ok(self) -> bool:
        """True when segmentation succeeded (no error)."""
        return self.error is None

    @property
    def analyzable_segments(self) -> list[ClauseSegment]:
        """Segments to persist and analyze, renumbered ``0..N-1``."""
        kept = [s for s in self.segments if s.analyzable]
        return [replace(s, order_index=i) for i, s in enumerate(kept)]

    @property
    def skipped_segments(self) -> list[ClauseSegment]:
        """Segments left out of analysis (signature, attachment, headings...)."""
        return [s for s in self.segments if not s.analyzable]


# ---------------------------------------------------------------------------
# Line classifiers (pure, text-only)
# ---------------------------------------------------------------------------

_MONTHS = (
    "januari|februari|maret|april|mei|juni|juli|agustus|september|oktober|"
    "november|desember|january|february|march|may|june|july|august|october|december"
)

_ATTACHMENT_WORD_RE = re.compile(
    r"^(?:lampiran|attachment|annexure|annex|appendix|schedule|exhibit)\b[\s:.\-–—]*",
    re.IGNORECASE,
)
# What may follow the attachment word for the line to be a heading: nothing, an
# identifier ("1", "II", "A") with an optional title, or an all-caps title.
_ATTACHMENT_REST_RE = re.compile(
    r"(?:\d+|[IVXLC]+|[A-Z])(?:\s*[:.\-–—]\s*.{0,60}|\s+[A-Z0-9][^.;]{0,60})?"
)

_TESTIMONIUM_RE = re.compile(
    # "Demikian(lah) Perjanjian ini dibuat / ditandatangani ..."
    r"^(?:demikian(?:lah)?|dengan demikian)\b.{0,200}?"
    r"\b(?:dibuat|ditandatangani|disepakati|disetujui|diperbuat|ditetapkan)\b"
    # "Sebagai bukti, Para Pihak menandatangani ..."
    r"|^(?:sebagai|untuk) bukti\b.{0,200}?\b(?:menandatangani|ditandatangani|membubuhkan)\b"
    # "Perjanjian ini dibuat dalam rangkap 2 ..." (not "Perjanjian ini dibuat dalam
    # bahasa Indonesia", which is a provision).
    r"|^(?:perjanjian|kontrak|addendum|akta|surat|dokumen)\s+ini\s+(?:dibuat|ditandatangani)\b"
    r".{0,120}?\b(?:rangkap|bermeterai|bermaterai|pada hari|pada tanggal|oleh pejabat)\b"
    r"|^in witness whereof\b"
    r"|^(?:dibuat|ditandatangani)\b.{0,60}?\b(?:di|pada)\b",
    re.IGNORECASE,
)
_DATE_LINE_RE = re.compile(
    rf"^[A-Za-z][A-Za-z .]{{1,30}},\s*\d{{1,2}}\s+(?:{_MONTHS})\s+\d{{4}}\.?$",
    re.IGNORECASE,
)
_SAKSI_RE = re.compile(r"^(?:para\s+)?saksi(?:-saksi)?\s*[:.]?$", re.IGNORECASE)

_WEAK_SIGNATURE_RES = (
    re.compile(r"^(?:pihak\s+(?:pertama|kedua|ketiga)\s*,?\s*){1,3}$", re.IGNORECASE),
    re.compile(
        r"^(?:para pihak|yang menyetujui|menyetujui|mengetahui|disetujui oleh|tertanda|ttd\.?)"
        r"\s*[:,]?$",
        re.IGNORECASE,
    ),
    re.compile(r"\b(?:me?terai|tanda tangan|ttd)\b", re.IGNORECASE),
    re.compile(r"^[\s_.\-–—()]{4,}$"),
)

_PAGE_MARKER_RES = (
    re.compile(r"^(?:halaman|hal\.?|page)\s*\d+(?:\s*(?:dari|of|/)\s*\d+)?$", re.IGNORECASE),
    re.compile(r"^[-–—]\s*\d+\s*[-–—]$"),
    re.compile(r"^\d+\s*(?:dari|of|/)\s*\d+$", re.IGNORECASE),
)
_CHAPTER_RE = re.compile(
    r"^(?i:BAB|BAGIAN|PARAGRAF|BUKU)\s+(?:[IVXLCDM]+|\d+|KE[A-Z]+)\b(?P<rest>.*)$"
)


def trim_stored_pasal_text(text: str, *, is_last: bool) -> str:
    """Remove the non-clause tail from the stored text of one Pasal clause.

    Used when the original file cannot be parsed again, so the stored Clause text
    is the only source left. Applies the same boundary rules as :func:`segment`:
    the closing/signature/attachment tail only when ``is_last``, and trailing
    chapter headings or page markers always. The tail itself is dropped from the
    clause text; the original file still holds it.
    """
    lines = text.split("\n")
    if is_last:
        boundary = _find_tail_boundary(lines)
        if boundary is not None:
            lines = lines[: boundary[0]]
    cut = _split_trailing_headings(lines)
    return "\n".join(lines[:cut]).rstrip()


def _norm(line: str) -> str:
    """Line text without table pipes and extra whitespace."""
    return re.sub(r"\s+", " ", line.replace("|", " ")).strip()


def _is_short(n: str) -> bool:
    return len(n) <= 70 and len(n.split()) <= 10


def _is_attachment_heading(n: str) -> bool:
    m = _ATTACHMENT_WORD_RE.match(n)
    if m is None or len(n) > 80:
        return False
    rest = n[m.end() :].strip()
    if rest == "":
        return True
    return rest.isupper() or _ATTACHMENT_REST_RE.fullmatch(rest) is not None


def _strong_boundary_kind(n: str) -> str | None:
    """``SKIP_ATTACHMENT`` / ``SKIP_CLOSING`` for an unambiguous boundary line."""
    if not n:
        return None
    if _is_attachment_heading(n):
        return SKIP_ATTACHMENT
    if _TESTIMONIUM_RE.match(n) or _DATE_LINE_RE.match(n) or _SAKSI_RE.match(n):
        return SKIP_CLOSING
    return None


def _is_weak_signature(n: str) -> bool:
    return bool(n) and _is_short(n) and any(r.search(n) for r in _WEAK_SIGNATURE_RES)


def _is_page_marker(n: str) -> bool:
    return any(r.match(n) for r in _PAGE_MARKER_RES)


def _is_chapter_heading(n: str) -> bool:
    if len(n) > 80 or n.endswith((".", ";")):
        return False
    m = _CHAPTER_RE.match(n)
    if m is None:
        return False
    rest = m.group("rest").strip(" -–—:.")
    return rest == "" or rest.isupper()


def _is_caps_title(n: str) -> bool:
    return bool(n) and len(n) <= 80 and n.isupper() and not n.endswith((".", ";", ","))



def _find_tail_boundary(lines: list[str]) -> tuple[int, str] | None:
    """Index and reason where the closing/signature/attachment tail starts.

    ``lines[0]`` is the Pasal heading and is never part of the tail. The tail
    starts at the earliest of:

    - a strong boundary line (attachment heading, "Demikian ... dibuat ...",
      city-and-date line, saksi); or
    - a signature-like block: a weak signature line followed only by short lines
      up to the next strong boundary (or the end), with at least two weak lines
      in it. A single "PIHAK PERTAMA" line inside a notice address is not enough.
    """
    strong_idx: int | None = None
    strong_reason: str | None = None
    for i in range(1, len(lines)):
        kind = _strong_boundary_kind(_norm(lines[i]))
        if kind is not None:
            strong_idx, strong_reason = i, kind
            break

    limit = strong_idx if strong_idx is not None else len(lines)
    weak_idx: int | None = None
    for i in range(1, limit):
        if not _is_weak_signature(_norm(lines[i])):
            continue
        block = [_norm(x) for x in lines[i:limit]]
        if all(n == "" or _is_short(n) for n in block) and sum(
            _is_weak_signature(n) for n in block
        ) >= 2:
            weak_idx = i
            break

    if weak_idx is not None and (strong_idx is None or weak_idx < strong_idx):
        return weak_idx, SKIP_CLOSING
    if strong_idx is not None and strong_reason is not None:
        return strong_idx, strong_reason
    return None


def _split_trailing_headings(lines: list[str]) -> int:
    """Index where trailing chapter headings / page markers start (``len`` if none).

    Scans back over blank lines, page markers, chapter headings and all-caps
    title lines, then gives leading all-caps and blank lines of that run back to
    the Pasal: an all-caps line is only noise when a chapter heading or page
    marker sits above it. ``lines[0]`` (the Pasal heading) is never trimmed.
    """
    end = len(lines)
    i = end
    while i > 1:
        n = _norm(lines[i - 1])
        if n == "" or _is_page_marker(n) or _is_chapter_heading(n) or _is_caps_title(n):
            i -= 1
        else:
            break
    while i < end:
        n = _norm(lines[i])
        if n == "" or (_is_caps_title(n) and not _is_chapter_heading(n)):
            i += 1
        else:
            break
    return i


# ---------------------------------------------------------------------------
# Segmentation
# ---------------------------------------------------------------------------


def _node_locator(node: DocumentNode) -> str:
    """Return a short human-readable locator for a node's ``node_path`` trail.

    Prefers the node's ``identifier`` (e.g. ``"Pasal 1"``, ``"a"``); falls back
    to the node kind for nodes without an identifier (Judul/Tabel), so the trail
    is always meaningful.
    """
    return node.identifier if node.identifier else node.kind.value


def _collect_span(nodes: list[DocumentNode]) -> tuple[list[str], list[str]]:
    """Collect the texts and locators of ``nodes`` in given order.

    Each entry in ``nodes`` is expanded in pre-order (node then descendants) so a
    Pasal contributes its own text plus every subordinate poin/tabel text,
    preserving source order and nesting (Kebutuhan 9.1/9.2). Returns a
    ``(texts, locators)`` pair where ``texts`` holds every non-empty node text
    and ``locators`` holds the locator of every node in the span.
    """
    texts: list[str] = []
    locators: list[str] = []
    for top in nodes:
        for node in top.iter_preorder():
            locators.append(_node_locator(node))
            if node.text:
                texts.append(node.text)
    return texts, locators


def _span_segments(
    span: list[DocumentNode], *, is_last: bool, first_index: int
) -> list[ClauseSegment]:
    """Segments for one Pasal span: the Pasal itself plus any split-off tails."""
    texts, locators = _collect_span(span)
    lines = "\n".join(texts).split("\n")
    node_path = " > ".join(locators)

    tail_lines: list[str] = []
    tail_reason: str | None = None
    if is_last:
        boundary = _find_tail_boundary(lines)
        if boundary is not None:
            cut, tail_reason = boundary
            tail_lines = lines[cut:]
            lines = lines[:cut]

    heading_cut = _split_trailing_headings(lines)
    heading_lines = lines[heading_cut:]
    lines = lines[:heading_cut]

    out = [ClauseSegment(first_index, "\n".join(lines), node_path)]
    if heading_lines:
        out.append(
            ClauseSegment(
                first_index + len(out),
                "\n".join(heading_lines),
                "(heading)",
                analyzable=False,
                skip_reason=SKIP_HEADING,
            )
        )
    if tail_lines and tail_reason is not None:
        out.append(
            ClauseSegment(
                first_index + len(out),
                "\n".join(tail_lines),
                f"({tail_reason})",
                analyzable=False,
                skip_reason=tail_reason,
            )
        )
    return out


def segment(tree: DocumentTree) -> SegmentationResult:
    """Segment a parsed :class:`DocumentTree` into a clause partition (Task 12.1).

    Walks the tree's top-level nodes in source order (Kebutuhan 9.1) and maps
    each Pasal, together with its subordinate poin berhuruf and tables, to one
    :class:`ClauseSegment` (Kebutuhan 9.2). Text before the first Pasal becomes a
    leading preamble segment. Text at the end of a Pasal that does not belong to
    it (signature, attachment, chapter heading; see the module docstring) is
    split into its own segment with ``analyzable=False``. **No source text is
    dropped and none is duplicated**: the segment texts joined by ``"\\n"`` equal
    ``tree.full_text()``.

    Returns a :class:`SegmentationResult`:

    - on success, ``segments`` holds every segment in source order, ``order_index``
      running ``0..N-1``, and ``error`` is ``None``. Use
      :attr:`SegmentationResult.analyzable_segments` for what to persist.
    - when the tree has **no** Pasal node (Kebutuhan 9.6), segmentation stops and
      the result carries an ``error`` with an **empty** ``segments`` list.
    """
    top_level = tree.root.children

    # Kebutuhan 9.6: no Pasal-level structure → stop, no partial clauses.
    if not any(node.kind is NodeKind.PASAL for node in top_level):
        return SegmentationResult(
            segments=[],
            error=(
                "Struktur dokumen tidak dapat di-parse: tidak ditemukan "
                "struktur tingkat Pasal untuk disegmentasi."
            ),
        )

    # A top-level non-Pasal node before the first Pasal is preamble; one after a
    # Pasal is grouped with that Pasal so its text is retained. The tree is not
    # mutated.
    preamble_nodes: list[DocumentNode] = []
    pasal_spans: list[list[DocumentNode]] = []
    for node in top_level:
        if node.kind is NodeKind.PASAL:
            pasal_spans.append([node])
        elif not pasal_spans:
            preamble_nodes.append(node)
        else:
            pasal_spans[-1].append(node)

    segments: list[ClauseSegment] = []

    if preamble_nodes:
        texts, locators = _collect_span(preamble_nodes)
        # The preamble stays analyzable: the parties' domicile, which decides
        # which regional regulations apply, is read from it (see
        # ``extract_contract_jurisdiction``).
        segments.append(
            ClauseSegment(
                order_index=0,
                text="\n".join(texts),
                node_path=" > ".join(locators),
                is_preamble=True,
            )
        )

    last = len(pasal_spans) - 1
    for position, span in enumerate(pasal_spans):
        segments.extend(
            _span_segments(span, is_last=position == last, first_index=len(segments))
        )

    return SegmentationResult(segments=segments, error=None)


def segment_or_raise(tree: DocumentTree) -> list[ClauseSegment]:
    """Like :func:`segment` but raise on a tree with no Pasal structure.

    Raises :class:`SegmentationError` when no Pasal-level structure is present
    (Kebutuhan 9.6); otherwise returns the ordered clause segments (all of them,
    including the non-analyzable ones).
    """
    result = segment(tree)
    if result.error is not None:
        raise SegmentationError(result.error)
    return result.segments


__all__ = [
    "trim_stored_pasal_text",
    "SKIP_ATTACHMENT",
    "SKIP_CLOSING",
    "SKIP_HEADING",
    "ClauseSegment",
    "SegmentationError",
    "SegmentationResult",
    "segment",
    "segment_or_raise",
]
