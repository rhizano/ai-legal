"""Tests for clause segmentation / partitioning (Task 12.1).

Covers ``app.services.clause_segmentation``: turning a parsed
:class:`~app.services.document_tree.DocumentTree` into an ordered partition of
clause segments — exactly one segment per Pasal (merging its subordinate poin
berhuruf and tables), a dedicated leading preamble segment for pre-Pasal text,
sequential ``order_index``, and the "no Pasal structure → error, no partial
clauses" failure contract.

Requirements under test (Task 12.1 → Kebutuhan 9.1, 9.2, 9.6)
-------------------------------------------------------------
- **9.1** — the segmenter walks the hierarchical representation (Judul / Pasal /
  poin berhuruf / Tabel) in source order and keeps each Pasal's subordinate text
  with it, preserving the original order and nesting.
- **9.2** — each Pasal + its subordinate lettered points maps to **exactly one**
  Clause; the produced segments partition the source text with **no text
  ignored and none duplicated** (the partition invariant).
- **9.6** — a tree with no Pasal-level structure → segmentation stops, returns
  **no** partial clause set, and returns an error result.

Environment note
----------------
These are pure-Python unit/property tests over a ``DocumentTree``. They do not
touch PostgreSQL, the object store, or any network service: trees are built
either directly or via the deterministic ``build_tree_from_pages`` helper (the
same construction the real parser uses), so segmentation is exercised exactly as
it will run against parser output, without a DB-backed ORM ``Clause``.
"""

from __future__ import annotations

from hypothesis import given, settings
from hypothesis import strategies as st

from app.services.clause_segmentation import (
    ClauseSegment,
    SegmentationError,
    SegmentationResult,
    segment,
    segment_or_raise,
)
from app.services.contract_parser import ParsedPage, build_tree_from_pages
from app.services.document_tree import DocumentNode, DocumentTree, NodeKind

# ---------------------------------------------------------------------------
# Shared fixtures (model what the parser would have produced)
# ---------------------------------------------------------------------------

# A document with a title, two Pasal, lettered points under Pasal 1, and a table
# under Pasal 2 — the same shape as the parser's own test fixture.
DOCX_PAGES = [
    ParsedPage(
        number=1,
        has_text_layer=True,
        text=(
            "PERJANJIAN KERJA SAMA\n"
            "Pasal 1\n"
            "Para pihak sepakat atas hal berikut:\n"
            "a. menjaga kerahasiaan;\n"
            "b. memenuhi kewajiban.\n"
            "Pasal 2\n"
            "Ketentuan penutup.\n"
            "| No | Keterangan |\n"
            "| 1 | Lampiran A |\n"
        ),
    )
]


def _tree(pages: list[ParsedPage]) -> DocumentTree:
    return build_tree_from_pages(pages)


# ===========================================================================
# Kebutuhan 9.2 — one segment per Pasal, subordinate poin/tabel merged
# ===========================================================================


def test_one_segment_per_pasal_with_subordinate_points_and_table() -> None:
    result = segment(_tree(DOCX_PAGES))

    assert result.ok
    assert result.error is None

    # Leading preamble (title) + one segment per Pasal = 3 segments.
    assert len(result.segments) == 3
    preamble, pasal1, pasal2 = result.segments

    assert preamble.is_preamble
    assert "PERJANJIAN KERJA SAMA" in preamble.text

    # Pasal 1 is a single Clause merging its two lettered points (Kebutuhan 9.2).
    assert not pasal1.is_preamble
    assert "Pasal 1" in pasal1.text
    assert "menjaga kerahasiaan" in pasal1.text
    assert "memenuhi kewajiban" in pasal1.text
    assert "a" in pasal1.node_path.split(" > ")
    assert "b" in pasal1.node_path.split(" > ")

    # Pasal 2 is a single Clause merging its table (Kebutuhan 9.2).
    assert "Pasal 2" in pasal2.text
    assert "Lampiran A" in pasal2.text


def test_order_index_is_sequential_from_zero() -> None:
    result = segment(_tree(DOCX_PAGES))
    assert [s.order_index for s in result.segments] == [0, 1, 2]


def test_no_preamble_when_document_starts_with_pasal() -> None:
    pages = [
        ParsedPage(
            number=1,
            has_text_layer=True,
            text="Pasal 1\nIsi pasal satu.\nPasal 2\nIsi pasal dua.\n",
        )
    ]
    result = segment(_tree(pages))

    assert result.ok
    # No leading title → no preamble segment; first Pasal is order_index 0.
    assert len(result.segments) == 2
    assert all(not s.is_preamble for s in result.segments)
    assert result.segments[0].order_index == 0
    assert "Pasal 1" in result.segments[0].text
    assert "Pasal 2" in result.segments[1].text


# ===========================================================================
# Kebutuhan 9.2 — partition invariant: union == source text, no duplication
# ===========================================================================


def test_partition_union_equals_source_text_without_duplication() -> None:
    tree = _tree(DOCX_PAGES)
    result = segment(tree)

    assert result.ok
    # Concatenating every segment's text in order reproduces the tree's full
    # text exactly: no source text is dropped (union covers everything) and none
    # is duplicated (concatenation length matches).
    joined = "\n".join(s.text for s in result.segments)
    assert joined == tree.full_text()


