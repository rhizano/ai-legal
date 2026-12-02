"""Tests for clause-type classification (Task 12.2).

Covers ``app.services.clause_classification``: assigning **exactly one**
``clause_type`` to each segmented clause, recognising the five standard
categories from representative Indonesian and English text, falling back to
``Unclassified`` for unrecognised text, and retaining **every** segment
(including ``Unclassified`` and the preamble carrier) when classifying a list of
Task 12.1 segments.

Requirements under test (Task 12.2 → Kebutuhan 9.3, 9.4, 9.5)
-------------------------------------------------------------
- **9.3** — every Clause gets exactly one clause-type.
- **9.4** — a recognised clause is exactly one of {Confidentiality, Limitation
  of Liability, Rights and Obligations, Termination, Dispute Resolution}.
- **9.5** — an unrecognised clause is ``Unclassified`` and is retained in the
  segmentation output.

Environment note
----------------
These are pure-Python unit/property tests. They use the default deterministic
:class:`HeuristicClauseClassifier` (no DB, no network): the bilingual keyword
heuristic is exercised exactly as it will run against parser/segmenter output,
so the LLM provider placeholders are never invoked here.
"""

from __future__ import annotations

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from app.models.enums import ClauseType
from app.services.clause_classification import (
    ClassificationError,
    ClassifiedClause,
    HeuristicClauseClassifier,
    VertexAIClauseClassifier,
    classify_clause,
    classify_segments,
    get_clause_classifier,
)
from app.services.clause_segmentation import ClauseSegment

# The five recognised categories (Kebutuhan 9.4) — i.e. every type except the
# Unclassified fallback.
_RECOGNISED = tuple(ct for ct in ClauseType if ct is not ClauseType.UNCLASSIFIED)


# ===========================================================================
# Kebutuhan 9.4 — each recognised category is detected (ID & EN)
# ===========================================================================


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # Confidentiality
        (
            "Para pihak wajib menjaga kerahasiaan atas seluruh informasi rahasia.",
            ClauseType.CONFIDENTIALITY,
        ),
        (
            "Each party shall keep all confidential information under strict "
            "confidentiality.",
            ClauseType.CONFIDENTIALITY,
        ),
        # Limitation of Liability
        (
            "Ketentuan pembatasan tanggung jawab: tanggung jawab para pihak "
            "dibatasi sesuai perjanjian.",
            ClauseType.LIMITATION_OF_LIABILITY,
        ),
        (
            "This clause sets out the limitation of liability and the liability "
            "cap for each party.",
            ClauseType.LIMITATION_OF_LIABILITY,
        ),
        # Rights and Obligations
        (
            "Pasal ini mengatur hak dan kewajiban para pihak dalam perjanjian.",
            ClauseType.RIGHTS_AND_OBLIGATIONS,
        ),
        (
            "This article describes the rights and obligations of the parties.",
            ClauseType.RIGHTS_AND_OBLIGATIONS,
        ),
        # Termination
        (
            "Pengakhiran perjanjian dapat dilakukan dengan pemberitahuan tertulis.",
            ClauseType.TERMINATION,
        ),
        (
            "Either party may terminate this agreement; termination takes effect "
            "immediately.",
            ClauseType.TERMINATION,
        ),
        # Dispute Resolution
        (
            "Penyelesaian sengketa dilakukan melalui arbitrase di Jakarta.",
            ClauseType.DISPUTE_RESOLUTION,
        ),
        (
            "Any dispute shall be settled by arbitration under the chosen "
            "governing law.",
            ClauseType.DISPUTE_RESOLUTION,
        ),
    ],
)
def test_recognised_categories_from_representative_text(
    text: str, expected: ClauseType
) -> None:
    assert classify_clause(text) is expected


# ===========================================================================
# Kebutuhan 9.5 — unrecognised text → Unclassified
# ===========================================================================


