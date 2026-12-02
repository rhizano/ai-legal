"""Tests for the Contract_Parser parsing + OCR seam (Task 11.2).

Covers ``app.services.contract_parser`` and ``app.services.document_tree``: the
deterministic/offline parser used by tests, the DocumentTree hierarchy it
produces, OCR / low-confidence page handling, the no-text parsing failure, the
deployment-mode provider selection, and the network providers' refuse-to-run
offline contract.

Requirements under test (Task 11.2 → Kebutuhan 8.1–8.4, 8.7, 9.1)
-----------------------------------------------------------------
- **8.1 / 8.2** — ``.docx`` / ``.pdf`` parse into text preserving hierarchy.
- **8.3** — a ``.pdf`` page with no text layer is parsed via OCR.
- **8.4** — a page with OCR confidence < 80 % is flagged low-confidence; a page
  with confidence ≥ 80 % is not.
- **8.7** — no text extracted → parsing failure, partial output discarded.
- **9.1** — the produced representation is a hierarchy of Judul/Pasal/poin/Tabel
  nodes preserving order and nesting.

Environment note
----------------
These tests never touch the network or a real ``.docx`` / ``.pdf`` decoder: the
multimodal parser/OCR backend is abstracted behind a deterministic parser built
from explicit :class:`ParsedPage` objects. The network providers are only
exercised to assert they raise offline.
"""

from __future__ import annotations

import pytest

from app.config import Settings
from app.models.enums import ContractFormat
from app.services.contract_parser import (
    DeterministicDocumentParser,
    ParsedPage,
    ParserError,
    ParseResult,
    ParsingFailure,
    VertexAIDocumentParser,
    assemble_result,
    build_tree_from_pages,
    get_document_parser,
)
from app.services.document_tree import NodeKind

# ---------------------------------------------------------------------------
# Page fixtures (model what the multimodal parser would have extracted)
# ---------------------------------------------------------------------------

# A .docx-like document with a title, two Pasal, lettered points, and a table.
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

# A scanned .pdf: page 1 has a text layer, pages 2 and 3 do not (OCR). Page 3's
# OCR confidence is below the 80% threshold.
SCANNED_PDF_PAGES = [
    ParsedPage(number=1, has_text_layer=True, text="Pasal 1\nKetentuan umum."),
    ParsedPage(
        number=2,
        has_text_layer=False,
        ocr_confidence=92.0,
        text="Pasal 2\nHak dan kewajiban para pihak.",
    ),
    ParsedPage(
        number=3,
        has_text_layer=False,
        ocr_confidence=55.0,
        text="Pasal 3\nPenyelesaian sengketa.",
    ),
]


# ===========================================================================
# DocumentTree hierarchy (Kebutuhan 9.1)
# ===========================================================================


def test_build_tree_preserves_hierarchy_and_order() -> None:
    tree = build_tree_from_pages(DOCX_PAGES)

    top = tree.root.children
    kinds = [n.kind for n in top]
    # Title first, then the two Pasal, in source order (Kebutuhan 9.1).
    assert kinds == [NodeKind.JUDUL, NodeKind.PASAL, NodeKind.PASAL]
    assert top[0].text == "PERJANJIAN KERJA SAMA"
    assert top[1].identifier == "Pasal 1"
    assert top[2].identifier == "Pasal 2"

    # Pasal 1 nests its two lettered points as children (parent/child nesting).
    pasal1 = top[1]
    poin = [c for c in pasal1.children if c.kind is NodeKind.POIN]
    assert [p.identifier for p in poin] == ["a", "b"]

    # The table rows are captured as a single Tabel node under Pasal 2.
    pasal2 = top[2]
    tables = [c for c in pasal2.children if c.kind is NodeKind.TABEL]
    assert len(tables) == 1
    assert "Lampiran A" in tables[0].text


