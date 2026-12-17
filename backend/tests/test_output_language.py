"""Review output follows the clause language (English clause -> English output)."""

from __future__ import annotations

import json

from app.models.enums import RiskClassification
from app.services.gemini_connector import (
    _JUDGE_INSTRUCTIONS,
    _build_judge_payload,
    _parse_judgment,
)
from app.services.language import LANG_EN, LANG_ID, clause_language
from app.services.redline_generator import (
    _AMENDMENT_INSTRUCTIONS,
    _AMENDMENT_INSTRUCTIONS_EN,
    RedlineFinding,
    _amendment_prompt,
    _LlmAmendmentProvider,
)
from app.services.risk_classification import (
    UNVERIFIED_BASIS_ISSUE,
    UNVERIFIED_BASIS_ISSUE_EN,
    classify,
    unverified_basis_issue,
)

EN_CLAUSE = (
    "INTELLECTUAL PROPERTY AND OWNERSHIP\n"
    "The Seller shall not remove or obscure any copyright, trademark or other "
    "proprietary rights notice contained in the Products supplied by the Buyer."
)
ID_CLAUSE = (
    "Pasal 7\nPihak Kedua wajib menjaga kerahasiaan seluruh informasi yang "
    "diterima dari Pihak Pertama selama jangka waktu perjanjian ini."
)


def test_clause_language_detects_english_and_defaults_to_indonesian() -> None:
    assert clause_language(EN_CLAUSE) == LANG_EN
    assert clause_language(ID_CLAUSE) == LANG_ID
    assert clause_language("") == LANG_ID
    assert clause_language("TERM") == LANG_ID  # too little to tell
    # The contract outline after the marker does not count.
    assert clause_language(f"{ID_CLAUSE}\n=== KONTEKS KONTRAK ===\n{EN_CLAUSE}") == LANG_ID


def _prompt(clause: str) -> str:
    payload = _build_judge_payload(clause, [])
    return payload["contents"][0]["parts"][0]["text"]


def test_judge_prompt_asks_english_output_for_english_clause() -> None:
    prompt = _prompt(EN_CLAUSE)
    assert "ATURAN BAHASA OUTPUT" in prompt
    assert "dalam bahasa Indonesia" not in prompt.split("KLAUSA:")[0]


def test_judge_prompt_unchanged_for_indonesian_clause() -> None:
    prompt = _prompt(ID_CLAUSE)
    assert prompt.startswith(_JUDGE_INSTRUCTIONS)
    assert "ATURAN BAHASA OUTPUT" not in prompt


def test_issue_suggestion_label_follows_language() -> None:
    raw = json.dumps(
        {"issues": [{"tingkat": "material", "masalah": "No time limit.", "saran": "Add one."}]}
    )
    english = _parse_judgment(raw, LANG_EN).issues
    assert english == ("[Material] No time limit. Suggestion: Add one.",)
    assert _parse_judgment(raw).issues == ("[Material] No time limit. Saran: Add one.",)


def test_fixed_texts_follow_language() -> None:
    assert unverified_basis_issue(EN_CLAUSE) == UNVERIFIED_BASIS_ISSUE_EN
    assert unverified_basis_issue(ID_CLAUSE) == UNVERIFIED_BASIS_ISSUE
    assert classify(EN_CLAUSE, []).rationale.startswith("no legal basis")
    assert classify(ID_CLAUSE, []).rationale.startswith("tidak ada dasar hukum")


def _finding() -> RedlineFinding:
    return RedlineFinding(
        risk_classification=RiskClassification.YELLOW_FLAG,
        no_legal_basis=True,
        citations=(),
        rationale="Klausa tidak mengatur batas waktu.",
    )


def test_amendment_prompt_and_instructions_are_english_for_english_clause() -> None:
    prompt = _amendment_prompt(EN_CLAUSE, _finding())
    assert prompt.startswith("RISK CLASSIFICATION:")
    assert "ORIGINAL CLAUSE (English):" in prompt
    assert "(no specific verified legal basis)" in prompt
    assert _amendment_prompt(ID_CLAUSE, _finding()).startswith("KLASIFIKASI RISIKO:")

    seen: list[str] = []

    class _Client:
        def complete(self, system, user, *, operation, zdr_payload):  # noqa: ANN001, ANN201
            seen.append(system)
            return json.dumps({"proposed_text": "x"})

    provider = _LlmAmendmentProvider()
    provider._client = lambda: _Client()  # type: ignore[method-assign]
    provider.propose_amendment(EN_CLAUSE, _finding())
    provider.propose_amendment(ID_CLAUSE, _finding())
    assert seen == [_AMENDMENT_INSTRUCTIONS_EN, _AMENDMENT_INSTRUCTIONS]
