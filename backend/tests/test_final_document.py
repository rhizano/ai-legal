"""Final document: only accepted Redlines applied, no Track Changes, no comments."""

from __future__ import annotations

import io
import uuid
import zipfile
from types import SimpleNamespace

import docx
import pytest
from docx.oxml import OxmlElement
from docx.oxml.ns import qn

from app.services.docx_track_changes import accept_all_revisions, remove_all_comments
from app.services.revised_document import ContractNotFinalError, build_final_document

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


class _Storage:
    def __init__(self, data: bytes | None) -> None:
        self.data = data

    def get(self, ref):  # noqa: ANN001, ANN201
        if self.data is None:
            raise KeyError(ref)
        return self.data


class _Session:
    def __init__(self, contract) -> None:  # noqa: ANN001
        self.contract = contract

    def get(self, _model, _id):  # noqa: ANN001, ANN201
        return self.contract


def _original(with_tracked_change: bool = False) -> bytes:
    d = docx.Document()
    d.add_paragraph("PERJANJIAN KERJA")
    d.add_paragraph("Pasal 1")
    d.add_paragraph("Pihak Kedua bekerja selama 7 tahun sejak tanggal tanda tangan.")
    d.add_paragraph("Pasal 2")
    d.add_paragraph("Gaji dibayar setiap bulan.")
    p = d.add_paragraph("Denda keterlambatan sebesar 50% per hari.")
    if with_tracked_change:
        # A revision someone left in the uploaded file: an inserted word and a
        # deleted word, still pending.
        ins = OxmlElement("w:ins")
        ins.set(qn("w:id"), "1")
        ins.set(qn("w:author"), "Counterparty")
        r = OxmlElement("w:r")
        t = OxmlElement("w:t")
        t.text = " TAMBAHAN"
        r.append(t)
        ins.append(r)
        p._p.append(ins)  # noqa: SLF001
        dele = OxmlElement("w:del")
        dele.set(qn("w:id"), "2")
        dele.set(qn("w:author"), "Counterparty")
        r2 = OxmlElement("w:r")
        dt = OxmlElement("w:delText")
        dt.text = " DIHAPUS"
        r2.append(dt)
        dele.append(r2)
        p._p.append(dele)  # noqa: SLF001
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


def _clause(order, text, proposed=None, decision="accepted"):  # noqa: ANN001, ANN202
    redlines = [SimpleNamespace(decision=decision, proposed_text=proposed)] if proposed else []
    return SimpleNamespace(
        id=uuid.uuid4(), order_index=order, text=text, redlines=redlines, finding=None
    )


def _clauses():  # noqa: ANN202
    return [
        _clause(0, "PERJANJIAN KERJA"),
        _clause(
            1,
            "Pasal 1\nPihak Kedua bekerja selama 7 tahun sejak tanggal tanda tangan.",
            proposed=(
                "Pasal 1\nPihak Kedua bekerja selama 5 (lima) tahun sejak tanggal tanda tangan."
            ),
        ),
        _clause(
            2,
            "Pasal 2\nGaji dibayar setiap bulan.\nDenda keterlambatan sebesar 50% per hari.",
            proposed=(
                "Pasal 2\nGaji dibayar setiap bulan.\nDenda keterlambatan sebesar 1% per hari."
            ),
            decision="rejected",
        ),
    ]


def _build(clauses, data, status="Selesai"):  # noqa: ANN001, ANN202
    contract = SimpleNamespace(
        id=uuid.uuid4(), nama_file="PKWT.docx", format="docx", file_ref="file://x",
        clauses=clauses, review_status=status,
    )
    return build_final_document(_Session(contract), contract_id=contract.id, storage=_Storage(data))


