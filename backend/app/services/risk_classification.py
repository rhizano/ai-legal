"""Risk Classification — exactly one Risk_Classification per Clause (Task 16.1).

Implements the *classification* half of the **Risk Classification &
Citation/Grounding Guardrails** component (design.md §8): assign **exactly one**
:class:`~app.models.enums.RiskClassification` to a Clause from
``{Red_Flag, Yellow_Flag, Green_Flag}`` given the reranked evidence produced by
the Reranking_Engine.

Scope (Task 16.1 only)
----------------------
This module is responsible for the **risk decision only** — the rule-based
precedence over an LLM judgement. It deliberately does **not** resolve or
anti-hallucination-check Citations against the Knowledge_Base; that grounding
guardrail (``enforceCitations``) is the separate Task 16.2. So the Red_Flag
result carries the *reference as judged* (``conflicting_provision``) without
asserting that record exists — Task 16.2 resolves/suppresses it.

Requirements covered
--------------------
- **Kebutuhan 13.1** — a Clause that has been evaluated is given **exactly one**
  Risk_Classification from ``{Red_Flag, Yellow_Flag, Green_Flag}``.
  :func:`classify` always returns one of the three.
- **Kebutuhan 13.2** — a Clause that conflicts with a *mandatory* provision of a
  retrieved Regulation_Document → ``Red_Flag`` with the exact conflicting
  provision reference attached (the Citation itself is resolved in Task 16.2).
- **Kebutuhan 13.3** — a Clause that does not conflict with a mandatory provision
  but is incomplete relative to its category, deviates from standard practice,
  or admits contradictory interpretation → ``Yellow_Flag``.
- **Kebutuhan 13.4** — a Clause that meets neither the Red_Flag nor the
  Yellow_Flag condition *and* is compliant with the relevant retrieved
  regulation → ``Green_Flag``.
- **Kebutuhan 13.5** — when no relevant Regulation_Document was retrieved for the
  Clause, the result is **not** ``Green_Flag`` on a compliance basis; the result
  is flagged ``no_legal_basis`` ("tidak ada dasar hukum") and parked at
  ``Yellow_Flag`` (needs attention, never silently cleared).
- **Kebutuhan 13.6** — when both the Red_Flag and Yellow_Flag conditions hold,
  ``Red_Flag`` wins (precedence).

Precedence (the key logic)
--------------------------
The decision is a strict, deterministic precedence over the LLM judgement so the
"both conditions → Red_Flag" rule (13.6) is guaranteed structurally rather than
left to the model:

1. **No relevant evidence** → ``Yellow_Flag`` + ``no_legal_basis=True`` (13.5).
   A Clause with nothing to ground against is never cleared (``Green_Flag``) and
   never asserted as conflicting (``Red_Flag``); it is surfaced as needing a
   closer look with no legal basis.
2. **Conflict with a mandatory provision** → ``Red_Flag`` (13.2). Checked
   *before* the Yellow condition, so if both hold Red wins (13.6).
3. **Ambiguous / incomplete / non-standard** → ``Yellow_Flag`` (13.3).
4. **Otherwise (compliant)** → ``Green_Flag`` (13.4).

Provider abstraction & testability
-----------------------------------
Deciding *whether* a clause conflicts with a mandatory provision, or is
ambiguous/non-standard, is a semantic judgement made by the cloud LLM (Gemini
on Vertex AI, under ZDR — design.md §8 / Tech Stack). To keep
the **precedence logic** unit-testable without a live model or the network,
that judgement step is hidden behind the :class:`RiskJudgmentProvider` protocol
(``judge``). The production implementation
(:class:`VertexAIRiskJudgmentProvider`) calls the real model; tests and offline runs use
:class:`DeterministicRiskJudgmentProvider`, which never touches the network and
returns a reproducible judgement from the clause + evidence. All of the
precedence (no-basis → Red → Yellow → Green) happens in pure Python in
:func:`classify`, so it runs offline.

This mirrors the provider pattern in :mod:`app.services.embeddings` and
:mod:`app.services.reranking`.
"""

from __future__ import annotations

