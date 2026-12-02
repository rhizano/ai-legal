"""Tests for the Redline Generator — ``generateRedline`` (Task 17.1).

Covers ``app.services.redline_generator``: the pure-Python assembly layer
(:func:`generate_redline`) driven through a controlled :class:`AmendmentProvider`,
plus the deterministic provider, the deployment-mode provider getter, and the
result adapters.

Requirements under test
-----------------------
- **Kebutuhan 15.1** — a ``Red_Flag`` Clause gets a Redline.
- **Kebutuhan 15.2** — a ``Yellow_Flag`` Clause gets a Redline; the original
  phrasing is preserved without change.
- **Kebutuhan 15.3** — the complete original and the complete proposed amendment
  are presented side-by-side, original unchanged.
- **Kebutuhan 15.4** — a grounded Redline attaches the supporting Citations.
- **Kebutuhan 15.5** — an ungrounded Redline is marked no-legal-basis and
  carries no Citation.

Environment note
----------------
These tests do not use a live LLM / network. The amendment step is abstracted
behind a fake / deterministic :class:`AmendmentProvider`, so the Red/Yellow gate,
original preservation, citation attachment and no-legal-basis logic runs entirely
offline.
"""

from __future__ import annotations

import uuid

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from app.config import Settings
from app.models.enums import (
    CitationSourceType,
    CitationStatusFlag,
    RedlineDecision,
    RiskClassification,
)
from app.services.citation_guardrails import (
    NO_LEGAL_BASIS_NOTE,
    EnforcedCitation,
)
from app.services.redline_generator import (
    DeterministicAmendmentProvider,
    GeneratedRedline,
    RedlineFinding,
    RedlineGenerationError,
    VertexAIAmendmentProvider,
    finding_from_results,
    generate_redline,
    get_amendment_provider,
    redline_model_kwargs,
)

# ---------------------------------------------------------------------------
# Helpers / test doubles
# ---------------------------------------------------------------------------


def _citation(
    *,
    pasal: str = "Pasal 5",
    ayat: str | None = "(1)",
    status_flag: CitationStatusFlag | None = None,
) -> EnforcedCitation:
    """Build an :class:`EnforcedCitation` with a stable identity."""
    return EnforcedCitation(
        source_record_type=CitationSourceType.REGULATION_DOCUMENT,
        source_record_id=uuid.uuid4(),
        jenis_peraturan="UU",
        nomor="13",
        tahun=2003,
        pasal=pasal,
        ayat=ayat,
        status_flag=status_flag,
    )


class StubAmender:
    """An :class:`AmendmentProvider` returning a preset amendment text."""

    def __init__(self, proposed: str = "usulan amendemen") -> None:
        self._proposed = proposed
        self.calls: list[tuple[str, RiskClassification]] = []

    def propose_amendment(
        self, original_text: str, finding: RedlineFinding
    ) -> str:
        self.calls.append((original_text, finding.risk_classification))
        return self._proposed


# ===========================================================================
# Kebutuhan 15.1 / 15.2 — Red/Yellow get a Redline; Green does not
# ===========================================================================


def test_red_flag_clause_generates_a_redline() -> None:
    finding = RedlineFinding(
        risk_classification=RiskClassification.RED_FLAG,
        citations=(_citation(),),
    )
    redline = generate_redline("klausa merah", finding, provider=StubAmender())

    assert redline is not None
    assert redline.proposed_text == "usulan amendemen"


def test_yellow_flag_clause_generates_a_redline() -> None:
    finding = RedlineFinding(
        risk_classification=RiskClassification.YELLOW_FLAG,
        citations=(_citation(),),
    )
    redline = generate_redline("klausa kuning", finding, provider=StubAmender())

    assert redline is not None


def test_green_flag_clause_generates_no_redline() -> None:
    finding = RedlineFinding(risk_classification=RiskClassification.GREEN_FLAG)
    amender = StubAmender()
    redline = generate_redline("klausa hijau", finding, provider=amender)

    assert redline is None
    # The amendment provider must not even be consulted for a Green clause.
    assert amender.calls == []


# ===========================================================================
# Kebutuhan 15.2 / 15.3 — original phrasing preserved byte-for-byte
# ===========================================================================


def test_original_text_is_preserved_byte_for_byte() -> None:
    original = "  Pasal 1. Para pihak SETUJU\tbahwa...\n(dengan spasi & tab)  "
    finding = RedlineFinding(
        risk_classification=RiskClassification.RED_FLAG,
        citations=(_citation(),),
    )
    redline = generate_redline(original, finding, provider=StubAmender())

    assert redline is not None
    # Identical, including leading/trailing whitespace, tabs and newlines.
    assert redline.original_text == original
    # The proposed amendment is distinct from the original (side-by-side).
    assert redline.proposed_text != redline.original_text


