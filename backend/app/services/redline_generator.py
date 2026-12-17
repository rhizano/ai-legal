"""Redline Generator — ``generateRedline`` (Task 17.1).

Implements the **Redline Generator** component (design.md §9): for a Clause the
Analysis_Engine classified ``Red_Flag`` or ``Yellow_Flag``, produce a Redline
that presents the **complete original phrasing** (immutable) alongside a
**proposed amendment** side-by-side, attaching the supporting Citations when the
Finding is grounded, and marking the Redline as having no legal basis when it is
not.

Interface (design.md §9)
------------------------
``generateRedline(clause, finding) -> Redline{original, proposed,
citations[]|noLegalBasis}`` — :func:`generate_redline` takes a Clause (or its
text) and a :class:`RedlineFinding` projection of the evaluated Finding and
returns a :class:`GeneratedRedline` carrying the immutable ``original_text``, the
``proposed_text`` amendment, the supporting ``citations`` (empty when ungrounded)
and the ``no_legal_basis`` flag.

Requirements covered (Task 17.1)
--------------------------------
- **Kebutuhan 15.1** — a Clause classified ``Red_Flag`` gets a Redline.
- **Kebutuhan 15.2** — a Clause classified ``Yellow_Flag`` gets a Redline.
  :func:`generate_redline` only produces a Redline for Red/Yellow; for any other
  classification (``Green_Flag``) it returns ``None`` (no Redline).
- **Kebutuhan 15.3** — the Redline presents the **complete** original phrasing
  and the **complete** proposed amendment side-by-side, preserving the original
  phrasing *without change*. ``original_text`` is copied byte-for-byte from the
  Clause text and is never altered.
- **Kebutuhan 15.4** — when the generated Redline is grounded on a
  Regulation_Document, the supporting Citations identifying the specific
  provisions are attached (carried straight from the Finding's enforced
  Citations).
- **Kebutuhan 15.5** — when the Redline cannot be grounded on any
  Regulation_Document in the Knowledge_Base, it is presented with an indication
  that no supporting legal basis was found and **no** Citation is attached.

Scope (Task 17.1 only)
----------------------
This module generates the Redline shape only. It does not retrieve, rerank,
classify, or enforce citations (Tasks 15/16) and it does not persist the Redline
row — it returns the :class:`GeneratedRedline` the Analysis_Engine / persistence
layer writes (mapping to the :class:`~app.models.redline.Redline` columns via
:func:`redline_model_kwargs`). Grounding decisions (which references resolve to a
real Knowledge_Base record, which are suppressed, whether there is any legal
basis) are made upstream by the Citation guardrails (Task 16.2); this module
consumes that verdict rather than re-deriving it, so the anti-hallucination
guarantee holds in exactly one place.

Provider abstraction & testability
-----------------------------------
Producing the *proposed amendment* text is a semantic LLM step (Gemini on
Vertex AI, under ZDR — design.md §9 / Tech Stack). To keep the
Redline assembly (original preservation, Red/Yellow gate, citation attachment,
no-legal-basis marking) unit-testable without a live model or the network, that
generation step is hidden behind the :class:`AmendmentProvider` protocol
(``propose_amendment``). The production implementation
(:class:`VertexAIAmendmentProvider`) calls the real model; tests and offline runs use
:class:`DeterministicAmendmentProvider`, which never touches the network and
returns a reproducible amendment derived from the clause + finding. All of the
assembly happens in pure Python in :func:`generate_redline`, so it runs offline.

This mirrors the provider pattern in :mod:`app.services.embeddings`,
:mod:`app.services.reranking`, and :mod:`app.services.risk_classification`.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from app.config import Settings, get_settings
from app.models.enums import RedlineDecision, RiskClassification
from app.services.language import LANG_EN, clause_language
from app.services.citation_guardrails import (
    NO_LEGAL_BASIS_NOTE,
    EnforcedCitation,
)

#: The classifications that trigger a Redline (Kebutuhan 15.1, 15.2). A
#: Green_Flag Clause gets no Redline.
REDLINE_CLASSIFICATIONS = frozenset(
    {RiskClassification.RED_FLAG, RiskClassification.YELLOW_FLAG}
)


class RedlineGenerationError(RuntimeError):
    """Raised when an amendment provider fails to propose an amendment."""


# ---------------------------------------------------------------------------
# Input projection of the evaluated Finding
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class RedlineFinding:
    """The evaluated Finding fed to :func:`generate_redline` (design.md §9).

    A transport-neutral projection of the Finding produced by the Analysis_Engine
    (Task 15.2) + risk classification (Task 16.1) + citation guardrails
    (Task 16.2), before a Redline is generated. It carries exactly what the
    Redline Generator needs and nothing more:

    - ``risk_classification`` — the single Risk_Classification (Kebutuhan 13.1).
      Only ``Red_Flag`` / ``Yellow_Flag`` produce a Redline (Kebutuhan 15.1,
      15.2); any other value yields ``None``.
    - ``citations`` — the exact, already-grounded Citations the guardrails
      resolved against the Knowledge_Base (Kebutuhan 14.1/14.3). These are
      attached to the Redline when it is grounded (Kebutuhan 15.4). Never
      re-derived or re-validated here.
    - ``no_legal_basis`` — the guardrail verdict that the Finding has no valid
      Indonesian grounding (Kebutuhan 14.2, 13.5). When ``True`` the Redline is
      marked with no legal basis and carries no Citation (Kebutuhan 15.5).
    - ``rationale`` — optional human-readable justification from classification,
      passed to the amendment provider as context.

    Construct one directly from a :class:`ClassificationResult` +
    :class:`CitationEnforcementResult` via :func:`finding_from_results`.
    """

    risk_classification: RiskClassification
    citations: tuple[EnforcedCitation, ...] = ()
    no_legal_basis: bool = False
    rationale: str | None = None


# ---------------------------------------------------------------------------
# Output shape (maps to the Redline ORM row)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class GeneratedRedline:
    """A generated Redline ready to persist (design.md §9 / Data Models — Redline).

    Mirrors the :class:`~app.models.redline.Redline` fields the persistence layer
    writes:

    - ``original_text`` — the **complete** original Clause phrasing, copied
      byte-for-byte and **never** altered (Kebutuhan 15.2, 15.3). This is the
      immutable half of the side-by-side.
    - ``proposed_text`` — the **complete** proposed amendment (Kebutuhan 15.3),
      the other half of the side-by-side.
    - ``citations`` — the supporting Citations identifying the specific
      provisions, present only when the Redline is grounded (Kebutuhan 15.4);
      empty when ``no_legal_basis`` (Kebutuhan 15.5).
    - ``no_legal_basis`` — ``True`` when no supporting legal basis was found;
      such a Redline carries no Citation (Kebutuhan 15.5).
    - ``note`` — the no-legal-basis indication for the review surface when
      ``no_legal_basis``, else an empty string.
    - ``decision`` — the User validation decision, ``none`` on generation
      (Kebutuhan 18.3 sets it later, by User action only).
    """

    original_text: str
    proposed_text: str
    citations: tuple[EnforcedCitation, ...] = ()
    no_legal_basis: bool = False
    note: str = ""
    decision: RedlineDecision = RedlineDecision.NONE


# ---------------------------------------------------------------------------
# Amendment provider seam (the LLM step of §9)
# ---------------------------------------------------------------------------


@runtime_checkable
class AmendmentProvider(Protocol):
    """Proposes an amendment for a problematic Clause (the LLM step of §9).

    Implementations return the proposed amendment **text** for a Red/Yellow
    Clause, given the original Clause text and the evaluated
    :class:`RedlineFinding` (risk, rationale, grounding). They produce only the
    *proposed* text — they never see or return the original (its preservation is
    handled in :func:`generate_redline`), so a provider cannot alter the original
    phrasing (Kebutuhan 15.3). A provider raises (typically
    :class:`RedlineGenerationError`) when it cannot propose an amendment;
    :func:`generate_redline` lets that surface to the caller.
    """

    def propose_amendment(
        self, original_text: str, finding: RedlineFinding
    ) -> str:
        """Return the proposed amendment text for ``original_text``."""
        ...


# ---------------------------------------------------------------------------
# Deterministic, offline provider (tests / no-network environments)
# ---------------------------------------------------------------------------


class DeterministicAmendmentProvider:
    """A deterministic, hashing-based amendment provider.

    Produces a reproducible proposed-amendment string from the bytes of the
    original Clause text and the Finding's risk/grounding, with **no** network
    access. The same input always yields the same amendment, so tests can assert
    on exact output, and the proposal is always distinct from (and never mutates)
    the original.

    This is deliberately *not* a semantically meaningful drafter — it exists so
    the Redline assembly (Red/Yellow gate → original preservation → citation
    attachment → no-legal-basis marking) can be exercised end to end offline and
    in tests without a live LLM. It mirrors
    :class:`app.services.risk_classification.DeterministicRiskJudgmentProvider`
    and :class:`app.services.reranking.DeterministicCrossEncoderProvider`.

    An empty original text raises :class:`RedlineGenerationError` so a caller that
    somehow passes an empty clause surfaces it rather than drafting nothing.
    """

    def propose_amendment(
        self, original_text: str, finding: RedlineFinding
    ) -> str:
        if not original_text or not original_text.strip():
            raise RedlineGenerationError(
                "cannot propose an amendment for an empty clause"
            )
        # A short, stable digest so the proposed text is reproducible and clearly
        # distinct from the original, without ever echoing/mutating the original.
        digest = hashlib.sha256(
            f"{original_text}\x00{finding.risk_classification.value}".encode()
        ).hexdigest()[:12]
        return (
            "Usulan amendemen "
            f"[{finding.risk_classification.value}] "
            f"(ref {digest}): revisi klausa agar sesuai dengan ketentuan."
        )


# ---------------------------------------------------------------------------
# On-cloud / on-prem providers (network-backed; wired in a later task)
# ---------------------------------------------------------------------------


_AMENDMENT_INSTRUCTIONS = (
    "Anda perancang kontrak (legal drafter) hukum Indonesia. Tulis ulang klausa "
    "kontrak yang diberikan agar setiap masalah pada ALASAN PENILAIAN teratasi, "
    "dengan perubahan seminimal mungkin dan bahasa Indonesia "
    "hukum yang baku. Pertahankan maksud komersial, para pihak, angka, dan "
    "istilah yang didefinisikan. Jangan mengubah jenis atau sifat perjanjian, "
    "dan jangan memasukkan ketentuan dari peraturan yang tidak berlaku untuk "
    "perjanjian tersebut. Jangan menambah dasar hukum yang tidak "
    "disebutkan dalam DASAR HUKUM. Jawab HANYA dengan JSON objek "
    '{"proposed_text": "<teks klausa usulan lengkap>"}.'
)


_AMENDMENT_INSTRUCTIONS_EN = (
    "You are a contract drafter reviewing a contract governed by Indonesian law. "
    "Rewrite the given contract clause so that every issue in the ASSESSMENT is "
    "resolved, with the smallest possible change, in formal legal ENGLISH. The "
    "clause is written in English: the proposed text MUST be entirely in "
    "English, with no Indonesian words or sentences, even if the assessment or "
    "the legal basis is in Indonesian (translate their substance). Indonesian "
    "regulation names (e.g. 'UU Nomor 8 Tahun 1999') may be cited as written. "
    "Keep the commercial intent, the parties, numbers, and defined terms. Do "
    "not change the type or nature of the agreement, do not bring in "
    "provisions of regulations that do not apply to it, and do not add any "
    "legal basis not listed under LEGAL BASIS. Reply ONLY with a JSON object "
    '{"proposed_text": "<complete proposed clause text>"}.'
)


def _format_citation(c: EnforcedCitation) -> str:
    ayat = f" ayat {c.ayat}" if c.ayat else ""
    pasal = c.pasal if str(c.pasal).lower().startswith("pasal") else f"Pasal {c.pasal}"
    return f"{c.jenis_peraturan} Nomor {c.nomor} Tahun {c.tahun} {pasal}{ayat}"


def _amendment_prompt(original_text: str, finding: RedlineFinding) -> str:
    english = clause_language(original_text) == LANG_EN
    if finding.no_legal_basis or not finding.citations:
        basis = (
            "(no specific verified legal basis)"
            if english
            else "(tidak ada dasar hukum spesifik yang terverifikasi)"
        )
    else:
        basis = "\n".join(f"- {_format_citation(c)}" for c in finding.citations)
    if english:
        return (
            f"RISK CLASSIFICATION: {finding.risk_classification.value}\n"
            f"ASSESSMENT: {finding.rationale or '-'}\n"
            f"LEGAL BASIS:\n{basis}\n\n"
            f"ORIGINAL CLAUSE (English):\n{original_text}"
        )
    return (
        f"KLASIFIKASI RISIKO: {finding.risk_classification.value}\n"
        f"ALASAN PENILAIAN: {finding.rationale or '-'}\n"
        f"DASAR HUKUM:\n{basis}\n\n"
        f"KLAUSA ASLI:\n{original_text}"
    )


def _parse_amendment(text: str) -> str:
    import json

    try:
        obj = json.loads(text)
    except json.JSONDecodeError as exc:
        raise RedlineGenerationError("amendment response was not valid JSON") from exc
    proposed = obj.get("proposed_text") if isinstance(obj, dict) else None
    if not isinstance(proposed, str) or not proposed.strip():
        raise RedlineGenerationError("amendment response has no proposed_text")
    return proposed.strip()


class _LlmAmendmentProvider:
    """Shared logic for the cloud amendment providers (JSON-mode completion)."""

    _provider_name = "llm"

    def __init__(self, settings: Settings | None = None) -> None:
        self._settings = settings if settings is not None else get_settings()

    def _client(self):  # pragma: no cover - overridden
        raise NotImplementedError

    def propose_amendment(self, original_text: str, finding: RedlineFinding) -> str:
        if not original_text or not original_text.strip():
            raise RedlineGenerationError("cannot propose an amendment for an empty clause")
        try:
            instructions = (
                _AMENDMENT_INSTRUCTIONS_EN
                if clause_language(original_text) == LANG_EN
                else _AMENDMENT_INSTRUCTIONS
            )
            text = self._client().complete(
                instructions,
                _amendment_prompt(original_text, finding),
                operation="amend",
                zdr_payload=original_text,
            )
        except RedlineGenerationError:
            raise
        except Exception as exc:
            raise RedlineGenerationError(
                f"{self._provider_name} amendment failed: {exc}"
            ) from exc
        return _parse_amendment(text)


class VertexAIAmendmentProvider(_LlmAmendmentProvider):
    """On-cloud amendment provider backed by Gemini on Vertex AI (ZDR-gated)."""

    _provider_name = "Vertex AI"

    def _client(self):
        from app.services.vertex_connector import VertexAIClient

        return VertexAIClient(self._settings)


def get_amendment_provider(settings: Settings | None = None) -> AmendmentProvider:
    """Return the amendment provider (Vertex AI, the only LLM provider).

    Dependency getter used by :func:`generate_redline`. Tests and offline runs
    pass an explicit provider to :func:`generate_redline` or monkeypatch this
    function, so a real network call never happens in tests.
    """
    settings = settings if settings is not None else get_settings()
    return VertexAIAmendmentProvider(settings)


def _clause_text(clause: object) -> str:
    """Extract the clause text from a Clause or a raw string.

    Accepts a :class:`~app.models.clause.Clause` (uses its ``text``) or a plain
    string, so the generator can be driven both from the ORM and from
    tests/offline callers without importing the model here. Any object exposing a
    string ``text`` attribute works (duck-typed), keeping this module decoupled
    from the ORM — the same approach as
    :func:`app.services.risk_classification.classify`.
    """
    if isinstance(clause, str):
        return clause
    text = getattr(clause, "text", None)
    if isinstance(text, str):
        return text
    raise TypeError(
        "clause must be a str or expose a string 'text' attribute (e.g. a Clause)"
    )


def generate_redline(
    clause: object,
    finding: RedlineFinding,
    *,
    provider: AmendmentProvider | None = None,
) -> GeneratedRedline | None:
    """Generate a Redline for a Red/Yellow Clause (Kebutuhan 15.1–15.5).

    Implements the Redline Generator interface ``generateRedline(clause, finding)
    -> Redline{original, proposed, citations[]|noLegalBasis}`` (design.md §9):

    1. **Red/Yellow gate** (Kebutuhan 15.1, 15.2) — a Redline is generated only
       when ``finding.risk_classification`` is ``Red_Flag`` or ``Yellow_Flag``.
       For any other classification (``Green_Flag``) this returns ``None`` — no
       Redline.
    2. **Preserve the original** (Kebutuhan 15.2, 15.3) — ``original_text`` is the
       Clause text copied **byte-for-byte**; it is never altered. The amendment
       provider only ever sees it as read-only context and returns the *proposed*
       text separately, so the original cannot be mutated.
    3. **Propose the amendment** (Kebutuhan 15.3) — the complete proposed
       amendment text is produced by the :class:`AmendmentProvider` (the LLM
       step), presented side-by-side with the complete original.
    4. **Attach / suppress Citations** (Kebutuhan 15.4, 15.5) — when the Finding
       is grounded (``no_legal_basis`` is ``False``), the already-enforced
       supporting Citations are attached. When it has no legal basis
       (``no_legal_basis`` is ``True``), the Redline is marked with the
       no-legal-basis note and carries **no** Citation — even if the Finding
       somehow still had stray citations, they are dropped here so the
       no-legal-basis Redline is guaranteed citation-free.

    The returned :class:`GeneratedRedline` always has a ``decision`` of ``none``
    (Kebutuhan 18.3 sets the User decision later, by User action only).

    ``provider`` defaults to the deployment-mode provider from
    :func:`get_amendment_provider`; tests override it with the deterministic
    provider so no network/model is required.
    """
    # 1. Only Red_Flag / Yellow_Flag Clauses get a Redline (Kebutuhan 15.1, 15.2).
    if finding.risk_classification not in REDLINE_CLASSIFICATIONS:
        return None

    # 2. The original phrasing is preserved byte-for-byte (Kebutuhan 15.2, 15.3).
    #    Keep the exact source text (no strip/normalise) so the side-by-side
    #    original is identical to the Clause.
    original_text = _clause_text(clause)

    # 3. Propose the complete amendment via the LLM seam (Kebutuhan 15.3).
    amend = provider if provider is not None else get_amendment_provider()
    proposed_text = amend.propose_amendment(original_text, finding)

    # 4. Grounding: attach supporting Citations only when grounded (Kebutuhan
    #    15.4); a no-legal-basis Redline is marked and carries no Citation
    #    (Kebutuhan 15.5).
    if finding.no_legal_basis:
        return GeneratedRedline(
            original_text=original_text,
            proposed_text=proposed_text,
            citations=(),
            no_legal_basis=True,
            note=NO_LEGAL_BASIS_NOTE,
            decision=RedlineDecision.NONE,
        )

    return GeneratedRedline(
        original_text=original_text,
        proposed_text=proposed_text,
        citations=tuple(finding.citations),
        no_legal_basis=False,
        note="",
        decision=RedlineDecision.NONE,
    )


# ---------------------------------------------------------------------------
# Adapters / conveniences
# ---------------------------------------------------------------------------


def finding_from_results(
    classification: object,
    enforcement: object | None = None,
) -> RedlineFinding:
    """Build a :class:`RedlineFinding` from the upstream stage results.

    Convenience for the Analysis_Engine: projects a
    :class:`~app.services.risk_classification.ClassificationResult` and the
    optional :class:`~app.services.citation_guardrails.CitationEnforcementResult`
    into the :class:`RedlineFinding` this module consumes, without this module
    importing those result types (they are duck-typed).

    The grounding verdict (``citations`` + ``no_legal_basis``) is taken from the
    citation enforcement when provided (the authoritative, anti-hallucination
    grounding — Task 16.2); otherwise it falls back to the classification's own
    ``no_legal_basis`` with no citations. ``rationale`` comes from the
    classification.
    """
    risk = classification.risk_classification
    rationale = getattr(classification, "rationale", None)
    issues = tuple(getattr(classification, "issues", ()) or ())
    if issues:
        # Hand the drafter the concrete issues so the amendment addresses them.
        listed = "\n".join(f"- {issue}" for issue in issues)
        rationale = f"{rationale or ''}\nMASALAH YANG HARUS DIPERBAIKI:\n{listed}".strip()

    if enforcement is not None:
        citations = tuple(getattr(enforcement, "citations", ()) or ())
        no_legal_basis = bool(getattr(enforcement, "no_legal_basis", False))
    else:
        citations = ()
        no_legal_basis = bool(getattr(classification, "no_legal_basis", False))

    return RedlineFinding(
        risk_classification=risk,
        citations=citations,
        no_legal_basis=no_legal_basis,
        rationale=rationale,
    )


def redline_model_kwargs(redline: GeneratedRedline) -> dict[str, object]:
    """Yield persistence-ready kwargs for a :class:`~app.models.redline.Redline`.

    A thin adapter so the Analysis_Engine / persistence layer can build the
    Redline row from a :class:`GeneratedRedline` without this module importing the
    ORM write path. Maps directly to the Redline column names; the supporting
    Citations are written separately (keyed by ``redline_id``) via the Citation
    adapter in :mod:`app.services.citation_guardrails`.
    """
    return {
        "original_text": redline.original_text,
        "proposed_text": redline.proposed_text,
        "no_legal_basis": redline.no_legal_basis,
        "decision": redline.decision.value,
    }


__all__ = [
    "NO_LEGAL_BASIS_NOTE",
    "REDLINE_CLASSIFICATIONS",
    "AmendmentProvider",
    "DeterministicAmendmentProvider",
    "GeneratedRedline",
    "RedlineFinding",
    "RedlineGenerationError",
    "VertexAIAmendmentProvider",
    "finding_from_results",
    "generate_redline",
    "get_amendment_provider",
    "redline_model_kwargs",
]
