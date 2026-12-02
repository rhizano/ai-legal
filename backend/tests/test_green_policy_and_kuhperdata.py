"""Green requires a citation; KUHPerdata from Aturan.org is storable and citable."""

from __future__ import annotations

import uuid

from app.models.enums import JenisPeraturan, RiskClassification
from app.services.citation_guardrails import _canonical_jenis
from app.services.mcp_grounding import _resolve_jenis
from app.services.norm_hierarchy import rank
from app.services.reranking import RankedCandidate
from app.services.retrieval import Candidate
from app.services.risk_classification import (
    UNVERIFIED_BASIS_ISSUE,
    RiskJudgment,
    classify,
)


def _evidence() -> list[RankedCandidate]:
    cand = Candidate(
        chunk_id=uuid.uuid4(),
        source_id=uuid.uuid4(),
        source_type="regulation_document",
        pasal="Pasal 1",
        ayat=None,
        text="Isi.",
        dense_score=0.0,
        sparse_score=0.0,
        combined_score=0.5,
    )
    return [RankedCandidate(candidate=cand, rerank_score=1.0)]


class _Judge:
    def __init__(self, judgment: RiskJudgment) -> None:
        self._judgment = judgment

    def judge(self, clause_text, evidence):  # noqa: ANN001
        return self._judgment


def test_no_relevant_evidence_is_yellow_not_green() -> None:
    result = classify(
        "Klausa.",
        _evidence(),
        provider=_Judge(RiskJudgment(has_relevant_evidence=False)),
    )
    assert result.risk_classification is RiskClassification.YELLOW_FLAG
    assert result.no_legal_basis is True
    assert UNVERIFIED_BASIS_ISSUE in result.issues


def test_relevant_compliant_evidence_stays_green() -> None:
    result = classify(
        "Klausa.",
        _evidence(),
        provider=_Judge(RiskJudgment(has_relevant_evidence=True)),
    )
    assert result.risk_classification is RiskClassification.GREEN_FLAG


def test_kuhperdata_recognised_from_aturan_org_labels() -> None:
    kuh = JenisPeraturan.KUHPERDATA.value
    assert _resolve_jenis("Undang-Undang", "Kitab Undang-Undang Hukum Perdata") == kuh
    assert _resolve_jenis(None, "Burgerlijk Wetboek voor Indonesie") == kuh
    assert _resolve_jenis("KUHPerdata", None) == kuh
    # A normal UU is unaffected.
    assert _resolve_jenis("Undang-Undang", "Undang-Undang Nomor 1 Tahun 1974") == "UU"


def test_kuhperdata_citation_label_resolves_and_ranks_as_statute() -> None:
    assert _canonical_jenis("KUHPerdata") == "KUHPerdata"
    assert _canonical_jenis("Kitab Undang-Undang Hukum Perdata") == "KUHPerdata"
    assert rank("KUHPerdata") == rank("UU")


def test_judged_nomor_with_tahun_tail_is_normalised() -> None:
    from app.services.gemini_connector import _parse_provision

    ref = _parse_provision(
        {"jenis_peraturan": "UU", "nomor": "27 Tahun 2026", "tahun": 2026, "pasal": "Pasal 82", "ayat": "(2)"}
    )
    assert (ref.nomor, ref.tahun, ref.ayat) == ("27", 2026, "2")
    ref = _parse_provision(
        {"jenis_peraturan": "Perda", "nomor": "Nomor 6 Tahun 2004", "tahun": None, "pasal": "32"}
    )
    assert (ref.nomor, ref.tahun) == ("6", 2004)
    # Slash-style nomor is kept as-is.
    ref = _parse_provision(
        {"jenis_peraturan": "POJK", "nomor": "12/POJK.03/2021", "tahun": 2021, "pasal": "1"}
    )
    assert ref.nomor == "12/POJK.03/2021"


def test_bare_nomor_guard_in_resolver() -> None:
    from app.services.citation_guardrails import _bare_nomor

    assert _bare_nomor("27 Tahun 2026") == "27"
    assert _bare_nomor("Nomor 6 Tahun 2004") == "6"
    assert _bare_nomor("No. 35") == "35"
    assert _bare_nomor("35") == "35"