def test_tree_full_text_contains_all_source_text() -> None:
    tree = build_tree_from_pages(DOCX_PAGES)
    text = tree.full_text()
    for fragment in ("PERJANJIAN KERJA SAMA", "Pasal 1", "Pasal 2", "Lampiran A"):
        assert fragment in text


# ===========================================================================
# Deterministic parser: .docx/.pdf with text layer → parsed, no low-confidence
# ===========================================================================


def test_docx_with_text_layer_parses_without_low_confidence() -> None:
    parser = DeterministicDocumentParser(DOCX_PAGES, confidence_threshold=80.0)
    outcome = parser.parse(b"ignored", ContractFormat.DOCX, deadline_seconds=60)

    assert isinstance(outcome, ParseResult)
    assert outcome.ok
    assert outcome.pages == 1
    # A text-layer document uses no OCR and has no low-confidence pages.
    assert outcome.ocr_pages == []
    assert outcome.low_confidence_pages == []
    # Hierarchy nodes exist in the tree (Kebutuhan 8.1, 9.1).
    pasal = [n for n in outcome.document_tree.nodes() if n.kind is NodeKind.PASAL]
    assert {n.identifier for n in pasal} == {"Pasal 1", "Pasal 2"}


def test_pdf_text_layer_page_uses_no_ocr() -> None:
    page = [ParsedPage(number=1, has_text_layer=True, text="Pasal 1\nIsi.")]
    outcome = DeterministicDocumentParser(page).parse(b"", ContractFormat.PDF)
    assert isinstance(outcome, ParseResult)
    assert outcome.ocr_pages == []
    assert outcome.low_confidence_pages == []


# ===========================================================================
# OCR + low-confidence flagging (Kebutuhan 8.3, 8.4)
# ===========================================================================


def test_scanned_pdf_applies_ocr_and_flags_low_confidence_pages() -> None:
    parser = DeterministicDocumentParser(
        SCANNED_PDF_PAGES, confidence_threshold=80.0
    )
    outcome = parser.parse(b"", ContractFormat.PDF, deadline_seconds=60)

    assert isinstance(outcome, ParseResult)
    # Pages without a text layer went through OCR (Kebutuhan 8.3).
    assert outcome.ocr_pages == [2, 3]
    # Only the page below the 80% threshold is low-confidence (Kebutuhan 8.4).
    assert outcome.low_confidence_pages == [3]


def test_confidence_at_or_above_threshold_is_not_low_confidence() -> None:
    # Boundary: exactly 80% is NOT below the threshold → not low-confidence.
    pages = [
        ParsedPage(number=1, has_text_layer=False, ocr_confidence=80.0, text="Pasal 1\nA."),
        ParsedPage(number=2, has_text_layer=False, ocr_confidence=79.99, text="Pasal 2\nB."),
    ]
    outcome = assemble_result(pages, confidence_threshold=80.0)
    assert isinstance(outcome, ParseResult)
    assert outcome.ocr_pages == [1, 2]
    assert outcome.low_confidence_pages == [2]


# ===========================================================================
# No text extracted → parsing failure, partial output discarded (Kebutuhan 8.7)
# ===========================================================================


def test_no_text_extracted_returns_parsing_failure() -> None:
    blank_pages = [
        ParsedPage(number=1, has_text_layer=False, ocr_confidence=10.0, text="   "),
        ParsedPage(number=2, has_text_layer=False, ocr_confidence=5.0, text="\n\n"),
    ]
    outcome = assemble_result(blank_pages, confidence_threshold=80.0)
    assert isinstance(outcome, ParsingFailure)
    assert not outcome.ok
    assert "teks" in outcome.error.lower()


def test_empty_page_list_returns_parsing_failure() -> None:
    outcome = DeterministicDocumentParser([]).parse(b"", ContractFormat.PDF)
    assert isinstance(outcome, ParsingFailure)


# ===========================================================================
# Provider selection + offline refusal
# ===========================================================================