def _all_xml(data: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        return "".join(z.read(n).decode("utf-8") for n in z.namelist() if n.endswith(".xml"))


def _paragraphs(data: bytes) -> list[str]:
    return [p.text for p in docx.Document(io.BytesIO(data)).paragraphs if p.text.strip()]


def test_final_document_applies_only_accepted_amendments_cleanly() -> None:
    result = _build(_clauses(), _original())

    assert result.filename == "PKWT (final).docx"
    assert result.formatting_preserved is True
    assert result.clauses_revised == 1
    assert _paragraphs(result.data) == [
        "PERJANJIAN KERJA",
        "Pasal 1",
        "Pihak Kedua bekerja selama 5 (lima) tahun sejak tanggal tanda tangan.",
        "Pasal 2",
        "Gaji dibayar setiap bulan.",
        "Denda keterlambatan sebesar 50% per hari.",  # rejected amendment not applied
    ]
    xml = _all_xml(result.data)
    for marker in ("<w:ins ", "<w:del ", "w:delText", "w:highlight", "commentReference",
                   "commentRangeStart"):
        assert marker not in xml, marker
    with zipfile.ZipFile(io.BytesIO(result.data)) as z:
        assert not any("comments" in name for name in z.namelist())


def test_final_document_accepts_revisions_already_in_the_original() -> None:
    result = _build([_clause(0, "PERJANJIAN KERJA")], _original(with_tracked_change=True))

    last = _paragraphs(result.data)[-1]
    assert last == "Denda keterlambatan sebesar 50% per hari. TAMBAHAN"
    xml = _all_xml(result.data)
    assert "<w:ins " not in xml and "<w:del " not in xml and "DIHAPUS" not in xml


def test_final_document_requires_completed_review() -> None:
    with pytest.raises(ContractNotFinalError):
        _build(_clauses(), _original(), status="Sedang Berjalan")


def test_final_document_rebuilds_when_original_is_missing() -> None:
    result = _build(_clauses(), None)

    assert result.formatting_preserved is False
    texts = _paragraphs(result.data)
    assert "Pihak Kedua bekerja selama 5 (lima) tahun sejak tanggal tanda tangan." in texts
    assert "<w:ins " not in _all_xml(result.data)


def test_accept_all_revisions_merges_paragraph_with_deleted_mark_and_keeps_new_formatting() -> None:
    d = docx.Document()
    first = d.add_paragraph("Awal kalimat")
    d.add_paragraph("lanjutan kalimat.")
    # First paragraph's mark is deleted: on accept it joins the next paragraph.
    ppr = first._p.get_or_add_pPr()  # noqa: SLF001
    rpr = OxmlElement("w:rPr")
    mark = OxmlElement("w:del")
    mark.set(qn("w:id"), "5")
    mark.set(qn("w:author"), "x")
    rpr.append(mark)
    ppr.append(rpr)
    # A formatting change record on a run.
    run_rpr = first.runs[0]._r.get_or_add_rPr()  # noqa: SLF001
    change = OxmlElement("w:rPrChange")
    change.set(qn("w:id"), "6")
    change.set(qn("w:author"), "x")
    run_rpr.append(change)

    accepted = accept_all_revisions(d)

    assert accepted == 2
    assert [p.text for p in d.paragraphs] == ["Awal kalimatlanjutan kalimat."]
    assert not list(d.element.body.iter(f"{W}rPrChange"))


def test_remove_all_comments_drops_anchors_and_comment_part() -> None:
    d = docx.Document()
    p = d.add_paragraph("Teks dengan komentar.")
    for tag in ("w:commentRangeStart", "w:commentRangeEnd"):
        el = OxmlElement(tag)
        el.set(qn("w:id"), "0")
        p._p.append(el)  # noqa: SLF001
    r = OxmlElement("w:r")
    ref = OxmlElement("w:commentReference")
    ref.set(qn("w:id"), "0")
    r.append(ref)
    p._p.append(r)  # noqa: SLF001

    removed = remove_all_comments(d)

    assert removed == 3
    assert p.text == "Teks dengan komentar."
    assert not list(p._p.iter(f"{W}commentReference"))  # noqa: SLF001
