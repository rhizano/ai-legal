"""Tests for Risk Classification — exactly one Risk_Classification (Task 16.1).

Covers ``app.services.risk_classification``: the pure-Python precedence layer
(:func:`classify`) driven through a controlled :class:`RiskJudgmentProvider`,
plus the deterministic provider and the deployment-mode provider getter.

Requirements under test
-----------------------
- **Kebutuhan 13.1** — exactly one Risk_Classification from
  ``{Red_Flag, Yellow_Flag, Green_Flag}`` per evaluated Clause.
- **Kebutuhan 13.2** — conflict with a mandatory provision → ``Red_Flag`` with
  the exact conflicting provision reference.
- **Kebutuhan 13.3** — ambiguous / incomplete / non-standard → ``Yellow_Flag``.
- **Kebutuhan 13.4** — compliant with the retrieved regulation → ``Green_Flag``.
- **Kebutuhan 13.5** — no relevant regulation retrieved → NOT ``Green_Flag``;
  flagged ``no_legal_basis``.
- **Kebutuhan 13.6** — both Red and Yellow conditions hold → ``Red_Flag`` wins.

Environment note
----------------
These tests do not use a live LLM / network. The judgement step is abstracted
behind a fake / deterministic :class:`RiskJudgmentProvider`, so the precedence
and no-legal-basis logic runs entirely offline.
"""

from __future__ import annotations

import uuid

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from app.config import LLMSettings, Settings
from app.models.enums import IndexSourceType, RiskClassification
from app.services.reranking import RankedCandidate
from app.services.retrieval import Candidate
from app.services.risk_classification import (
    ClassificationResult,
    DeterministicRiskJudgmentProvider,
    ProvisionReference,
    RiskClassificationError,
    RiskJudgment,
    VertexAIRiskJudgmentProvider,
    classify,
    get_risk_judgment_provider,
)

# ---------------------------------------------------------------------------
# Helpers / test doubles
# ---------------------------------------------------------------------------


def _ranked(
    *,
    text: str = "chunk text",
    pasal: str = "Pasal 5",
    ayat: str | None = "(1)",
    chunk_id: uuid.UUID | None = None,
    rerank_score: float = 1.0,
) -> RankedCandidate:
    """Build a :class:`RankedCandidate` with a stable identity."""
    candidate = Candidate(
        chunk_id=chunk_id or uuid.uuid4(),
        source_type=IndexSourceType.REGULATION_DOCUMENT,
        source_id=uuid.uuid4(),
        pasal=pasal,
        ayat=ayat,
        text=text,
        dense_score=0.0,
        sparse_score=0.0,
        combined_score=0.5,
    )
    return RankedCandidate(candidate=candidate, rerank_score=rerank_score)


class StubJudge:
    """A :class:`RiskJudgmentProvider` returning a preset judgement."""

    def __init__(self, judgment: RiskJudgment) -> None:
        self._judgment = judgment
        self.calls: list[tuple[str, int]] = []

    def judge(self, clause_text: str, evidence: list[RankedCandidate]) -> RiskJudgment:
        self.calls.append((clause_text, len(evidence)))
        return self._judgment


_PROVISION = ProvisionReference(
    jenis_peraturan="UU", nomor="13", tahun=2003, pasal="Pasal 5", ayat="(1)"
)


# ===========================================================================
# Kebutuhan 13.5 — no relevant regulation → not Green, no legal basis
# ===========================================================================


def test_no_evidence_is_not_green_and_flags_no_legal_basis() -> None:
    # The provider must not even be consulted: there is nothing to ground on.
    judge = StubJudge(RiskJudgment())  # would say "compliant" if called
    result = classify("klausa apa pun", [], provider=judge)

    assert result.risk_classification is not RiskClassification.GREEN_FLAG
    assert result.risk_classification is RiskClassification.YELLOW_FLAG
    assert result.no_legal_basis is True
    assert result.conflicting_provision is None
    assert judge.calls == []  # provider never consulted without evidence


# ===========================================================================
# Kebutuhan 13.2 — conflict with mandatory provision → Red + exact citation
# ===========================================================================


def test_conflict_with_mandatory_provision_is_red_flag_with_provision() -> None:
    judge = StubJudge(
        RiskJudgment(conflicts_mandatory=True, conflicting_provision=_PROVISION)
    )
    result = classify("klausa melanggar", [_ranked()], provider=judge)

    assert result.risk_classification is RiskClassification.RED_FLAG
    assert result.no_legal_basis is False
    assert result.conflicting_provision == _PROVISION


# ===========================================================================
# Kebutuhan 13.3 — ambiguous / incomplete / non-standard → Yellow
# ===========================================================================


def test_ambiguous_or_nonstandard_is_yellow_flag() -> None:
    judge = StubJudge(RiskJudgment(ambiguous_or_nonstandard=True))
    result = classify("klausa ambigu", [_ranked()], provider=judge)

    assert result.risk_classification is RiskClassification.YELLOW_FLAG
    assert result.no_legal_basis is False
    assert result.conflicting_provision is None


# ===========================================================================
# Kebutuhan 13.4 — compliant with retrieved regulation → Green
# ===========================================================================


def test_compliant_clause_is_green_flag() -> None:
    judge = StubJudge(RiskJudgment())  # neither condition holds
    result = classify("klausa patuh", [_ranked()], provider=judge)

    assert result.risk_classification is RiskClassification.GREEN_FLAG
    assert result.no_legal_basis is False


# ===========================================================================
# Kebutuhan 13.6 — both conditions hold → Red_Flag precedence
# ===========================================================================


