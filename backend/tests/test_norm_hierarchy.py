"""Tests for norm hierarchy (lex superior), leakage prompts and the classify guard."""

from __future__ import annotations

import json

from app.models.enums import JenisPeraturan
from app.services import norm_hierarchy as nh
from app.services.gemini_connector import _build_judge_payload
from app.services.retrieval import Candidate
from app.services.risk_classification import (
    DeterministicRiskJudgmentProvider,
    ProvisionReference,
    RiskJudgment,
    classify,
    looks_like_preamble,
)
from app.models.enums import RiskClassification

OUTLINE = (
    "\n\n=== KONTEKS KONTRAK (bukan bagian klausa; jangan dinilai) ===\n"
    "Daftar pasal dalam kontrak yang sama:\nPasal 2 Jangka waktu 48 bulan"
)


def _ref(jenis: str) -> ProvisionReference:
    return ProvisionReference(jenis_peraturan=jenis, nomor="1", tahun=2020, pasal="Pasal 1")


def test_every_enum_value_has_documented_tier():
    expected = {
        "UU": 1, "Perppu": 1, "PP": 2, "Perpres": 3, "Keppres": 3,
        "Permen": 4, "POJK": 4, "PBI": 4, "Perda": 5, "KUHPerdata": 1,
    }
    assert {j.value for j in JenisPeraturan} == set(expected)
    for value, tier in expected.items():
        assert nh.rank(value) == tier


def test_ordering():
    r = nh.rank
    assert r("UU") == r("Perppu") < r("PP") < r("Perpres") == r("Keppres")
    assert r("Keppres") < r("Permen") == r("POJK") == r("PBI") < r("Perda")


def test_rank_unknown_is_lowest():
    assert nh.rank("garbage-xyz") == nh.UNKNOWN_RANK > nh.rank("Perda")


def test_governing_and_outranks():
    refs = [_ref("Perda"), _ref("PP"), _ref("Permen")]
    assert nh.governing(refs).jenis_peraturan == "PP"
    assert nh.governing([]) is None
    assert nh.outranks("PP", "Perda")
    assert not nh.outranks("Perda", "PP")
    assert not nh.outranks("PP", "PP")


class _Fake:
    def __init__(self, judgment: RiskJudgment) -> None:
        self._j = judgment

    def judge(self, clause_text, evidence):
        return self._j


def _evidence():
    import dataclasses

    fields = {f.name for f in dataclasses.fields(Candidate)}
    assert "chunk_id" in fields
    from tests.test_vertex_connector import _ranked as gem_ranked

    return [gem_ranked()]


def test_no_deterministic_override_on_tier_copresence():
    """Tier co-presence alone must NOT demote a Red_Flag (no same-subject signal)."""
    for conflicting, support in (("Perda", "PP"), ("PP", "Perda"), ("PP", "PP")):
        j = RiskJudgment(
            conflicts_mandatory=True,
            conflicting_provision=_ref(conflicting),
            supporting_provisions=(_ref(support),),
            issues=("isu",),
            rationale="x",
        )
        res = classify("klausa", _evidence(), provider=_Fake(j))
        assert res.risk_classification is RiskClassification.RED_FLAG
        assert res.conflicting_provision.jenis_peraturan == conflicting
        assert res.rationale == "x"
        assert res.issues == ("isu",)

def test_prompts_contain_leakage_and_hierarchy():
    text = json.dumps(_build_judge_payload("klausa", _evidence()), ensure_ascii=False)
    assert "ANTI-KEBOCORAN" in text
    assert "SEBELUM penanda" in text
    assert nh.HIERARCHY_ORDERING_ID in text


def test_preamble_note_only_for_title_with_outline():
    title = "PERJANJIAN KERJA WAKTU TERTENTU" + OUTLINE
    assert looks_like_preamble(title)
    assert not looks_like_preamble("PERJANJIAN KERJA WAKTU TERTENTU")
    assert not looks_like_preamble("Pasal 2. Jangka waktu 48 bulan." + OUTLINE)
    assert "preamble" in json.dumps(_build_judge_payload(title, _evidence()))
    assert "preamble" not in json.dumps(_build_judge_payload("Pasal 2. Jangka 48 bulan.", _evidence()))


def test_deterministic_provider_does_not_flag_outline_only_title():
    title = "PERJANJIAN KERJA WAKTU TERTENTU" + OUTLINE
    res = classify(title, _evidence(), provider=DeterministicRiskJudgmentProvider())
    assert res.risk_classification is RiskClassification.GREEN_FLAG
    assert res.conflicting_provision is None
