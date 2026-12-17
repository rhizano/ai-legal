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


def test_trailing_top_level_node_is_kept_but_split_off_from_last_pasal() -> None:
    # A Judul node at the top level *after* a Pasal. Its text must land in exactly
    # one segment, but a bare "LAMPIRAN" heading is not part of Pasal 1.
    tree = DocumentTree()
    tree.root.add(DocumentNode(kind=NodeKind.PASAL, text="Pasal 1", identifier="Pasal 1"))
    tree.root.add(DocumentNode(kind=NodeKind.JUDUL, text="LAMPIRAN"))

    result = segment(tree)

    assert result.ok
    assert [s.text for s in result.segments] == ["Pasal 1", "LAMPIRAN"]
    assert [s.analyzable for s in result.segments] == [True, False]
    assert result.segments[1].skip_reason == "lampiran"
    # Partition still holds against the tree's full text.
    assert "\n".join(s.text for s in result.segments) == tree.full_text()
    assert [s.text for s in result.analyzable_segments] == ["Pasal 1"]


# ===========================================================================
# Text that does not belong to a Pasal is split off and not analyzed
# ===========================================================================


def _segments_of(text: str):  # noqa: ANN202
    tree = build_tree_from_pages([ParsedPage(number=1, has_text_layer=True, text=text)])
    result = segment(tree)
    assert result.ok
    # The partition invariant holds whatever is split off.
    assert "\n".join(s.text for s in result.segments) == tree.full_text()
    return result


def test_signature_block_and_attachment_are_not_part_of_last_pasal() -> None:
    result = _segments_of(
        "PERJANJIAN KERJA\n"
        "Pasal 1\n"
        "Pekerja wajib menjaga kerahasiaan.\n"
        "Pasal 2\n"
        "Perselisihan diselesaikan melalui musyawarah.\n"
        "Demikian perjanjian ini dibuat dan ditandatangani oleh Para Pihak.\n"
        "Jakarta, 12 Januari 2026\n"
        "PIHAK PERTAMA\n"
        "PIHAK KEDUA\n"
        "Materai\n"
        "(__________)\n"
        "LAMPIRAN 1\n"
        "Daftar Harga Barang dan Jasa yang dibeli dari Pihak Kedua berikut ini.\n"
    )

    clauses = result.analyzable_segments
    assert [c.text for c in clauses] == [
        "PERJANJIAN KERJA",
        "Pasal 1\nPekerja wajib menjaga kerahasiaan.",
        "Pasal 2\nPerselisihan diselesaikan melalui musyawarah.",
    ]
    assert [c.order_index for c in clauses] == [0, 1, 2]
    skipped = {s.skip_reason for s in result.skipped_segments}
    assert skipped == {"penutup"}
    closing = next(s for s in result.skipped_segments if s.skip_reason == "penutup")
    assert closing.text.startswith("Demikian perjanjian")
    assert "Daftar Harga" in closing.text  # the attachment text stays in the partition


def test_attachment_heading_alone_cuts_the_tail() -> None:
    result = _segments_of(
        "Pasal 1\nIsi pasal satu.\nLampiran A\n"
        "Tabel tarif layanan yang berlaku bagi kedua belah pihak.\n"
    )
    assert [c.text for c in result.analyzable_segments] == ["Pasal 1\nIsi pasal satu."]
    assert result.skipped_segments[0].skip_reason == "lampiran"


def test_signature_table_is_split_off() -> None:
    result = _segments_of(
        "Pasal 1\nIsi pasal satu.\n"
        "| PIHAK PERTAMA | PIHAK KEDUA |\n| (________) | (________) |\n"
    )
    assert [c.text for c in result.analyzable_segments] == ["Pasal 1\nIsi pasal satu."]
    assert result.skipped_segments[0].skip_reason == "penutup"


def test_chapter_heading_between_pasal_is_not_part_of_previous_pasal() -> None:
    result = _segments_of(
        "Pasal 1\nIsi pasal satu.\nBAB II\nKETENTUAN KHUSUS\nPasal 2\nIsi pasal dua.\n"
    )
    assert [c.text for c in result.analyzable_segments] == [
        "Pasal 1\nIsi pasal satu.",
        "Pasal 2\nIsi pasal dua.",
    ]
    heading = result.skipped_segments[0]
    assert heading.skip_reason == "heading"
    assert heading.text == "BAB II\nKETENTUAN KHUSUS"