def test_every_source_node_text_appears_in_exactly_one_segment() -> None:
    tree = _tree(DOCX_PAGES)
    result = segment(tree)

    node_texts = [n.text for n in tree.nodes() if n.text]
    for node_text in node_texts:
        containing = [s for s in result.segments if node_text in s.text]
        # Each node's text is carried by exactly one segment (no overlap).
        assert len(containing) == 1


# ===========================================================================
# Kebutuhan 9.6 — no Pasal structure → error, no partial clause set
# ===========================================================================


def test_tree_without_pasal_returns_error_and_no_segments() -> None:
    pages = [
        ParsedPage(
            number=1,
            has_text_layer=True,
            text=(
                "Dokumen biasa tanpa struktur hukum.\n"
                "Tidak ada penanda Pasal di sini.\n"
            ),
        )
    ]
    result = segment(_tree(pages))

    assert not result.ok
    assert result.error is not None
    assert result.segments == []


def test_empty_tree_returns_error_and_no_segments() -> None:
    result = segment(DocumentTree())
    assert not result.ok
    assert result.segments == []


def test_segment_or_raise_raises_without_pasal() -> None:
    tree = DocumentTree()
    tree.root.add(DocumentNode(kind=NodeKind.JUDUL, text="Judul saja"))
    try:
        segment_or_raise(tree)
    except SegmentationError as exc:
        assert "Pasal" in str(exc)
    else:  # pragma: no cover - the call must raise
        raise AssertionError("expected SegmentationError")


def test_segment_or_raise_returns_segments_on_success() -> None:
    segments = segment_or_raise(_tree(DOCX_PAGES))
    assert len(segments) == 3
    assert all(isinstance(s, ClauseSegment) for s in segments)


# ===========================================================================
# Top-level non-Pasal node after a Pasal is attached (no text dropped)
# ===========================================================================


def test_trailing_top_level_node_is_attached_to_last_pasal() -> None:
    # Build a tree where a Judul node appears at the top level *after* a Pasal
    # (not nested under it). Its text must still land in exactly one segment.
    tree = DocumentTree()
    tree.root.add(DocumentNode(kind=NodeKind.PASAL, text="Pasal 1", identifier="Pasal 1"))
    tree.root.add(DocumentNode(kind=NodeKind.JUDUL, text="LAMPIRAN"))

    result = segment(tree)

    assert result.ok
    # Single Pasal → single segment carrying both the Pasal and the trailing node.
    assert len(result.segments) == 1
    assert "Pasal 1" in result.segments[0].text
    assert "LAMPIRAN" in result.segments[0].text
    # Partition still holds against the tree's full text.
    assert result.segments[0].text == tree.full_text()


# ===========================================================================
# Light property-based coverage (functional; formal Property 11 is Task 12.3)
# ===========================================================================
#
# For any document built from a known number of Pasal, each carrying a known
# number of lettered points, segmentation produces exactly one segment per Pasal
# (plus a leading preamble when there is pre-Pasal text), order_index is a
# contiguous 0..N-1 sequence, and the concatenation of all segment texts equals
# the source tree's full text — the partition invariant (Kebutuhan 9.2).


@settings(max_examples=100)
@given(
    poin_counts=st.lists(st.integers(min_value=0, max_value=5), min_size=1, max_size=8),
    with_title=st.booleans(),
)
def test_segmentation_is_a_partition_over_arbitrary_documents(
    poin_counts: list[int], with_title: bool
) -> None:
    lines: list[str] = []
    if with_title:
        lines.append("PERJANJIAN CONTOH")
    for pasal_index, n_poin in enumerate(poin_counts, start=1):
        lines.append(f"Pasal {pasal_index}")
        lines.append(f"Isi pokok pasal {pasal_index}.")
        for poin_index in range(n_poin):
            letter = chr(ord("a") + poin_index)
            lines.append(f"{letter}. Poin {letter} pasal {pasal_index}.")
    text = "\n".join(lines)
    tree = build_tree_from_pages([ParsedPage(number=1, has_text_layer=True, text=text)])

    result = segment(tree)

    assert isinstance(result, SegmentationResult)
    assert result.ok

    # Exactly one segment per Pasal, plus a preamble segment iff there is a title.
    expected_pasal_segments = len(poin_counts)
    expected_total = expected_pasal_segments + (1 if with_title else 0)
    assert len(result.segments) == expected_total

    # order_index is a contiguous 0..N-1 sequence in document order.
    assert [s.order_index for s in result.segments] == list(range(expected_total))

    # Exactly one preamble segment when a title is present, and it comes first.
    preambles = [s for s in result.segments if s.is_preamble]
    assert len(preambles) == (1 if with_title else 0)
    if with_title:
        assert result.segments[0].is_preamble

    # Partition invariant: union of segment texts == full source text, no dupes.
    joined = "\n".join(s.text for s in result.segments)
    assert joined == tree.full_text()