@pytest.mark.parametrize(
    "text",
    [
        "Perjanjian ini dibuat pada hari Senin tanggal satu Januari.",
        "The parties hereby agree to the following commercial schedule.",
        "Lampiran A memuat daftar harga dan jumlah barang.",
        "",
        "   ",
    ],
)
def test_unrecognised_text_is_unclassified(text: str) -> None:
    assert classify_clause(text) is ClauseType.UNCLASSIFIED


# ===========================================================================
# Kebutuhan 9.3 — exactly one clause-type per clause (always a valid member)
# ===========================================================================


def test_classify_clause_always_returns_a_single_clause_type() -> None:
    samples = [
        "menjaga kerahasiaan informasi",
        "pembatasan tanggung jawab",
        "hak dan kewajiban para pihak",
        "pengakhiran perjanjian",
        "penyelesaian sengketa melalui arbitrase",
        "teks tanpa kategori yang dikenali",
    ]
    for text in samples:
        result = classify_clause(text)
        assert isinstance(result, ClauseType)
        assert result in set(ClauseType)


def test_classification_is_deterministic() -> None:
    # Same input yields the same type on repeated calls (pure heuristic).
    text = "Pengakhiran perjanjian dan penyelesaian sengketa melalui arbitrase."
    first = classify_clause(text)
    assert all(classify_clause(text) is first for _ in range(5))


# ===========================================================================
# Deterministic tie-break when multiple categories' keywords co-occur
# (documented precedence: Confidentiality > Limitation of Liability >
#  Dispute Resolution > Termination > Rights and Obligations)
# ===========================================================================


def test_tie_break_prefers_confidentiality_over_termination() -> None:
    # One keyword each from two categories → tie on score, precedence decides.
    text = "Klausul kerahasiaan dan pengakhiran perjanjian."
    assert classify_clause(text) is ClauseType.CONFIDENTIALITY


def test_tie_break_prefers_dispute_resolution_over_termination() -> None:
    text = "Ketentuan pengakhiran dan penyelesaian sengketa."
    assert classify_clause(text) is ClauseType.DISPUTE_RESOLUTION


def test_higher_keyword_count_wins_over_precedence() -> None:
    # Termination has two distinct keyword hits ("pemutusan", "pengakhiran")
    # while confidentiality has one ("kerahasiaan"); the higher count wins even
    # though confidentiality outranks termination in the tie-break order.
    text = "Pemutusan dan pengakhiran kontrak; menyinggung kerahasiaan sekilas."
    assert classify_clause(text) is ClauseType.TERMINATION


# ===========================================================================
# Kebutuhan 9.3/9.5 — classify_segments retains every segment, one type each
# ===========================================================================


def _segment(order: int, text: str, *, preamble: bool = False) -> ClauseSegment:
    return ClauseSegment(
        order_index=order,
        text=text,
        node_path=f"Pasal {order}" if not preamble else "judul",
        is_preamble=preamble,
    )


def test_classify_segments_retains_all_segments_in_order() -> None:
    segments = [
        _segment(0, "PERJANJIAN KERJA SAMA", preamble=True),
        _segment(1, "Para pihak wajib menjaga kerahasiaan informasi rahasia."),
        _segment(2, "Jadwal pembayaran dan jumlah tagihan."),  # Unclassified
        _segment(3, "Penyelesaian sengketa melalui arbitrase."),
    ]
    result = classify_segments(segments)

    # Every input segment appears in the output, same order and order_index.
    assert len(result) == len(segments)
    assert [c.order_index for c in result] == [0, 1, 2, 3]
    assert all(isinstance(c, ClassifiedClause) for c in result)

    # Preamble is always Unclassified (structural carrier, Kebutuhan 9.5).
    assert result[0].is_preamble
    assert result[0].clause_type is ClauseType.UNCLASSIFIED

    assert result[1].clause_type is ClauseType.CONFIDENTIALITY
    # The unrecognised clause is retained with Unclassified (Kebutuhan 9.5).
    assert result[2].clause_type is ClauseType.UNCLASSIFIED
    assert result[3].clause_type is ClauseType.DISPUTE_RESOLUTION

    # Text and node_path are carried through unchanged.
    for original, classified in zip(segments, result, strict=True):
        assert classified.text == original.text
        assert classified.node_path == original.node_path