import hashlib
import struct
import time
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from app.config import Settings, get_settings
from app.models.enums import RiskClassification
from app.services.language import LANG_EN, clause_language
from app.services.logging_utils import log_llm_call, get_or_create_request_id
from app.services.reranking import RankedCandidate


class RiskClassificationError(RuntimeError):
    """Raised when a risk-judgement provider fails to judge a clause."""


#: Literal prefix of ``analysis_engine.CONTEXT_MARKER`` (mirrored here to avoid
#: an import cycle). Text after it is background context, never judged.
CONTEXT_MARKER_PREFIX = "=== KONTEKS KONTRAK"
_PREAMBLE_MAX_CHARS = 200

#: Issue attached when a Clause is parked at Yellow_Flag only because no
#: verified legal basis was found (Green requires a citation it complies with).
UNVERIFIED_BASIS_ISSUE = (
    "[Material] Tidak ditemukan dasar hukum yang dapat diverifikasi untuk klausa "
    "ini; klausa tidak dapat dinyatakan sesuai (Green_Flag) dan perlu ditinjau "
    "ulang secara manual."
)


#: English counterpart of :data:`UNVERIFIED_BASIS_ISSUE` for an English clause.
UNVERIFIED_BASIS_ISSUE_EN = (
    "[Material] No verifiable legal basis was found for this clause; it cannot "
    "be marked compliant (Green_Flag) and needs manual review."
)

#: Every language variant, for checks such as "already added".
UNVERIFIED_BASIS_ISSUES = frozenset({UNVERIFIED_BASIS_ISSUE, UNVERIFIED_BASIS_ISSUE_EN})


def unverified_basis_issue(clause_text: str | None) -> str:
    """The no-verified-basis issue in the language of ``clause_text``."""
    if clause_language(clause_text) == LANG_EN:
        return UNVERIFIED_BASIS_ISSUE_EN
    return UNVERIFIED_BASIS_ISSUE


def looks_like_preamble(clause_text: str) -> bool:
    """Heuristic: is the judged part a short title/opening block?

    Only true when a contract-outline marker is present (so the text really
    carries outline context) and the clause part before it is short and does
    not look like a numbered Pasal body. Conservative and text-only.
    """
    if CONTEXT_MARKER_PREFIX not in clause_text:
        return False
    own = clause_text.split(CONTEXT_MARKER_PREFIX, 1)[0].strip()
    if not own or len(own) > _PREAMBLE_MAX_CHARS:
        return False
    return "pasal" not in own.lower() and "." not in own


@dataclass(frozen=True, slots=True)
class ProvisionReference:
    """A reference to the specific regulation provision a clause conflicts with.

    Produced by the judgement step for a Red_Flag (Kebutuhan 13.2) to name the
    exact provision violated. This is the reference *as judged* — it is **not**
    yet resolved against the Knowledge_Base; that anti-hallucination resolution
    (and suppression of unresolved references) is Task 16.2
    (``enforceCitations``). Fields mirror the exact-citation shape required by
    Kebutuhan 14.1 (jenis + nomor + tahun + Pasal, Ayat when stated) so Task 16.2
    can resolve the pair directly.

    ``chunk_ref`` points back at the reranked evidence chunk the judgement was
    grounded on, for traceability.
    """

    jenis_peraturan: str
    nomor: str
    tahun: int
    pasal: str
    ayat: str | None = None
    chunk_ref: str | None = None