def test_page_marker_at_end_of_pasal_is_split_off() -> None:
    result = _segments_of(
        "Pasal 1\nIsi pasal satu.\nHalaman 3 dari 10\nPasal 2\nIsi pasal dua.\n"
    )
    assert result.analyzable_segments[0].text == "Pasal 1\nIsi pasal satu."


def test_pasal_own_title_line_is_kept() -> None:
    result = _segments_of("Pasal 3\nJANGKA WAKTU\nPerjanjian berlaku satu tahun.\n")
    assert result.analyzable_segments[0].text == (
        "Pasal 3\nJANGKA WAKTU\nPerjanjian berlaku satu tahun."
    )
    assert result.skipped_segments == []


def test_pasal_mentioning_lampiran_or_signature_in_a_sentence_is_untouched() -> None:
    text = (
        "Pasal 9\n"
        "Lampiran ini merupakan bagian yang tidak terpisahkan dari perjanjian.\n"
        "Addendum harus dibuat tertulis dan ditandatangani oleh Para Pihak.\n"
        "Untuk PIHAK PERTAMA:\n"
        "Alamat: Jalan Merdeka 1\n"
    )
    result = _segments_of(text)
    assert result.skipped_segments == []
    assert result.analyzable_segments[0].text == text.rstrip("\n")


def test_lone_signature_label_without_a_block_is_not_a_boundary() -> None:
    text = (
        "Pasal 5\nPIHAK PERTAMA\n"
        "menyerahkan barang kepada Pihak Kedua pada tanggal yang disepakati bersama.\n"
    )
    result = _segments_of(text)
    assert result.skipped_segments == []


def test_signature_text_only_trimmed_in_last_pasal() -> None:
    result = _segments_of("Pasal 1\nIsi.\nPIHAK PERTAMA\nPIHAK KEDUA\nPasal 2\nIsi dua.\n")
    # Pasal 1 is not the last Pasal, so nothing is cut at a signature-like line.
    assert result.skipped_segments == []


def test_preamble_stays_analyzable_because_domicile_is_read_from_it() -> None:
    result = _segments_of(
        "PERJANJIAN SEWA\nPT Maju, berkedudukan di Bandung\nPasal 1\nIsi.\n"
    )
    assert result.segments[0].is_preamble
    assert result.segments[0].analyzable
    assert [c.text for c in result.analyzable_segments][0].endswith("berkedudukan di Bandung")


def test_closing_sentence_variants_start_the_tail() -> None:
    closings = [
        "Demikianlah Perjanjian ini ditandatangani oleh pejabat yang berwenang",
        "Demikian Perjanjian ini dibuat dan ditandatangani",
        "Sebagai bukti, Para Pihak menandatangani Perjanjian ini",
        "Perjanjian ini dibuat dalam rangkap 2 (dua) bermeterai cukup",
        "IN WITNESS WHEREOF, the parties have signed",
    ]
    for closing in closings:
        result = _segments_of(
            f"Pasal 17\nIsi tujuh belas.\nPasal 18\nPerselisihan diselesaikan musyawarah.\n"
            f"{closing}\nDirektur Utama\nNama Pejabat\n"
        )
        last = result.analyzable_segments[-1]
        assert last.text == "Pasal 18\nPerselisihan diselesaikan musyawarah.", closing
        assert result.skipped_segments[0].text.startswith(closing), closing


def test_perjanjian_ini_dibuat_dalam_bahasa_is_a_provision_not_a_closing() -> None:
    text = "Pasal 18\nPerjanjian ini dibuat dalam bahasa Indonesia dan Inggris.\n"
    assert _segments_of(text).skipped_segments == []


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


def test_trim_stored_pasal_text_drops_closing_and_attachments_of_last_pasal() -> None:
    from app.services.clause_segmentation import trim_stored_pasal_text

    stored = (
        "PASAL 18\nLAIN-LAIN\nPihak Kedua wajib memenuhi segala kewajiban.\n"
        "Demikianlah Perjanjian ini ditandatangani oleh pejabat yang berwenang.\n"
        "| Nama | Andre | Evelyn |\n"
        "LAMPIRAN  1\nBARANG\n| No | Kategori |\n"
    )
    assert trim_stored_pasal_text(stored, is_last=True) == (
        "PASAL 18\nLAIN-LAIN\nPihak Kedua wajib memenuhi segala kewajiban."
    )


def test_trim_stored_pasal_text_keeps_closing_text_when_not_last() -> None:
    from app.services.clause_segmentation import trim_stored_pasal_text

    stored = "Pasal 3\nIsi.\nDemikianlah Perjanjian ini dibuat dan ditandatangani.\n"
    assert trim_stored_pasal_text(stored, is_last=False) == stored.rstrip()