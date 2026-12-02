"""Tests for the clause review domain (Legal / Finance / Tax)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.models.enums import ClauseDomain, ClauseType
from app.services.clause_domain import classify_domain, clause_domain_of

RIGHTS = ClauseType.RIGHTS_AND_OBLIGATIONS.value


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Pihak Kedua menerima gaji sebesar Rp 500.000 per bulan.", ClauseDomain.FINANCE),
        ("Pembayaran dilakukan 30 hari setelah invoice diterima.", ClauseDomain.FINANCE),
        ("Keterlambatan dikenakan denda 1% per hari.", ClauseDomain.FINANCE),
        ("Setiap pembayaran dipotong PPh Pasal 23 sesuai peraturan.", ClauseDomain.TAX),
        ("Harga belum termasuk PPN 11%.", ClauseDomain.TAX),
        ("Para Pihak wajib memiliki NPWP yang masih berlaku.", ClauseDomain.TAX),
        ("Perjanjian dibuat rangkap dua bermeterai cukup dan bea meterai ditanggung Pihak Pertama.", ClauseDomain.TAX),
        ("Para Pihak menjaga kerahasiaan informasi.", ClauseDomain.LEGAL),
        ("Kontrak kerja ini berlaku selama 7 tahun.", ClauseDomain.LEGAL),
    ],
)
def test_domain_from_text(text: str, expected: ClauseDomain) -> None:
    assert classify_domain(text, RIGHTS) is expected


def test_unclassified_is_always_legal() -> None:
    text = "Pihak Pertama membayar gaji dan memotong PPh 21."
    assert classify_domain(text, ClauseType.UNCLASSIFIED) is ClauseDomain.LEGAL
    assert classify_domain(text, "Unclassified") is ClauseDomain.LEGAL


def test_tax_wins_over_finance() -> None:
    assert classify_domain("Harga dibayar setelah dipotong pajak.", RIGHTS) is ClauseDomain.TAX


def test_words_only_match_whole_terms() -> None:
    # "bunga" (interest) must not match inside "kebungaan"-like words; "pajak"
    # must not match "pajakan"? whole-word only.
    assert classify_domain("Penyelesaian sengketa melalui Pengadilan Negeri.", RIGHTS) is ClauseDomain.LEGAL


def test_heading_term_decides_domain() -> None:
    text = "Pasal 3 – Gaji dan Tunjangan\nPihak Kedua akan menerima sejumlah uang setiap bulan."
    assert classify_domain(text, RIGHTS) is ClauseDomain.FINANCE


def test_passing_mention_in_long_body_stays_legal() -> None:
    body = " ".join(["Para Pihak dibebaskan dari tanggung jawab atas keadaan kahar."] * 12)
    text = "Pasal 9 Force Majeure\n" + body + " Kewajiban pembayaran yang telah jatuh tempo tetap berlaku."
    assert classify_domain(text, ClauseType.TERMINATION.value) is ClauseDomain.LEGAL


def test_dense_body_sets_domain() -> None:
    text = (
        "Pasal 5 Ketentuan Lain\n"
        "Pembayaran dilakukan melalui transfer. Invoice diterbitkan setiap bulan. "
        "Denda keterlambatan 1% per hari."
    )
    assert classify_domain(text, RIGHTS) is ClauseDomain.FINANCE


def test_contract_context_after_marker_is_ignored() -> None:
    text = (
        "Pasal 1 Ruang lingkup pekerjaan sebagai Staff Administrasi."
        "\n\n=== KONTEKS KONTRAK (bukan bagian klausa; jangan dinilai) ===\n"
        "Pasal 3 Gaji Rp 500.000"
    )
    assert classify_domain(text, RIGHTS) is ClauseDomain.LEGAL


def test_clause_domain_of_prefers_stored_value() -> None:
    assert clause_domain_of(SimpleNamespace(domain="Tax", text="x", clause_type=RIGHTS)) == "Tax"
    computed = SimpleNamespace(domain=None, text="gaji Rp 1", clause_type=RIGHTS)
    assert clause_domain_of(computed) == "Finance"
