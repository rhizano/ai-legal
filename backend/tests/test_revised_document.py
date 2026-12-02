"""Tests for the revised-document download: tracked changes + review comments.

Offline: the original .docx is built in memory with python-docx, the contract /
clauses / findings are simple stand-ins and the storage is in-memory.
"""

from __future__ import annotations

import io
import uuid
import zipfile
from types import SimpleNamespace

import docx
import pytest
from docx.shared import Pt

from app.services.revised_document import build_revised_document, comment_paragraphs

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


class _Storage:
    def __init__(self, data: bytes | None) -> None:
        self.data = data

    def get(self, _ref):
        if self.data is None:
            raise KeyError(_ref)
        return self.data


class _Query:
    def __init__(self, rows):
        self.rows = rows

    def filter(self, *_a, **_k):
        return self

    def all(self):
        return self.rows


class _Session:
    def __init__(self, contract, regulations=()):
        self.contract = contract
        self.regulations = list(regulations)

    def get(self, _model, _id):
        return self.contract

    def query(self, _model):
        return _Query(self.regulations)


def _original_docx() -> bytes:
    d = docx.Document()
    d.add_paragraph("PERJANJIAN KERJA")
    d.add_paragraph("Pasal 1")
    p = d.add_paragraph()
    bold = p.add_run("Pihak Kedua ")
    bold.bold = True
    p.add_run("bekerja selama 7 tahun sejak tanggal tanda tangan.")
    d.add_paragraph("Pasal 2")
    d.add_paragraph("Gaji dibayar setiap bulan.")
    d.add_paragraph("Denda keterlambatan sebesar 50% per hari.")
    for para in d.paragraphs:
        for run in para.runs:
            run.font.size = Pt(11)
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


def _citation(reg_id):
    return SimpleNamespace(
        jenis_peraturan="PP", nomor="35", tahun=2021, pasal="Pasal 8", ayat="1",
        status_flag=None, source_record_id=reg_id,
    )


def _clause(order, text, proposed=None, decision="accepted", finding=None):
    redlines = []
    if proposed is not None:
        redlines.append(SimpleNamespace(decision=decision, proposed_text=proposed))
    return SimpleNamespace(
        id=uuid.uuid4(), order_index=order, text=text, redlines=redlines, finding=finding
    )


def _finding(reg_id):
    return SimpleNamespace(
        risk_classification="Red_Flag",
        no_legal_basis=False,
        rationale="Jangka waktu PKWT melebihi batas 5 tahun.",
        issues=["[Material] Jangka waktu 7 tahun melanggar batas PKWT. Saran: ubah ke 5 tahun."],
        citations=[_citation(reg_id), _citation(reg_id)],
        validation_reason=None,
    )


def _contract(clauses, fmt="docx"):
    return SimpleNamespace(
        id=uuid.uuid4(), nama_file="PKWT.docx", format=fmt, file_ref="file://x", clauses=clauses
    )


def _build(clauses, data, fmt="docx", regulations=()):
    contract = _contract(clauses, fmt)
    return build_revised_document(
        _Session(contract, regulations), contract_id=contract.id, storage=_Storage(data)
    )


def _xml(data: bytes, part: str) -> str:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        return z.read(part).decode("utf-8")


def _texts(el, tag):
    return "".join(t.text or "" for t in el.iter(f"{W}{tag}"))


@pytest.fixture
def pkwt():
    reg_id = uuid.uuid4()
    reg = SimpleNamespace(id=reg_id, judul="PKWT, Alih Daya, Waktu Kerja", wilayah=None)
    clauses = [
        _clause(0, "PERJANJIAN KERJA"),
        _clause(
            1,
            "Pasal 1\nPihak Kedua bekerja selama 7 tahun sejak tanggal tanda tangan.",
            proposed="Pasal 1\nPihak Kedua bekerja selama 5 (lima) tahun sejak tanggal tanda tangan.",
            finding=_finding(reg_id),
        ),
        _clause(
            2,
            "Pasal 2\nGaji dibayar setiap bulan.\nDenda keterlambatan sebesar 50% per hari.",
            proposed="Pasal 2\nGaji dibayar setiap bulan.\nGaji dibayar paling lambat tanggal 25.",
        ),
    ]
    return clauses, reg


