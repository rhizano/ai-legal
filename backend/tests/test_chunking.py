"""Tests for the hierarchy-aware chunker (Task 6.1).

Covers ``app.services.chunking``: splitting a Regulation_Document's text along
its Pasal/Ayat boundaries into chunks, attaching Pasal/Ayat identifiers, marking
an absent Ayat, and rejecting documents whose legal hierarchy cannot be parsed.

Requirements under test (Task 6.1):
- Kebutuhan 5.1 — one chunk per Ayat; one chunk per Pasal when the Pasal has no
  Ayat.
- Kebutuhan 5.2 — no parseable Pasal/Ayat boundary → no chunks + error signal.
- Kebutuhan 5.3 — every chunk carries its source Pasal and Ayat identifiers.
- Kebutuhan 5.4 — a provision without an Ayat attaches the Pasal id and marks the
  Ayat absent (``ayat=None``).

Environment note
----------------
These are pure-Python unit/property tests; they do not touch the database, the
object store, or any network service.
"""

from __future__ import annotations

from hypothesis import given, settings
from hypothesis import strategies as st

from app.services.chunking import (
    Chunk,
    ChunkingResult,
    HierarchyNotFoundError,
    chunk_regulation_text,
    chunk_regulation_text_or_raise,
)

# ---------------------------------------------------------------------------
# Kebutuhan 5.1 / 5.3 — one chunk per Ayat with Pasal+Ayat identifiers
# ---------------------------------------------------------------------------


def test_single_ayat_produces_one_chunk_with_pasal_and_ayat() -> None:
    text = (
        "Pasal 1\n"
        "(1) Dalam Undang-Undang ini yang dimaksud dengan Informasi adalah data.\n"
    )
    result = chunk_regulation_text(text)

    assert result.ok
    assert len(result.chunks) == 1
    chunk = result.chunks[0]
    assert chunk.pasal == "Pasal 1"
    assert chunk.ayat == "(1)"
    assert not chunk.ayat_absent
    assert "Informasi adalah data" in chunk.text
    assert chunk.order == 0
    assert chunk.source_ref == "Pasal 1 (1)"


def test_multiple_ayat_in_one_pasal_each_become_a_chunk() -> None:
    text = (
        "Pasal 5\n"
        "(1) Ketentuan pertama.\n"
        "(2) Ketentuan kedua.\n"
        "(3) Ketentuan ketiga.\n"
    )
    result = chunk_regulation_text(text)

    assert result.ok
    assert [c.ayat for c in result.chunks] == ["(1)", "(2)", "(3)"]
    assert all(c.pasal == "Pasal 5" for c in result.chunks)
    assert [c.order for c in result.chunks] == [0, 1, 2]
    assert "Ketentuan kedua" in result.chunks[1].text


# ---------------------------------------------------------------------------
# Kebutuhan 5.1 / 5.4 — a Pasal without Ayat → one chunk, Ayat absent
# ---------------------------------------------------------------------------


def test_pasal_without_ayat_produces_single_chunk_with_absent_ayat() -> None:
    text = (
        "Pasal 2\n"
        "Undang-Undang ini berlaku pada tanggal diundangkan.\n"
    )
    result = chunk_regulation_text(text)

    assert result.ok
    assert len(result.chunks) == 1
    chunk = result.chunks[0]
    assert chunk.pasal == "Pasal 2"
    assert chunk.ayat is None
    assert chunk.ayat_absent
    assert chunk.source_ref == "Pasal 2"
    assert "berlaku pada tanggal diundangkan" in chunk.text


# ---------------------------------------------------------------------------
# Kebutuhan 5.1 / 5.3 / 5.4 — many Pasal mixing Ayat and no-Ayat
# ---------------------------------------------------------------------------


def test_many_pasal_mixed_structure_counts_and_identifiers() -> None:
    text = (
        "UNDANG-UNDANG REPUBLIK INDONESIA\n"  # preamble before first Pasal — dropped
        "Pasal 1\n"
        "(1) Ayat satu pasal satu.\n"
        "(2) Ayat dua pasal satu.\n"
        "Pasal 2\n"
        "Pasal tanpa ayat.\n"
        "Pasal 3\n"
        "(1) Ayat satu pasal tiga.\n"
    )
    result = chunk_regulation_text(text)

    assert result.ok
    identifiers = [(c.pasal, c.ayat) for c in result.chunks]
    assert identifiers == [
        ("Pasal 1", "(1)"),
        ("Pasal 1", "(2)"),
        ("Pasal 2", None),
        ("Pasal 3", "(1)"),
    ]
    # order is sequential and contiguous across the whole document
    assert [c.order for c in result.chunks] == [0, 1, 2, 3]


def test_pasal_chapeau_is_merged_into_first_ayat() -> None:
    text = (
        "Pasal 7\n"
        "Setiap orang wajib memenuhi ketentuan sebagai berikut:\n"
        "(1) Ketentuan a.\n"
        "(2) Ketentuan b.\n"
    )
    result = chunk_regulation_text(text)

    assert result.ok
    assert len(result.chunks) == 2
    # chapeau text is preserved by merging it into the first Ayat chunk
    assert "wajib memenuhi ketentuan" in result.chunks[0].text
    assert "Ketentuan a" in result.chunks[0].text
    assert "Ketentuan b" in result.chunks[1].text


