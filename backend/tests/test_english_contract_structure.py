"""English contracts (no "Pasal N" headings) are segmented into clauses.

Covers the three heading forms an English contract uses: Word list-numbered
upper-case headings (the number is not in the paragraph text), "Article N" /
"Section N" / "Clause N" keyword headings, and "3. PAYMENT TERMS" lines. An
Indonesian contract with Pasal headings must keep its old segmentation.
"""

from __future__ import annotations

import io

import docx
from docx.oxml import OxmlElement
from docx.oxml.ns import qn

from app.services.clause_segmentation import segment
from app.services.contract_parser import (
    LocalDocumentParser,
    ParsedPage,
    build_tree_from_pages,
)


def _numbered(paragraph, num_id: int = 1) -> None:  # noqa: ANN001 - docx type
    """Attach Word list numbering (numId) to a paragraph, as Word does."""
    ppr = paragraph._p.get_or_add_pPr()  # noqa: SLF001
    num_pr = OxmlElement("w:numPr")
    ilvl = OxmlElement("w:ilvl")
    ilvl.set(qn("w:val"), "0")
    num = OxmlElement("w:numId")
    num.set(qn("w:val"), str(num_id))
    num_pr.append(ilvl)
    num_pr.append(num)
    ppr.append(num_pr)


def _segments_from_text(text: str):  # noqa: ANN202
    tree = build_tree_from_pages([ParsedPage(number=1, text=text)])
    result = segment(tree)
    assert result.ok, result.error
    assert "\n".join(s.text for s in result.segments) == tree.full_text()
    return result


def test_docx_list_numbered_caps_headings_become_clauses() -> None:
    document = docx.Document()
    document.add_paragraph("SALES AND PURCHASE AGREEMENT")
    document.add_paragraph("This Agreement is made between the Buyer and the Seller.")
    _numbered(document.add_paragraph("APPOINTMENT OF THE SELLER"))
    document.add_paragraph("The Buyer hereby appoints the Seller.")
    _numbered(document.add_paragraph("PRICE AND PAYMENT TERMS"))
    document.add_paragraph("The Buyer shall pay within 14 days.")
    # A numbered sub-item in sentence case is not a heading.
    _numbered(document.add_paragraph("Payment for 1st shipment:"), num_id=2)
    document.add_paragraph("IN WITNESS WHEREOF the Parties have signed this Agreement.")
    document.add_paragraph("SCHEDULE A")
    buffer = io.BytesIO()
    document.save(buffer)

    pages = LocalDocumentParser._extract_docx(buffer.getvalue())
    result = segment(build_tree_from_pages(pages))

    assert result.ok, result.error
    clauses = result.analyzable_segments
    assert [c.node_path for c in clauses] == ["judul", "Pasal 1", "Pasal 2"]
    assert clauses[1].text == "APPOINTMENT OF THE SELLER\nThe Buyer hereby appoints the Seller."
    assert clauses[2].text.startswith("PRICE AND PAYMENT TERMS\nThe Buyer shall pay")
    assert "Payment for 1st shipment:" in clauses[2].text
    assert "IN WITNESS WHEREOF" not in clauses[2].text
    assert result.skipped_segments[0].skip_reason == "penutup"


def test_article_and_section_keyword_headings() -> None:
    result = _segments_from_text(
        "MASTER SERVICES AGREEMENT\n"
        "Article 1 Definitions\n"
        "Terms used herein have the meaning given below.\n"
        "ARTICLE II - TERM\n"
        "This Agreement lasts one year. Section 5 shall apply to renewals.\n"
        "Section 3. Payment\n"
        "Fees are payable monthly.\n"
    )
    paths = [c.node_path for c in result.analyzable_segments]
    assert paths == ["judul", "Pasal 1", "Pasal II", "Pasal 3"]
    # "Section 5 shall apply ..." is a sentence inside Article II, not a heading.
    assert "Section 5 shall apply" in result.analyzable_segments[2].text


def test_numbered_caps_heading_lines() -> None:
    result = _segments_from_text(
        "1. DEFINITIONS\nWords have meanings.\n2. CONFIDENTIALITY\nKeep secrets.\n"
    )
    assert [c.node_path for c in result.analyzable_segments] == ["Pasal 1", "Pasal 2"]


def test_numbered_caps_attachment_is_not_a_clause_heading() -> None:
    result = _segments_from_text(
        "1. DEFINITIONS\nWords have meanings.\n2. SCHEDULE OF FEES\nFee table.\n"
    )
    assert [c.node_path for c in result.analyzable_segments] == ["Pasal 1"]


def test_indonesian_contract_ignores_english_style_headings() -> None:
    # With Pasal headings present, "1. DEFINISI" and "Article 2" stay body text.
    result = _segments_from_text(
        "Pasal 1\n1. DEFINISI\nIsi pasal satu.\nPasal 2\nArticle 2 Term\nIsi pasal dua.\n"
    )
    assert [c.node_path for c in result.analyzable_segments] == ["Pasal 1", "Pasal 2"]
    assert "1. DEFINISI" in result.analyzable_segments[0].text


def test_indonesian_docx_numbered_caps_paragraph_is_not_a_heading() -> None:
    document = docx.Document()
    document.add_paragraph("Pasal 1")
    _numbered(document.add_paragraph("KETENTUAN UMUM"))
    document.add_paragraph("Isi pasal satu.")
    document.add_paragraph("Pasal 2")
    document.add_paragraph("Isi pasal dua.")
    buffer = io.BytesIO()
    document.save(buffer)

    pages = LocalDocumentParser._extract_docx(buffer.getvalue())
    result = segment(build_tree_from_pages(pages))
    assert [c.node_path for c in result.analyzable_segments] == ["Pasal 1", "Pasal 2"]