def test_changes_are_tracked_deletions_and_highlighted_insertions(pkwt):
    clauses, reg = pkwt
    result = _build(clauses, _original_docx(), regulations=[reg])
    assert result.formatting_preserved is True
    assert result.clauses_revised == 2

    body = docx.Document(io.BytesIO(result.data)).element.body
    deleted = " ".join(_texts(d, "delText") for d in body.iter(f"{W}del"))
    inserted = " ".join(_texts(i, "t") for i in body.iter(f"{W}ins"))
    assert "7" in deleted
    assert "5 (lima)" in inserted
    # Unchanged words are not touched by the diff.
    assert "bekerja selama" not in deleted
    # Every insertion run: yellow highlight, black font.
    for ins in body.iter(f"{W}ins"):
        for r in ins.iter(f"{W}r"):
            assert r.find(f"{W}rPr/{W}highlight").get(f"{W}val") == "yellow"
            assert r.find(f"{W}rPr/{W}color").get(f"{W}val") == "000000"
    # Every deletion run: struck through, red font.
    for d in body.iter(f"{W}del"):
        for r in d.iter(f"{W}r"):
            assert r.find(f"{W}rPr/{W}strike") is not None
            assert r.find(f"{W}rPr/{W}color").get(f"{W}val") == "FF0000"
    # Tracked changes carry the reviewer name and a date.
    first_ins = next(body.iter(f"{W}ins"))
    assert first_ins.get(f"{W}author") == "Erajaya Legal Review (AI)"
    assert first_ins.get(f"{W}date")


def test_original_run_formatting_is_kept(pkwt):
    clauses, reg = pkwt
    body = docx.Document(io.BytesIO(_build(clauses, _original_docx(), regulations=[reg]).data)).element.body
    bold_runs = [r for r in body.iter(f"{W}r") if r.find(f"{W}rPr/{W}b") is not None]
    assert any(_texts(r, "t") == "Pihak Kedua " for r in bold_runs)


def test_replaced_line_is_deleted_paragraph_and_new_paragraph_inserted(pkwt):
    clauses, reg = pkwt
    data = _build(clauses, _original_docx(), regulations=[reg]).data
    body = docx.Document(io.BytesIO(data)).element.body
    paras = list(body.iter(f"{W}p"))
    # A line rewritten end to end: one whole deletion then one whole insertion.
    target = [p for p in paras if "Denda" in _texts(p, "delText")]
    assert len(target) == 1
    dels = list(target[0].iter(f"{W}del"))
    inss = list(target[0].iter(f"{W}ins"))
    assert [_texts(d, "delText") for d in dels] == ["Denda keterlambatan sebesar 50% per hari."]
    assert [_texts(i, "t") for i in inss] == ["Gaji dibayar paling lambat tanggal 25."]


def test_removed_and_added_lines_track_paragraph_marks():
    clauses = [
        _clause(
            0,
            "Pasal 2\nGaji dibayar setiap bulan.\nDenda keterlambatan sebesar 50% per hari.",
            proposed="Pasal 2\nGaji dibayar setiap bulan.",
        ),
        _clause(1, "Pasal 1", proposed="Pasal 1\nPara pihak tunduk pada hukum Indonesia."),
    ]
    data = _build(clauses, _original_docx()).data
    paras = list(docx.Document(io.BytesIO(data)).element.body.iter(f"{W}p"))
    removed = [p for p in paras if "Denda" in _texts(p, "delText")]
    assert removed[0].find(f"{W}pPr/{W}rPr/{W}del") is not None
    added = [p for p in paras if "tunduk pada hukum" in _texts(p, "t")]
    assert added[0].find(f"{W}pPr/{W}rPr/{W}ins") is not None
    pasal1 = next(p for p in paras if _texts(p, "t") == "Pasal 1")
    assert paras.index(added[0]) == paras.index(pasal1) + 1