def test_ayat_keyword_form_is_recognised() -> None:
    text = (
        "Pasal 9\n"
        "Ayat (1) bentuk kata kunci.\n"
        "ayat 2 bentuk kata kunci tanpa kurung.\n"
    )
    result = chunk_regulation_text(text)

    assert result.ok
    assert [c.ayat for c in result.chunks] == ["(1)", "(2)"]


def test_letter_suffixed_pasal_is_normalised() -> None:
    text = "Pasal 12a\n(1) Ketentuan sisipan.\n"
    result = chunk_regulation_text(text)

    assert result.ok
    assert result.chunks[0].pasal == "Pasal 12A"


def test_inline_pasal_reference_does_not_start_a_new_pasal() -> None:
    text = (
        "Pasal 4\n"
        "(1) Ketentuan ini sebagaimana dimaksud dalam Pasal 5 tetap berlaku.\n"
    )
    result = chunk_regulation_text(text)

    assert result.ok
    # Only the heading "Pasal 4" starts a block; the in-prose "Pasal 5" does not.
    assert len(result.chunks) == 1
    assert result.chunks[0].pasal == "Pasal 4"


# ---------------------------------------------------------------------------
# Kebutuhan 5.2 — no parseable hierarchy → no chunks + error
# ---------------------------------------------------------------------------


def test_document_without_pasal_structure_is_rejected_without_chunks() -> None:
    text = (
        "Ini adalah sebuah dokumen biasa tanpa struktur hukum.\n"
        "Tidak ada penanda Pasal maupun Ayat di sini.\n"
    )
    result = chunk_regulation_text(text)

    assert not result.ok
    assert result.error is not None
    assert result.chunks == []


def test_empty_text_is_rejected_without_chunks() -> None:
    result = chunk_regulation_text("")

    assert not result.ok
    assert result.chunks == []


def test_or_raise_raises_on_indeterminate_hierarchy() -> None:
    try:
        chunk_regulation_text_or_raise("teks tanpa pasal")
    except HierarchyNotFoundError as exc:
        assert "Hierarki hukum tidak dapat ditentukan" in str(exc)
    else:  # pragma: no cover - the call must raise
        raise AssertionError("expected HierarchyNotFoundError")


def test_or_raise_returns_chunks_on_success() -> None:
    chunks = chunk_regulation_text_or_raise("Pasal 1\n(1) Ketentuan.\n")
    assert len(chunks) == 1
    assert isinstance(chunks[0], Chunk)


# ---------------------------------------------------------------------------
# Light property-based coverage (functional; formal Property 9 is Task 6.4)
# ---------------------------------------------------------------------------
#
# For any well-formed document built from a known number of Pasal, each carrying
# a known number of Ayat, the chunker produces exactly one chunk per Ayat (or one
# per Pasal when a Pasal has zero Ayat), every chunk carries the correct Pasal
# identifier, and the Ayat identifier is present exactly when the source Pasal
# had Ayat (Kebutuhan 5.1, 5.3, 5.4).


@settings(max_examples=100)
@given(ayat_counts=st.lists(st.integers(min_value=0, max_value=6), min_size=1, max_size=8))
def test_chunk_count_and_identifiers_match_structure(ayat_counts: list[int]) -> None:
    lines: list[str] = []
    for pasal_index, n_ayat in enumerate(ayat_counts, start=1):
        lines.append(f"Pasal {pasal_index}")
        if n_ayat == 0:
            lines.append(f"Isi pasal {pasal_index} tanpa ayat.")
        else:
            for ayat_index in range(1, n_ayat + 1):
                lines.append(f"({ayat_index}) Isi pasal {pasal_index} ayat {ayat_index}.")
    text = "\n".join(lines)

    result = chunk_regulation_text(text)

    assert isinstance(result, ChunkingResult)
    assert result.ok

    expected_total = sum(n if n > 0 else 1 for n in ayat_counts)
    assert len(result.chunks) == expected_total

    # Every chunk always carries a Pasal identifier (Kebutuhan 5.3).
    assert all(c.pasal.startswith("Pasal ") for c in result.chunks)

    # order is a contiguous 0..N-1 sequence in document order.
    assert [c.order for c in result.chunks] == list(range(expected_total))

    # Rebuild the expected (pasal, ayat) sequence and compare.
    expected: list[tuple[str, str | None]] = []
    for pasal_index, n_ayat in enumerate(ayat_counts, start=1):
        if n_ayat == 0:
            expected.append((f"Pasal {pasal_index}", None))
        else:
            for ayat_index in range(1, n_ayat + 1):
                expected.append((f"Pasal {pasal_index}", f"({ayat_index})"))
    assert [(c.pasal, c.ayat) for c in result.chunks] == expected