@dataclass(frozen=True, slots=True)
class RiskJudgment:
    """The LLM's semantic judgement of a clause against its reranked evidence.

    A transport-neutral verdict the :class:`RiskJudgmentProvider` returns; the
    rule-based precedence in :func:`classify` turns it into the final
    Risk_Classification. The provider judges only the *conditions*; it does not
    decide precedence (that is 13.6, enforced in Python).

    - ``conflicts_mandatory`` — the clause conflicts with a mandatory provision
      of a retrieved regulation (the Red_Flag condition, Kebutuhan 13.2).
    - ``conflicting_provision`` — when ``conflicts_mandatory``, the exact
      provision reference (Kebutuhan 13.2); otherwise ``None``.
    - ``ambiguous_or_nonstandard`` — the clause is incomplete relative to its
      category, deviates from standard practice, or admits contradictory
      interpretation (the Yellow_Flag condition, Kebutuhan 13.3).
    - ``rationale`` — a short, human-readable justification (optional).
    """

    conflicts_mandatory: bool = False
    conflicting_provision: ProvisionReference | None = None
    ambiguous_or_nonstandard: bool = False
    rationale: str | None = None
    #: Provisions from the evidence the judgement relied on (any flag). They are
    #: candidate Citations only; the guardrail resolves them (Kebutuhan 14.1, 14.3).
    supporting_provisions: tuple[ProvisionReference, ...] = ()
    #: Concrete material issues + suggestions found in the clause (Indonesian).
    issues: tuple[str, ...] = ()
    #: Whether any retrieved evidence actually applies to the clause. ``None``
    #: means the provider did not say (treated as relevant, the old behaviour).
    has_relevant_evidence: bool | None = None


@dataclass(frozen=True, slots=True)
class ClassificationResult:
    """The outcome of classifying one Clause (design.md §8 — ``classify``).

    Carries the single Risk_Classification (Kebutuhan 13.1) plus the signals the
    Analysis_Engine needs to overwrite the provisional Finding recorded by the
    orchestration stage:

    - ``risk_classification`` — exactly one of
      ``{Red_Flag, Yellow_Flag, Green_Flag}``.
    - ``no_legal_basis`` — ``True`` when no relevant regulation was retrieved
      (Kebutuhan 13.5); such a result is never ``Green_Flag`` on a compliance
      basis.
    - ``conflicting_provision`` — for a ``Red_Flag``, the exact provision the
      clause conflicts with (Kebutuhan 13.2), *as judged*; Citation resolution /
      suppression is Task 16.2. ``None`` for Yellow/Green.
    - ``rationale`` — a short, human-readable justification (optional).
    """

    risk_classification: RiskClassification
    no_legal_basis: bool = False
    conflicting_provision: ProvisionReference | None = None
    rationale: str | None = None
    #: Grounding provisions as judged (see :attr:`RiskJudgment.supporting_provisions`).
    supporting_provisions: tuple[ProvisionReference, ...] = ()
    #: Material issues + suggestions from the judgement (see :attr:`RiskJudgment.issues`).
    issues: tuple[str, ...] = ()


@runtime_checkable
class RiskJudgmentProvider(Protocol):
    """Judges a clause against its reranked evidence (the LLM step of §8).

    Implementations return a :class:`RiskJudgment` capturing *whether* the
    Red_Flag (conflict with a mandatory provision) and/or Yellow_Flag
    (ambiguous / incomplete / non-standard) conditions hold. They do **not**
    decide precedence or the final label — :func:`classify` applies the
    rule-based precedence (Kebutuhan 13.6). A provider raises (typically
    :class:`RiskClassificationError`) when it cannot judge a clause;
    :func:`classify` lets that surface to the caller.
    """

    def judge(
        self, clause_text: str, evidence: list[RankedCandidate]
    ) -> RiskJudgment:
        """Return the semantic judgement of ``clause_text`` against ``evidence``.

        ``evidence`` is guaranteed non-empty (the no-basis case is handled by
        :func:`classify` before the provider is consulted).
        """
        ...


# ---------------------------------------------------------------------------
# Deterministic, offline provider (tests / no-network environments)
# ---------------------------------------------------------------------------