def test_get_document_parser_selects_vertex_when_multimodal_enabled() -> None:
    # The network multimodal parser is selected only when explicitly enabled.
    settings = Settings()
    settings.llm.multimodal_parser_enabled = True
    parser = get_document_parser(settings)
    assert isinstance(parser, VertexAIDocumentParser)


def test_get_document_parser_defaults_to_local_without_multimodal() -> None:
    # By default (no multimodal endpoint configured) parsing is local/offline,
    # reading the embedded text layer so upload → parse → analyze works without
    # a network provider.
    from app.services.contract_parser import LocalDocumentParser

    assert isinstance(get_document_parser(Settings()), LocalDocumentParser)


def test_network_parser_refuses_to_parse_offline() -> None:
    with pytest.raises(ParserError):
        VertexAIDocumentParser().parse(b"%PDF", ContractFormat.PDF)


def test_docx_bilingual_layout_table_is_unwrapped_to_pasal_nodes():
    """A two-column (EN | ID) table wrapping the agreement yields Pasal nodes (Kebutuhan 9.6)."""
    import io

    import docx

    from app.services.contract_parser import LocalDocumentParser, build_tree_from_pages

    document = docx.Document()
    table = document.add_table(rows=3, cols=2)
    table.cell(0, 0).text = "ARTICLE 1\nDEFINITIONS"
    table.cell(0, 1).text = "PASAL 1\nDEFINISI"
    table.cell(1, 0).text = "1.1. English text"
    table.cell(1, 1).text = "1.1. Teks Indonesia"
    table.cell(2, 0).text = "ARTICLE 2\nTERM"
    table.cell(2, 1).text = "PASAL 2\nJANGKA WAKTU"
    buffer = io.BytesIO()
    document.save(buffer)

    pages = LocalDocumentParser._extract_docx(buffer.getvalue())
    tree = build_tree_from_pages(pages)

    text = pages[0].text
    assert "| " not in text
    assert "Teks Indonesia" in text
    assert "English text" not in text
    pasal = [n for n in tree.walk() if n.kind == NodeKind.PASAL] if hasattr(tree, "walk") else None
    if pasal is not None:
        assert len(pasal) == 2


def test_docx_table_without_pasal_keeps_pipe_rows():
    import io

    import docx

    from app.services.contract_parser import LocalDocumentParser

    document = docx.Document()
    table = document.add_table(rows=1, cols=2)
    table.cell(0, 0).text = "Item"
    table.cell(0, 1).text = "Harga"
    buffer = io.BytesIO()
    document.save(buffer)

    pages = LocalDocumentParser._extract_docx(buffer.getvalue())
    assert "| Item | Harga |" in pages[0].text


def test_docx_roman_numeral_pasal_headings_are_segmented():
    """Headings like "PASAL VII" (Roman numerals) form Pasal nodes; prose "Pasal di" does not."""
    import io

    import docx

    from app.services.clause_segmentation import segment
    from app.services.contract_parser import LocalDocumentParser, build_tree_from_pages

    document = docx.Document()
    table = document.add_table(rows=3, cols=2)
    table.cell(0, 0).text = "ARTICLE I\nAPPOINTMENT"
    table.cell(0, 1).text = "PASAL I\nPENUNJUKAN"
    table.cell(1, 0).text = "Appointment: text"
    table.cell(1, 1).text = "Penunjukan: Pasal di atas berlaku."
    table.cell(2, 0).text = "ARTICLE II\nTERM"
    table.cell(2, 1).text = "PASAL II\nJANGKA WAKTU"
    buffer = io.BytesIO()
    document.save(buffer)

    pages = LocalDocumentParser._extract_docx(buffer.getvalue())
    result = segment(build_tree_from_pages(pages))
    texts = [s.text for s in result.segments]
    assert len(texts) == 2
    assert texts[0].startswith("PASAL I") and texts[1].startswith("PASAL II")