def test_one_comment_per_revised_clause_with_assessment_and_citations(pkwt):
    clauses, reg = pkwt
    data = _build(clauses, _original_docx(), regulations=[reg]).data
    comments = _xml(data, "word/comments.xml")
    assert comments.count("<w:comment ") == 2
    assert 'w:author="Erajaya Legal Review (AI)"' in comments
    assert "Red Flag" in comments
    assert "Jangka waktu PKWT melebihi batas 5 tahun." in comments
    assert "Saran: ubah ke 5 tahun." in comments
    assert "PP Nomor 35 Tahun 2021 tentang PKWT, Alih Daya, Waktu Kerja, Pasal 8 ayat (1)" in comments
    assert comments.count("PP Nomor 35 Tahun 2021") == 1  # duplicate citations collapsed
    document_xml = _xml(data, "word/document.xml")
    assert document_xml.count("<w:commentRangeStart") == 2
    assert document_xml.count("<w:commentRangeEnd") == 2
    assert document_xml.count("<w:commentReference") == 2


def test_rejected_redline_is_not_applied(pkwt):
    clauses, reg = pkwt
    for c in clauses:
        for r in c.redlines:
            r.decision = "rejected"
    original = _original_docx()
    result = _build(clauses, original, regulations=[reg])
    assert result.clauses_revised == 0
    assert result.data == original


def test_non_docx_source_is_rebuilt_with_tracked_changes(pkwt):
    clauses, reg = pkwt
    result = _build(clauses, None, fmt="pdf", regulations=[reg])
    assert result.formatting_preserved is False
    assert result.clauses_revised == 2
    xml = _xml(result.data, "word/document.xml")
    assert "<w:del " in xml and "<w:ins " in xml
    assert _xml(result.data, "word/comments.xml").count("<w:comment ") == 2


def test_comment_without_citation_says_so():
    finding = SimpleNamespace(
        risk_classification="Yellow_Flag", no_legal_basis=True, rationale=None,
        issues=[], citations=[], validation_reason="Disetujui dengan catatan",
    )
    lines = comment_paragraphs(_clause(0, "x", finding=finding), {})
    assert any("tidak ditemukan dasar hukum" in line for line in lines)
    assert "Dasar hukum (citation): -" in lines
    assert "Catatan reviewer: Disetujui dengan catatan" in lines


def test_list_marker_written_by_amendment_is_not_inserted():
    # Word auto-numbering is not in the paragraph text; "(1)" from the amendment
    # must not be tracked as an insertion duplicating the automatic number.
    clauses = [
        _clause(
            0,
            "Gaji dibayar setiap bulan.",
            proposed="(1) Gaji dibayar setiap bulan paling lambat tanggal 25.",
        )
    ]
    body = docx.Document(io.BytesIO(_build(clauses, _original_docx()).data)).element.body
    inserted = " ".join(_texts(i, "t") for i in body.iter(f"{W}ins"))
    assert "paling lambat tanggal 25" in inserted
    assert "(1)" not in inserted


def test_comment_states_reviewer_rejected_the_risk():
    from types import SimpleNamespace as NS

    from app.services.revised_document import comment_paragraphs

    finding = NS(risk_classification="Yellow_Flag", no_legal_basis=False, rationale="r",
                 issues=[], citations=[], validation_status="rejected", validation_reason="Praktik standar")
    text = "\n".join(comment_paragraphs(NS(finding=finding), {}))
    assert "Validasi reviewer atas risiko: DITOLAK" in text
    assert "Catatan reviewer: Praktik standar" in text

    finding.validation_status = "none"
    assert "Validasi reviewer" not in "\n".join(comment_paragraphs(NS(finding=finding), {}))