class DeterministicRiskJudgmentProvider:
    """A deterministic, hashing-based risk-judgement provider.

    Produces a reproducible :class:`RiskJudgment` from the bytes of the clause
    text and the top evidence chunk, with **no** network access. The same input
    always yields the same judgement, so tests can assert on exact classification
    outcomes, and the three outcomes (conflict / ambiguous / clean) are all
    reachable by choosing inputs.

    This is deliberately *not* a semantically meaningful judge — it exists so the
    precedence pipeline (no-basis → Red → Yellow → Green) can be exercised end to
    end offline and in tests without a live LLM. It mirrors
    :class:`app.services.embeddings.DeterministicEmbeddingProvider` and
    :class:`app.services.reranking.DeterministicCrossEncoderProvider`.

    The judgement is derived from a hash bucket so that, across random inputs,
    roughly a third of clauses conflict, a third are ambiguous, and a third are
    clean — enough to drive every precedence branch deterministically. When a
    conflict is produced, a :class:`ProvisionReference` is synthesised from the
    top evidence chunk so the Red_Flag path carries a (deterministic) provision.

    An empty clause text raises :class:`RiskClassificationError` so a caller that
    somehow passes an empty clause surfaces it rather than judging nothing.
    """

    def judge(
        self, clause_text: str, evidence: list[RankedCandidate]
    ) -> RiskJudgment:
        if not clause_text or not clause_text.strip():
            raise RiskClassificationError("cannot judge an empty clause")
        if not evidence:
            # classify() never calls a provider without evidence; guard anyway so
            # the provider cannot fabricate a conflict out of nothing.
            raise RiskClassificationError("cannot judge a clause without evidence")

        if looks_like_preamble(clause_text):
            # Leakage guard: a title/opening block must not be judged on facts
            # that appear only in the contract outline.
            return RiskJudgment(
                rationale="deterministic: preamble judged on own content only"
            )

        top = evidence[0].candidate
        digest = hashlib.sha256(
            f"{clause_text}\x00{top.chunk_id}".encode()
        ).digest()
        (value,) = struct.unpack_from(">Q", digest, 0)
        bucket = value % 3

        if bucket == 0:
            provision = ProvisionReference(
                jenis_peraturan="UU",
                nomor="11",
                tahun=2008,
                pasal=top.pasal,
                ayat=top.ayat,
                chunk_ref=f"chunk:{top.chunk_id}",
            )
            return RiskJudgment(
                conflicts_mandatory=True,
                conflicting_provision=provision,
                # A conflict may *also* be ambiguous; set both to exercise the
                # Red-over-Yellow precedence (Kebutuhan 13.6) deterministically.
                ambiguous_or_nonstandard=True,
                rationale="deterministic: conflict with mandatory provision",
            )
        if bucket == 1:
            return RiskJudgment(
                ambiguous_or_nonstandard=True,
                rationale="deterministic: ambiguous / non-standard",
            )
        return RiskJudgment(rationale="deterministic: compliant")


# ---------------------------------------------------------------------------
# On-cloud / on-prem providers (network-backed; wired in a later task)
# ---------------------------------------------------------------------------


class VertexAIRiskJudgmentProvider:
    """On-cloud risk-judgement provider backed by Gemini on Vertex AI.

    Delegates to :class:`app.services.vertex_connector.VertexAIClient`, which
    uses the shared judge prompt and parser from
    :mod:`app.services.gemini_connector`. Per Kebutuhan 21, transmission is
    ZDR-gated inside the client.
    """

    def __init__(self, settings: Settings | None = None) -> None:
        self._settings = settings if settings is not None else get_settings()

    def judge(
        self, clause_text: str, evidence: list[RankedCandidate]
    ) -> RiskJudgment:
        # Imported lazily to avoid an import cycle (the connector imports
        # this module's types).
        from app.services.vertex_connector import VertexAIClient

        return VertexAIClient(self._settings).judge(clause_text, evidence)


def get_risk_judgment_provider(
    settings: Settings | None = None,
) -> RiskJudgmentProvider:
    """Return the risk-judgement provider (Vertex AI, the only LLM provider).

    Dependency getter used by :func:`classify`. Tests and offline runs pass an
    explicit provider to :func:`classify` or monkeypatch this function, so a
    real network call never happens in tests.
    """
    settings = settings if settings is not None else get_settings()
    return VertexAIRiskJudgmentProvider(settings)


def _clause_text(clause: object) -> str:
    """Extract the clause text from a Clause or a raw string.

    Accepts a :class:`~app.models.clause.Clause` (uses its ``text``) or a plain
    string, so classification can be driven both from the ORM and from
    tests/offline callers without importing the model here. Any object exposing
    a string ``text`` attribute works (duck-typed), keeping this module
    decoupled from the ORM — the same approach as
    :func:`app.services.reranking.rerank`.
    """
    if isinstance(clause, str):
        return clause
    text = getattr(clause, "text", None)
    if isinstance(text, str):
        return text
    raise TypeError(
        "clause must be a str or expose a string 'text' attribute (e.g. a Clause)"
    )


