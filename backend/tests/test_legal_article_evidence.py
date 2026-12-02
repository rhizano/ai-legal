"""Legal_Article chunks as supporting evidence only (never a Citation).

Covers the plain-text chunker for articles, the Indexer switch to it, the
evidence label added in the analysis engine, the referenced-ayat context, and
the judge-prompt rule. Pure unit tests with fakes; no database or network.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace

from app.models.enums import IndexSourceType
from app.services import analysis_engine
from app.services.analysis_engine import (
    ARTICLE_LABEL_PREFIX,
    _with_article_identity,
    _with_referenced_ayat,
)
from app.services.chunking import chunk_plain_text
from app.services.gemini_connector import _JUDGE_INSTRUCTIONS, _evidence_block
from app.services.indexer import index_document
from app.services.reranking import RankedCandidate
from app.services.retrieval import Candidate


def _cand(
    source_type: IndexSourceType, source_id: uuid.UUID, text: str, pasal="Bagian 1", ayat=None
):
    return Candidate(
        chunk_id=uuid.uuid4(),
        source_type=source_type,
        source_id=source_id,
        pasal=pasal,
        ayat=ayat,
        text=text,
        dense_score=1.0,
        sparse_score=1.0,
        combined_score=1.0,
    )


# --- chunk_plain_text -------------------------------------------------------


def test_plain_chunker_packs_paragraphs_without_pasal():
    text = "Paragraf satu tentang PKWT.\n\nParagraf dua.\n\nParagraf tiga."
    result = chunk_plain_text(text, max_chars=40)
    assert result.ok
    assert [c.pasal for c in result.chunks] == [
        f"Bagian {i + 1}" for i in range(len(result.chunks))
    ]
    assert all(c.ayat is None for c in result.chunks)
    joined = " ".join(c.text.replace("\n", " ") for c in result.chunks)
    assert joined == "Paragraf satu tentang PKWT. Paragraf dua. Paragraf tiga."


def test_plain_chunker_splits_long_paragraph_and_respects_limit():
    text = " ".join(["kata"] * 500)
    result = chunk_plain_text(text, max_chars=100)
    assert result.ok and len(result.chunks) > 1
    assert all(len(c.text) <= 100 for c in result.chunks)
    assert [c.order for c in result.chunks] == list(range(len(result.chunks)))


def test_plain_chunker_empty_text_is_error():
    result = chunk_plain_text("   \n\n ")
    assert not result.ok and result.chunks == []


# --- Indexer uses the plain chunker for articles ------------------------------


class _Repo:
    def __init__(self):
        self.added = []

    def add_chunk(self, chunk):
        self.added.append(chunk)


class _Embed:
    dim = 2

    def embed(self, texts):
        return [[0.0, 1.0] for _ in texts]


def test_index_document_article_does_not_need_pasal():
    repo = _Repo()
    result = index_document(
        session=SimpleNamespace(),
        text="Artikel tanpa struktur pasal.\n\nParagraf kedua.",
        source_id=uuid.uuid4(),
        source_type=IndexSourceType.LEGAL_ARTICLE,
        embedding_provider=_Embed(),
        repository=repo,
    )
    assert result.chunks_added == len(repo.added) >= 1
    assert all(c.source_type is IndexSourceType.LEGAL_ARTICLE for c in repo.added)
    assert repo.added[0].pasal == "Bagian 1"


# --- evidence label ---------------------------------------------------------


class _Query:
    def __init__(self, rows):
        self._rows = rows

    def filter(self, *_a, **_k):
        return self

    def all(self):
        return self._rows


class _Session:
    def __init__(self, articles):
        self._articles = articles

    def query(self, _model):
        return _Query(self._articles)


def test_article_chunks_are_labelled_and_orphans_dropped():
    art_id, orphan_id, reg_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    art = SimpleNamespace(id=art_id, judul="Batas PKWT", sumber="Jurnal X", tahun=2026)
    cands = [
        _cand(IndexSourceType.LEGAL_ARTICLE, art_id, "PKWT paling lama 2 tahun."),
        _cand(IndexSourceType.LEGAL_ARTICLE, orphan_id, "dihapus"),
        _cand(IndexSourceType.REGULATION_DOCUMENT, reg_id, "teks pasal", pasal="Pasal 82"),
    ]
    out = _with_article_identity(_Session([art]), cands)
    assert len(out) == 2
    assert (
        out[0].text
        == f"[{ARTICLE_LABEL_PREFIX}: Batas PKWT, Jurnal X, 2026] PKWT paling lama 2 tahun."
    )
    assert out[0].chunk_id == cands[0].chunk_id  # used_chunk_refs unchanged
    assert out[1] is cands[2]  # regulation chunk untouched


def test_no_article_chunks_skips_db():
    cands = [_cand(IndexSourceType.REGULATION_DOCUMENT, uuid.uuid4(), "x", pasal="Pasal 1")]

    class _Boom:
        def query(self, _m):  # pragma: no cover - must not be called
            raise AssertionError("should not query")

    assert _with_article_identity(_Boom(), cands) == cands


def test_article_evidence_sorted_after_regulations():
    art = _cand(
        IndexSourceType.LEGAL_ARTICLE, uuid.uuid4(), f"[{ARTICLE_LABEL_PREFIX}: A] isi artikel"
    )
    pp = _cand(
        IndexSourceType.REGULATION_DOCUMENT,
        uuid.uuid4(),
        "[PP Nomor 35 Tahun 2021 tentang X; berlaku sejak 2021-02-02] lima tahun",
        pasal="Pasal 8",
    )
    uu = _cand(
        IndexSourceType.REGULATION_DOCUMENT,
        uuid.uuid4(),
        "[UU Nomor 27 Tahun 2026 tentang Y; berlaku sejak 2026-10-28] dua tahun",
        pasal="Pasal 82",
    )
    block = _evidence_block([RankedCandidate(c, 1.0) for c in (art, pp, uu)])
    lines = block.splitlines()
    assert "UU Nomor 27" in lines[0] and "PP Nomor 35" in lines[1] and "ARTIKEL HUKUM" in lines[2]


def test_articles_keep_reserved_slots_when_many_regulations():
    regs = [
        _cand(
            IndexSourceType.REGULATION_DOCUMENT,
            uuid.uuid4(),
            f"[PP Nomor {i} Tahun 2021 tentang X] isi",
            pasal=f"Pasal {i}",
        )
        for i in range(10)
    ]
    arts = [
        _cand(IndexSourceType.LEGAL_ARTICLE, uuid.uuid4(), f"[{ARTICLE_LABEL_PREFIX}: A{i}] isi")
        for i in range(3)
    ]
    lines = _evidence_block([RankedCandidate(c, 1.0) for c in regs + arts]).splitlines()
    assert len(lines) == 8
    assert sum("ARTIKEL HUKUM" in line for line in lines) == 2
    assert "A0]" in lines[6] and "A1]" in lines[7]


def test_judge_prompt_forbids_citing_articles():
    assert "ARTIKEL HUKUM" in _JUDGE_INSTRUCTIONS
    assert "JANGAN pernah dimasukkan" in _JUDGE_INSTRUCTIONS


# --- referenced ayat context ---------------------------------------------------


class _ExecSession:
    def __init__(self, rows):
        self.rows = rows
        self.calls = 0

    def execute(self, _stmt):
        self.calls += 1
        return SimpleNamespace(all=lambda: self.rows)


def test_referenced_ayat_is_prepended():
    c = _cand(
        IndexSourceType.REGULATION_DOCUMENT,
        uuid.uuid4(),
        "Jangka waktu sebagaimana dimaksud pada ayat (1) paling lama 2 (dua) tahun.",
        pasal="Pasal 82",
        ayat="(2)",
    )
    s = _ExecSession([("(1)", "Perjanjian Kerja waktu tertentu didasarkan atas jangka waktu.")])
    out = _with_referenced_ayat(s, c)
    assert out.startswith("(konteks ayat 1: Perjanjian Kerja waktu tertentu")
    assert out.endswith(c.text)


def test_no_reference_no_query():
    c = _cand(
        IndexSourceType.REGULATION_DOCUMENT,
        uuid.uuid4(),
        "Tanpa rujukan.",
        pasal="Pasal 1",
        ayat="(1)",
    )
    s = _ExecSession([])
    assert _with_referenced_ayat(s, c) == c.text and s.calls == 0


def test_article_label_prefix_constant_is_used_by_engine():
    assert analysis_engine.ARTICLE_LABEL_PREFIX.startswith("ARTIKEL HUKUM")