def test_red_and_yellow_both_hold_resolves_to_red_flag() -> None:
    judge = StubJudge(
        RiskJudgment(
            conflicts_mandatory=True,
            conflicting_provision=_PROVISION,
            ambiguous_or_nonstandard=True,  # Yellow condition ALSO holds
        )
    )
    result = classify("klausa melanggar & ambigu", [_ranked()], provider=judge)

    assert result.risk_classification is RiskClassification.RED_FLAG
    assert result.conflicting_provision == _PROVISION


# ===========================================================================
# Kebutuhan 13.1 — always exactly one of the three (property)
# ===========================================================================

_RISK_VALUES = frozenset(
    {
        RiskClassification.RED_FLAG,
        RiskClassification.YELLOW_FLAG,
        RiskClassification.GREEN_FLAG,
    }
)


@settings(max_examples=200, deadline=None)
@given(
    conflicts=st.booleans(),
    ambiguous=st.booleans(),
    has_evidence=st.booleans(),
)
def test_classify_always_returns_exactly_one_known_classification(
    conflicts: bool, ambiguous: bool, has_evidence: bool
) -> None:
    """Property 3 (design): exactly one Risk_Classification with Red precedence.

    # Feature: legal-document-review, Property 3: Setiap Clause mendapat tepat
    # satu Risk_Classification dengan precedence Red_Flag

    **Validates: Requirements 13.1, 13.6**
    """
    provision = _PROVISION if conflicts else None
    judge = StubJudge(
        RiskJudgment(
            conflicts_mandatory=conflicts,
            conflicting_provision=provision,
            ambiguous_or_nonstandard=ambiguous,
        )
    )
    evidence = [_ranked()] if has_evidence else []

    result = classify("klausa", evidence, provider=judge)

    # Exactly one known classification (Kebutuhan 13.1).
    assert result.risk_classification in _RISK_VALUES

    if not has_evidence:
        # No legal basis → never Green (Kebutuhan 13.5).
        assert result.no_legal_basis is True
        assert result.risk_classification is not RiskClassification.GREEN_FLAG
    elif conflicts:
        # Red wins even when Yellow also holds (Kebutuhan 13.6, 13.2).
        assert result.risk_classification is RiskClassification.RED_FLAG
    elif ambiguous:
        assert result.risk_classification is RiskClassification.YELLOW_FLAG
    else:
        assert result.risk_classification is RiskClassification.GREEN_FLAG


# ===========================================================================
# Deterministic provider & precedence end-to-end (offline)
# ===========================================================================


def test_deterministic_provider_is_reproducible() -> None:
    provider = DeterministicRiskJudgmentProvider()
    evidence = [_ranked(chunk_id=uuid.UUID(int=7))]

    first = provider.judge("klausa stabil", evidence)
    second = provider.judge("klausa stabil", evidence)

    assert first == second


def test_deterministic_provider_reaches_all_three_classifications() -> None:
    """Driving many clauses through classify() must reach Red, Yellow and Green."""
    provider = DeterministicRiskJudgmentProvider()
    seen: set[RiskClassification] = set()
    for i in range(60):
        evidence = [_ranked(chunk_id=uuid.UUID(int=i))]
        result = classify(f"klausa {i}", evidence, provider=provider)
        seen.add(result.risk_classification)

    assert seen == _RISK_VALUES


def test_deterministic_provider_empty_clause_raises() -> None:
    provider = DeterministicRiskJudgmentProvider()
    with pytest.raises(RiskClassificationError):
        provider.judge("   ", [_ranked()])


def test_deterministic_provider_requires_evidence() -> None:
    provider = DeterministicRiskJudgmentProvider()
    with pytest.raises(RiskClassificationError):
        provider.judge("klausa", [])


# ===========================================================================
# classify input handling
# ===========================================================================


def test_classify_accepts_object_with_text_attribute() -> None:
    class _ClauseLike:
        text = "klausa objek"

    judge = StubJudge(RiskJudgment(ambiguous_or_nonstandard=True))
    result = classify(_ClauseLike(), [_ranked()], provider=judge)

    assert result.risk_classification is RiskClassification.YELLOW_FLAG
    # The provider saw the object's text.
    assert judge.calls == [("klausa objek", 1)]


def test_classify_rejects_non_text_clause() -> None:
    with pytest.raises(TypeError):
        classify(object(), [_ranked()], provider=StubJudge(RiskJudgment()))


def test_classify_result_type() -> None:
    result = classify("klausa", [], provider=StubJudge(RiskJudgment()))
    assert isinstance(result, ClassificationResult)


# ===========================================================================
# Provider getter (LLM_PROVIDER)
# ===========================================================================


def test_get_provider_defaults_to_vertex() -> None:
    assert isinstance(get_risk_judgment_provider(Settings()), VertexAIRiskJudgmentProvider)



def test_unconfigured_vertex_provider_fails_without_network() -> None:
    # No GCP project configured -> fails before any request is built.
    settings = Settings(llm=LLMSettings(cloud_project=None, zero_data_retention_confirmed=True))
    with pytest.raises(RiskClassificationError):
        VertexAIRiskJudgmentProvider(settings).judge("klausa", [_ranked()])


def test_vertex_provider_blocked_without_zdr() -> None:
    from app.services.llm_connector import ZDRTransmissionBlockedError

    settings = Settings(llm=LLMSettings(cloud_project="p", zero_data_retention_confirmed=False))
    with pytest.raises(ZDRTransmissionBlockedError):
        VertexAIRiskJudgmentProvider(settings).judge("klausa", [_ranked()])