def test_clause_object_text_attribute_is_used_and_preserved() -> None:
    class _ClauseLike:
        text = "Klausa objek lengkap."

    finding = RedlineFinding(
        risk_classification=RiskClassification.YELLOW_FLAG,
    )
    amender = StubAmender()
    redline = generate_redline(_ClauseLike(), finding, provider=amender)

    assert redline is not None
    assert redline.original_text == "Klausa objek lengkap."
    assert amender.calls == [
        ("Klausa objek lengkap.", RiskClassification.YELLOW_FLAG)
    ]


def test_rejects_non_text_clause() -> None:
    finding = RedlineFinding(risk_classification=RiskClassification.RED_FLAG)
    with pytest.raises(TypeError):
        generate_redline(object(), finding, provider=StubAmender())


# ===========================================================================
# Kebutuhan 15.4 — grounded Redline attaches supporting Citations
# ===========================================================================


def test_grounded_redline_attaches_supporting_citations() -> None:
    citations = (_citation(pasal="Pasal 5"), _citation(pasal="Pasal 7"))
    finding = RedlineFinding(
        risk_classification=RiskClassification.RED_FLAG,
        citations=citations,
        no_legal_basis=False,
    )
    redline = generate_redline("klausa", finding, provider=StubAmender())

    assert redline is not None
    assert redline.no_legal_basis is False
    assert redline.citations == citations
    assert redline.note == ""


def test_grounded_redline_preserves_citation_status_flag() -> None:
    citation = _citation(status_flag=CitationStatusFlag.DIUBAH)
    finding = RedlineFinding(
        risk_classification=RiskClassification.YELLOW_FLAG,
        citations=(citation,),
    )
    redline = generate_redline("klausa", finding, provider=StubAmender())

    assert redline is not None
    assert redline.citations[0].status_flag is CitationStatusFlag.DIUBAH


# ===========================================================================
# Kebutuhan 15.5 — no legal basis → marked, no Citation
# ===========================================================================


def test_no_legal_basis_redline_has_note_and_no_citations() -> None:
    finding = RedlineFinding(
        risk_classification=RiskClassification.RED_FLAG,
        no_legal_basis=True,
    )
    redline = generate_redline("klausa", finding, provider=StubAmender())

    assert redline is not None
    assert redline.no_legal_basis is True
    assert redline.citations == ()
    assert redline.note == NO_LEGAL_BASIS_NOTE


def test_no_legal_basis_drops_any_stray_citations() -> None:
    # Even if a no-legal-basis finding somehow still carried citations, the
    # Redline must carry none (Kebutuhan 15.5).
    finding = RedlineFinding(
        risk_classification=RiskClassification.RED_FLAG,
        citations=(_citation(),),
        no_legal_basis=True,
    )
    redline = generate_redline("klausa", finding, provider=StubAmender())

    assert redline is not None
    assert redline.citations == ()


# ===========================================================================
# Redline shape: decision defaults to none (Kebutuhan 18.3 set later by User)
# ===========================================================================


def test_generated_redline_decision_defaults_to_none() -> None:
    finding = RedlineFinding(risk_classification=RiskClassification.RED_FLAG)
    redline = generate_redline("klausa", finding, provider=StubAmender())

    assert redline is not None
    assert redline.decision is RedlineDecision.NONE


def test_generate_redline_result_type() -> None:
    finding = RedlineFinding(risk_classification=RiskClassification.YELLOW_FLAG)
    redline = generate_redline("klausa", finding, provider=StubAmender())
    assert isinstance(redline, GeneratedRedline)


# ===========================================================================
# Property: Red/Yellow always produce a Redline with the original unchanged
# ===========================================================================

_REDLINE_RISKS = st.sampled_from(
    [RiskClassification.RED_FLAG, RiskClassification.YELLOW_FLAG]
)


@settings(max_examples=200, deadline=None)
@given(
    original=st.text(min_size=1).filter(lambda s: s.strip() != ""),
    risk=_REDLINE_RISKS,
    grounded=st.booleans(),
)
def test_redline_preserves_original_for_red_yellow(
    original: str, risk: RiskClassification, grounded: bool
) -> None:
    """Property 8 (design): Red/Yellow Redline preserves the original phrasing.

    # Feature: legal-document-review, Property 8: Redline untuk Red/Yellow
    # mempertahankan frasa asli tanpa perubahan

    **Validates: Requirements 15.1, 15.2, 15.3**
    """
    citations = (_citation(),) if grounded else ()
    finding = RedlineFinding(
        risk_classification=risk,
        citations=citations,
        no_legal_basis=not grounded,
    )
    redline = generate_redline(original, finding, provider=StubAmender())

    # A Redline is always generated for Red/Yellow (Kebutuhan 15.1, 15.2).
    assert redline is not None
    # The original phrasing is identical to the source (Kebutuhan 15.2, 15.3).
    assert redline.original_text == original
    # Grounding dictates citations (Kebutuhan 15.4 / 15.5).
    if grounded:
        assert redline.no_legal_basis is False
        assert redline.citations == citations
    else:
        assert redline.no_legal_basis is True
        assert redline.citations == ()