def test_preamble_with_keyword_still_unclassified() -> None:
    # Even if preamble text contains a recognised keyword, it stays Unclassified.
    segments = [_segment(0, "PERJANJIAN KERAHASIAAN", preamble=True)]
    result = classify_segments(segments)
    assert result[0].clause_type is ClauseType.UNCLASSIFIED


def test_classify_segments_does_not_mutate_input() -> None:
    segments = [_segment(1, "pengakhiran perjanjian")]
    classify_segments(segments)
    # ClauseSegment is frozen; the list itself is unchanged in length/content.
    assert len(segments) == 1
    assert segments[0].text == "pengakhiran perjanjian"


# ===========================================================================
# Seam: default classifier is the offline heuristic; LLM placeholders raise
# ===========================================================================


def test_default_classifier_is_heuristic() -> None:
    assert isinstance(get_clause_classifier(), HeuristicClauseClassifier)


def test_llm_placeholder_classifiers_raise() -> None:
    with pytest.raises(ClassificationError):
        VertexAIClauseClassifier().classify("menjaga kerahasiaan")


def test_explicit_classifier_override_is_used() -> None:
    class AlwaysTermination:
        def classify(self, text: str) -> ClauseType:
            return ClauseType.TERMINATION

    # An explicit classifier overrides the default for both entry points.
    assert (
        classify_clause("teks apa pun", classifier=AlwaysTermination())
        is ClauseType.TERMINATION
    )
    result = classify_segments(
        [_segment(0, "teks apa pun")], classifier=AlwaysTermination()
    )
    assert result[0].clause_type is ClauseType.TERMINATION


# ===========================================================================
# Light property-based coverage (functional; formal Property 12 is Task 12.3)
# ===========================================================================
#
# For an arbitrary list of segments (recognised, unrecognised, and preamble
# mixed), classify_segments returns exactly one ClauseType per segment, retains
# every segment in order, and only ever emits a recognised type for a
# non-preamble segment.


@settings(max_examples=100)
@given(
    specs=st.lists(
        st.sampled_from(
            [
                ("menjaga kerahasiaan informasi rahasia", ClauseType.CONFIDENTIALITY),
                ("pembatasan tanggung jawab", ClauseType.LIMITATION_OF_LIABILITY),
                ("hak dan kewajiban para pihak", ClauseType.RIGHTS_AND_OBLIGATIONS),
                ("pengakhiran perjanjian", ClauseType.TERMINATION),
                ("penyelesaian sengketa", ClauseType.DISPUTE_RESOLUTION),
                ("jadwal dan lampiran biasa", ClauseType.UNCLASSIFIED),
            ]
        ),
        min_size=1,
        max_size=10,
    ),
    with_preamble=st.booleans(),
)
def test_classify_segments_is_total_and_order_preserving(
    specs: list[tuple[str, ClauseType]], with_preamble: bool
) -> None:
    segments: list[ClauseSegment] = []
    order = 0
    if with_preamble:
        segments.append(_segment(order, "PERJANJIAN CONTOH", preamble=True))
        order += 1
    for text, _expected in specs:
        segments.append(_segment(order, text))
        order += 1

    result = classify_segments(segments)

    # Totality + order preservation: one output per input, order_index intact.
    assert len(result) == len(segments)
    assert [c.order_index for c in result] == [s.order_index for s in segments]

    # Exactly one valid ClauseType per clause (Kebutuhan 9.3).
    assert all(c.clause_type in set(ClauseType) for c in result)

    # Preamble (when present) is Unclassified; it comes first.
    if with_preamble:
        assert result[0].is_preamble
        assert result[0].clause_type is ClauseType.UNCLASSIFIED

    # Each non-preamble segment matches the expected type for its seeded text.
    body = [c for c in result if not c.is_preamble]
    for (text, expected), classified in zip(specs, body, strict=True):
        assert classified.text == text
        assert classified.clause_type is expected
        if expected is not ClauseType.UNCLASSIFIED:
            assert classified.clause_type in _RECOGNISED