def classify(
    clause: object,
    reranked_evidence: list[RankedCandidate],
    *,
    provider: RiskJudgmentProvider | None = None,
) -> ClassificationResult:
    """Assign exactly one Risk_Classification to ``clause`` (Kebutuhan 13.1–13.6).

    Implements the Risk Classification interface ``classify(clause,
    rerankedEvidence) -> Risk_Classification`` (design.md §8). The decision is a
    strict, deterministic precedence over the LLM judgement so the "both
    conditions → Red_Flag" rule is structural, not left to the model:

    1. **No relevant evidence** (``reranked_evidence`` empty) → ``Yellow_Flag``
       with ``no_legal_basis=True`` (Kebutuhan 13.5). A Clause with no regulation
       to ground against is never cleared (``Green_Flag``) and never asserted as
       conflicting; the provider is not consulted.
    2. **Conflict with a mandatory provision** → ``Red_Flag`` carrying the exact
       conflicting provision reference (Kebutuhan 13.2). Evaluated *before* the
       Yellow condition so when both hold, Red wins (Kebutuhan 13.6).
    3. **Ambiguous / incomplete / non-standard** → ``Yellow_Flag``
       (Kebutuhan 13.3).
    4. **Otherwise** → ``Green_Flag`` — compliant with the retrieved regulation
       (Kebutuhan 13.4).

    The returned :class:`ClassificationResult` always has exactly one
    ``risk_classification`` (Kebutuhan 13.1). For a ``Red_Flag`` it carries the
    ``conflicting_provision`` *as judged*; resolving that reference against the
    Knowledge_Base and suppressing it if it does not exist is the separate Task
    16.2 (``enforceCitations``), so this function makes no Knowledge_Base lookup.

    ``provider`` defaults to the deployment-mode provider from
    :func:`get_risk_judgment_provider`; tests override it with the deterministic
    provider so no network/model is required.
    """
    clause_text = _clause_text(clause).strip()

    # 1. No relevant regulation retrieved → not Green on a compliance basis;
    #    indicate no legal basis (Kebutuhan 13.5). Do not consult the provider:
    #    there is nothing to ground a judgement on.
    if not reranked_evidence:
        return ClassificationResult(
            risk_classification=RiskClassification.YELLOW_FLAG,
            no_legal_basis=True,
            rationale=(
                "no legal basis: no relevant regulation was retrieved"
                if clause_language(clause_text) == LANG_EN
                else "tidak ada dasar hukum: tidak ada peraturan relevan yang di-retrieve"
            ),
        )

    # Capture or create request_id for logging
    try:
        request_id = get_or_create_request_id()
    except Exception:
        # If request_id creation fails, proceed without logging
        request_id = None

    judge = provider if provider is not None else get_risk_judgment_provider()
    
    # Extract provider name from class for logging
    provider_name = judge.__class__.__name__

    # Call judge with timing and logging
    judgment = None
    start_time = None
    try:
        start_time = time.time()
        
        # Create input summary for logging
        input_summary = {
            "clause_length": len(clause_text),
            "evidence_count": len(reranked_evidence),
            "top_evidence_chunk_id": reranked_evidence[0].candidate.chunk_id if reranked_evidence else None,
        }
        
        judgment = judge.judge(clause_text, reranked_evidence)
        
        # Calculate latency
        latency_ms = (time.time() - start_time) * 1000
        
        # Create result summary for logging
        result_summary = {
            "conflicts_mandatory": judgment.conflicts_mandatory,
            "ambiguous_or_nonstandard": judgment.ambiguous_or_nonstandard,
            "has_provision_ref": judgment.conflicting_provision is not None,
        }
        
        # Log successful judgment call
        if request_id:
            try:
                log_llm_call(
                    request_id=request_id,
                    model="risk_classification",
                    provider=provider_name,
                    operation="classify",
                    input_data=input_summary,
                    output_data=result_summary,
                    latency_ms=latency_ms,
                    status="success",
                )
            except Exception:
                # Logging errors should never crash classify()
                pass
    except Exception as judge_error:
        # Calculate latency even on error
        if start_time:
            latency_ms = (time.time() - start_time) * 1000
        else:
            latency_ms = 0
        
        # Log error
        if request_id:
            try:
                log_llm_call(
                    request_id=request_id,
                    model="risk_classification",
                    provider=provider_name,
                    operation="classify",
                    input_data=input_summary if 'input_summary' in locals() else {},
                    output_data={},
                    latency_ms=latency_ms,
                    status="error",
                    error=str(judge_error),
                )
            except Exception:
                # Logging errors should never crash classify()
                pass
        
        # Re-raise the original error
        raise

    # 2. Conflict with a mandatory provision → Red_Flag (Kebutuhan 13.2).
    #    Checked before the Yellow condition so Red wins when both hold (13.6).
    supporting = tuple(getattr(judgment, "supporting_provisions", ()) or ())
    issues = tuple(getattr(judgment, "issues", ()) or ())
    if judgment.conflicts_mandatory:
        # NOTE (lex superior): hierarchy is enforced in the judge prompt only (2a).
        # No deterministic override here: without a structured same-subject signal,
        # tier co-presence must not demote a Red_Flag (would risk false negatives).
        return ClassificationResult(
            risk_classification=RiskClassification.RED_FLAG,
            no_legal_basis=False,
            conflicting_provision=judgment.conflicting_provision,
            rationale=judgment.rationale,
            supporting_provisions=supporting,
            issues=issues,
        )

    # The judge found none of the retrieved evidence applicable: there is no
    # legal basis to ground on (Kebutuhan 13.5). Policy: Green_Flag means "a
    # citation was found AND the Clause complies with it", so a Clause without a
    # legal basis is parked at Yellow_Flag ("perlu ditinjau ulang"), never Green.
    no_relevant = getattr(judgment, "has_relevant_evidence", None) is False
    if no_relevant and not judgment.ambiguous_or_nonstandard:
        return ClassificationResult(
            risk_classification=RiskClassification.YELLOW_FLAG,
            no_legal_basis=True,
            rationale=judgment.rationale,
            supporting_provisions=(),
            issues=(*issues, unverified_basis_issue(clause_text)),
        )

    # 3. Ambiguous / incomplete / non-standard → Yellow_Flag (Kebutuhan 13.3).
    #    Only a genuine drafting problem (``ambiguous_or_nonstandard`` is set by
    #    the provider when a MATERIAL issue exists) raises the flag to Yellow.
    if judgment.ambiguous_or_nonstandard:
        return ClassificationResult(
            risk_classification=RiskClassification.YELLOW_FLAG,
            no_legal_basis=no_relevant,
            rationale=judgment.rationale,
            supporting_provisions=() if no_relevant else supporting,
            issues=issues,
        )

    # 4. No material problem and relevant evidence exists → Green_Flag
    #    (Kebutuhan 13.4). The orchestrator still downgrades it to Yellow when
    #    none of its provisions resolves to a Citation. Minor suggestions ride
    #    along in ``issues``.
    return ClassificationResult(
        risk_classification=RiskClassification.GREEN_FLAG,
        no_legal_basis=no_relevant,
        rationale=judgment.rationale,
        supporting_provisions=() if no_relevant else supporting,
        issues=issues,
    )


__all__ = [
    "UNVERIFIED_BASIS_ISSUE",
    "UNVERIFIED_BASIS_ISSUE_EN",
    "UNVERIFIED_BASIS_ISSUES",
    "unverified_basis_issue",
    "ClassificationResult",
    "DeterministicRiskJudgmentProvider",
    "ProvisionReference",
    "RiskClassificationError",
    "RiskJudgment",
    "RiskJudgmentProvider",
    "VertexAIRiskJudgmentProvider",
    "classify",
    "looks_like_preamble",
    "get_risk_judgment_provider",
]