# ===========================================================================
# Deterministic amendment provider (offline)
# ===========================================================================


def test_deterministic_provider_is_reproducible() -> None:
    provider = DeterministicAmendmentProvider()
    finding = RedlineFinding(risk_classification=RiskClassification.RED_FLAG)

    first = provider.propose_amendment("klausa stabil", finding)
    second = provider.propose_amendment("klausa stabil", finding)

    assert first == second


def test_deterministic_provider_never_returns_the_original() -> None:
    provider = DeterministicAmendmentProvider()
    finding = RedlineFinding(risk_classification=RiskClassification.YELLOW_FLAG)
    original = "klausa asli yang tidak boleh berubah"

    proposed = provider.propose_amendment(original, finding)

    assert proposed != original
    assert original not in proposed


def test_deterministic_provider_empty_clause_raises() -> None:
    provider = DeterministicAmendmentProvider()
    finding = RedlineFinding(risk_classification=RiskClassification.RED_FLAG)
    with pytest.raises(RedlineGenerationError):
        provider.propose_amendment("   ", finding)


def test_generate_redline_end_to_end_with_deterministic_provider() -> None:
    provider = DeterministicAmendmentProvider()
    finding = RedlineFinding(
        risk_classification=RiskClassification.RED_FLAG,
        citations=(_citation(),),
    )
    redline = generate_redline("Klausa lengkap.", finding, provider=provider)

    assert redline is not None
    assert redline.original_text == "Klausa lengkap."
    assert redline.proposed_text  # non-empty
    assert redline.proposed_text != redline.original_text


# ===========================================================================
# Provider getter (LLM_PROVIDER)
# ===========================================================================


def test_get_provider_defaults_to_vertex() -> None:
    assert isinstance(get_amendment_provider(Settings()), VertexAIAmendmentProvider)



def test_unconfigured_vertex_provider_fails_without_network() -> None:
    from app.config import LLMSettings

    settings_ = Settings(llm=LLMSettings(cloud_project=None, zero_data_retention_confirmed=True))
    finding = RedlineFinding(risk_classification=RiskClassification.RED_FLAG)
    with pytest.raises(RedlineGenerationError):
        VertexAIAmendmentProvider(settings_).propose_amendment("klausa", finding)


# ===========================================================================
# Adapters: finding_from_results & redline_model_kwargs
# ===========================================================================


class _Classification:
    def __init__(
        self,
        risk: RiskClassification,
        *,
        no_legal_basis: bool = False,
        rationale: str | None = None,
    ) -> None:
        self.risk_classification = risk
        self.no_legal_basis = no_legal_basis
        self.rationale = rationale


class _Enforcement:
    def __init__(
        self,
        citations: tuple[EnforcedCitation, ...],
        *,
        no_legal_basis: bool,
    ) -> None:
        self.citations = list(citations)
        self.no_legal_basis = no_legal_basis


def test_finding_from_results_uses_enforcement_grounding() -> None:
    citation = _citation()
    classification = _Classification(
        RiskClassification.RED_FLAG, rationale="konflik"
    )
    enforcement = _Enforcement((citation,), no_legal_basis=False)

    finding = finding_from_results(classification, enforcement)

    assert finding.risk_classification is RiskClassification.RED_FLAG
    assert finding.citations == (citation,)
    assert finding.no_legal_basis is False
    assert finding.rationale == "konflik"


def test_finding_from_results_enforcement_no_legal_basis() -> None:
    classification = _Classification(RiskClassification.YELLOW_FLAG)
    enforcement = _Enforcement((), no_legal_basis=True)

    finding = finding_from_results(classification, enforcement)

    assert finding.no_legal_basis is True
    assert finding.citations == ()


def test_finding_from_results_falls_back_to_classification() -> None:
    classification = _Classification(
        RiskClassification.YELLOW_FLAG, no_legal_basis=True
    )
    finding = finding_from_results(classification, None)

    assert finding.no_legal_basis is True
    assert finding.citations == ()


def test_redline_model_kwargs_maps_columns() -> None:
    finding = RedlineFinding(
        risk_classification=RiskClassification.RED_FLAG,
        citations=(_citation(),),
    )
    redline = generate_redline(
        "Klausa untuk disimpan.", finding, provider=StubAmender("proposed")
    )
    assert redline is not None

    kwargs = redline_model_kwargs(redline)

    assert kwargs == {
        "original_text": "Klausa untuk disimpan.",
        "proposed_text": "proposed",
        "no_legal_basis": False,
        "decision": RedlineDecision.NONE.value,
    }
