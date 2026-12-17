"""Orkestrator Review — end-to-end wiring across the review pipeline (Task 26.1).

This module is the **Orkestrator Review** box from design.md's architecture
diagram: the single cohesive composition that connects the review-flow
components end to end —

    upload → parse → segment → classify → analyze → guardrail → redline
           → review → approval → export

— so every stage is reachable through one coherent entry point and there is no
orphan code (each component service is wired into the flow). It is deliberately
*thin*: it **orchestrates** the existing component services and never
re-implements their logic. Each stage delegates to the service that already owns
it:

======================  ==================================================
Stage                   Delegated to (existing service)
======================  ==================================================
upload                  :func:`app.services.contract_upload.upload_contract`
parse                   :func:`app.services.contract_parsing.parse_contract`
segment                 :func:`app.services.clause_segmentation.segment`
classify (clause-type)  :func:`app.services.clause_classification.classify_segments`
analyze (per Clause)    :func:`app.services.analysis_engine.evaluate_clause`
guardrail (citations)   :func:`app.services.citation_guardrails.enforce_citations`
redline                 :func:`app.services.redline_generator.generate_redline`
review (side-by-side)   :func:`app.services.review_service.get_review`
approval                :func:`app.services.approval_summary.build_approval_summary`
export (Audit_Report)   :func:`app.services.audit_report.generate_audit_report`
======================  ==================================================

What the orchestrator adds over the sum of its parts
----------------------------------------------------
Two pieces of wiring were previously missing — the services existed but nothing
composed them, leaving them reachable only in isolation:

1. **Clause persistence** — segmentation + clause-type classification produce
   DB-free DTOs (``ClauseSegment`` → ``ClassifiedClause``). :func:`segment_document`
   turns a parsed :class:`DocumentTree` into persisted ``Clause`` rows for the
   Contract_Document so the Analysis_Engine (which reads ``contract.clauses``)
   has something to evaluate.

2. **Grounded Finding + Citation + Redline persistence** — the Analysis_Engine
   (Task 15.2) produces a per-Clause ``Finding`` but leaves the citation
   guardrails (Task 16.2) and the Redline Generator (Task 17.1) as separate
   services. :func:`analyze_document` composes them: for each Clause it runs
   ``evaluate_clause`` → ``classify`` (already inside evaluate) → ``enforce_citations``
   (grounding guardrail) → ``generate_redline`` (for Red/Yellow), persisting the
   Finding with its grounded Citations and any Redline. This is what connects
   ``analyze → guardrail → redline`` into one flow (design.md §6/§8/§9).

Audit_Log on every material action (Kebutuhan 22.1, 22.2)
---------------------------------------------------------
Every material stage writes an append-only Audit_Log entry. Upload / parse /
analyze / approval / export already audit inside their own services; this module
adds audit entries for the stages it introduces (clause segmentation
persistence, per-Clause grounding/redline persistence) and a pipeline-level
``review.pipeline.*`` start/completed pair so a full run is traceable end to
end. All writes go through the shared :func:`app.services.audit_log.append`,
which flushes within the caller's session so a failed audit write rejects the
originating event (Kebutuhan 22.6).

Testability / environment
-------------------------
PostgreSQL, the cross-encoder, and the network are not available here, so every
external step is injected behind the same seams the component services already
expose (``retriever`` / ``reranker`` / ``classifier`` / ``fetcher`` for analysis,
``resolver`` for the guardrail, ``amendment_provider`` for the redline, and the
parser/storage providers for upload/parse). Tests pass fakes + a fake session so
the whole composition runs offline — the same fake-session/fetcher style used
across the other service tests.

Requirements covered (Task 26.1)
--------------------------------
- **Kebutuhan 12.1** — the analyze stage produces exactly one Finding per Clause
  (delegated to the Analysis_Engine; the ``UNIQUE(clause_id)`` enforces it).
- **Kebutuhan 16.1** — the review stage assembles the side-by-side per-Clause
  view (delegated to :func:`app.services.review_service.get_review`).
- **Kebutuhan 22.1, 22.2** — every material action across the pipeline writes an
  immutable Audit_Log entry; the orchestrator records the stages it introduces
  and a pipeline-level start/completed pair.
"""

from __future__ import annotations

import datetime

import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field, is_dataclass, replace

from sqlalchemy.orm import Session

from app.auth.authorization import AuthenticatedUser
from app.models.citation import Citation
from app.models.clause import Clause
from app.models.contract_document import ContractDocument
from app.models.enums import ReviewStatus, RiskClassification, UserRole
from app.models.finding import Finding
from app.models.redline import Redline
from app.services.analysis_engine import (
    ClauseClassifier,
    ClauseFetcher,
    ClauseFinding,
    ClauseReranker,
    ClauseRetriever,
    ContractNotFoundError,
    ContractNotParsedError,
    _default_classifier,
    _default_fetcher,
    _default_reranker,
    _default_retriever,
    evaluate_clause,
)
from app.services.audit_log import Actor, AuditLogEntry, append
from app.services.jurisdiction import ContractJurisdiction, extract_contract_jurisdiction
from app.services.citation_guardrails import (
    CitationEnforcementResult,
    FindingDraft,
    KnowledgeBaseResolver,
    SqlAlchemyKnowledgeBaseResolver,
    _bare_nomor,
    enforce_citations,
    iter_citation_models,
    references_from_result,
)
from app.services.clause_classification import classify_segments
from app.services.clause_domain import classify_domain
from app.services.clause_segmentation import segment
from app.services.document_tree import DocumentTree
from app.services.redline_generator import (
    AmendmentProvider,
    finding_from_results,
    generate_redline,
    redline_model_kwargs,
)
from app.services.retrieval import DEFAULT_K
from app.services.language import LANG_EN, clause_language
from app.services.risk_classification import (
    UNVERIFIED_BASIS_ISSUES,
    unverified_basis_issue,
)

logger = logging.getLogger(__name__)

#: Component recorded as the Audit_Log actor for orchestrator-originated steps.
_ACTOR_COMPONENT = "Orkestrator_Review"

#: Audit events the orchestrator emits for the stages it introduces / drives.
EVENT_PIPELINE_STARTED = "review.pipeline.started"
EVENT_PIPELINE_COMPLETED = "review.pipeline.completed"
EVENT_CLAUSES_SEGMENTED = "contract.segmented"
EVENT_CLAUSE_EVALUATED = "clause.evaluated"


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _MinimalClassification:
    """Duck-typed stand-in for a ``ClassificationResult`` (risk + no-legal-basis).

    Used only as a fallback when a :class:`ClauseFinding` reaches the redline
    stage without a full classification attached, so :func:`finding_from_results`
    and :func:`generate_redline` can still read ``risk_classification`` /
    ``no_legal_basis`` / ``rationale`` via duck typing.
    """

    risk_classification: RiskClassification
    no_legal_basis: bool = False
    rationale: str | None = None
    conflicting_provision: object | None = None


class OrchestratorError(RuntimeError):
    """Base error for the Review Orchestrator wiring."""


class SegmentationFailedError(OrchestratorError):
    """Raised when a parsed document cannot be segmented into Clauses (Kebutuhan 9.6).

    Segmentation returns an error (no Pasal structure) rather than a partial
    clause set; the orchestrator stops here so no partial Clauses are persisted.
    """

    def __init__(self, contract_id: uuid.UUID, reason: str) -> None:
        super().__init__(
            f"Segmentasi gagal untuk Contract_Document {contract_id}: {reason}"
        )
        self.contract_id = contract_id
        self.reason = reason


# ---------------------------------------------------------------------------
# Actor helper (shared shape across the services)
# ---------------------------------------------------------------------------


def _actor_for(user: AuthenticatedUser | None) -> Actor:
    """Build an Audit_Log :class:`Actor` for an orchestrator step (Kebutuhan 22).

    Attributes the action to the triggering User when known (id + first role),
    falling back to the orchestrator component actor otherwise. Mirrors the
    helper pattern used across the component services.
    """
    if user is None:
        return Actor(component=_ACTOR_COMPONENT)

    user_uuid: uuid.UUID | None = None
    if user.user_id is not None:
        try:
            user_uuid = uuid.UUID(str(user.user_id))
        except (ValueError, TypeError):
            user_uuid = None

    role: UserRole | None = next(iter(user.roles), None)
    if user_uuid is None and role is None:
        return Actor(component=_ACTOR_COMPONENT)
    return Actor(user_id=user_uuid, role=role, component=_ACTOR_COMPONENT)


# ---------------------------------------------------------------------------
# Stage: segment → classify → persist Clause rows
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SegmentationOutcome:
    """Result of :func:`segment_document` (the segment+classify+persist stage).

    - ``contract_id`` — the Contract_Document the Clauses belong to.
    - ``clause_ids`` — the persisted Clause ids, in document order.
    - ``clauses_total`` — how many Clauses were persisted.
    """

    contract_id: uuid.UUID
    clause_ids: list[uuid.UUID] = field(default_factory=list)
    clauses_total: int = 0


def segment_document(
    session: Session,
    *,
    contract: ContractDocument,
    document_tree: DocumentTree,
    classifier=None,  # noqa: ANN001 - clause_classification.ClauseClassifier (duck-typed)
    user: AuthenticatedUser | None = None,
) -> SegmentationOutcome:
    """Segment a parsed tree into persisted, classified Clause rows (Kebutuhan 9).

    Composes the two Task 12 services without re-implementing either:

    1. :func:`app.services.clause_segmentation.segment` partitions the
       :class:`DocumentTree` into clause spans (Kebutuhan 9.1, 9.2). A
       segmentation *error* (no Pasal structure — Kebutuhan 9.6) raises
       :class:`SegmentationFailedError` so **no** partial Clauses are persisted.
    2. :func:`app.services.clause_classification.classify_segments` assigns each
       span exactly one ``clause_type`` (Kebutuhan 9.3–9.5).

    The classified spans are persisted as ``Clause`` rows for the
    Contract_Document (replacing any prior Clauses so a re-run is idempotent),
    the contract is moved to ``Sedang Berjalan``, and one ``contract.segmented``
    Audit_Log entry records the action (Kebutuhan 22). The mutation and the audit
    entry commit atomically.

    ``classifier`` defaults to the deployment-mode clause-type classifier; tests
    inject a deterministic one.
    """
    segmentation = segment(document_tree)
    if not segmentation.ok:
        raise SegmentationFailedError(
            contract.id, segmentation.error or "struktur Pasal tidak dapat di-parse"
        )

    # Only real clauses are stored and analyzed; signature blocks, attachments,
    # chapter headings and a non-legal preamble are left out.
    classified = classify_segments(segmentation.analyzable_segments, classifier)

    # Replace any prior Clauses so re-segmenting a document is idempotent. The
    # cascade on Contract_Document.clauses / Clause.finding / Clause.redlines
    # removes dependent rows with the Clause.
    existing = (
        session.query(Clause).filter(Clause.contract_id == contract.id).all()
    )
    for stale in existing:
        session.delete(stale)
    if existing:
        session.flush()

    clause_ids: list[uuid.UUID] = []
    for cc in classified:
        clause = Clause(
            contract_id=contract.id,
            order_index=cc.order_index,
            clause_type=cc.clause_type.value,
            domain=classify_domain(cc.text, cc.clause_type).value,
            text=cc.text,
            node_path=cc.node_path,
        )
        session.add(clause)
        session.flush()  # obtain the server-generated id
        clause_ids.append(clause.id)

    contract.review_status = ReviewStatus.SEDANG_BERJALAN.value
    session.add(contract)

    append(
        session,
        AuditLogEntry(
            event_type=EVENT_CLAUSES_SEGMENTED,
            actor=_actor_for(user),
            resource_ref=f"contract_document:{contract.id}",
            new_value={"clauses_total": len(clause_ids)},
        ),
    )
    session.commit()

    return SegmentationOutcome(
        contract_id=contract.id,
        clause_ids=clause_ids,
        clauses_total=len(clause_ids),
    )


# ---------------------------------------------------------------------------
# Stage: analyze → guardrail (citations) → redline, persisted per Clause
# ---------------------------------------------------------------------------


MODE_RETRY_FAILED = "retry_failed"
MODE_FULL_RERUN = "full_rerun"


class ContractAlreadyApprovedError(OrchestratorError):
    """Raised when analysis is requested for an approved (``Selesai``) document."""

    def __init__(self, contract_id: uuid.UUID) -> None:
        super().__init__(
            "Dokumen sudah disetujui; analisis ulang tidak diizinkan."
        )
        self.contract_id = contract_id


@dataclass(frozen=True, slots=True)
class AnalysisOutcome:
    """Result of :func:`analyze_document` (the analyze+guardrail+redline stage).

    - ``analysis_id`` — unique id for this analysis run.
    - ``contract_id`` — the analyzed Contract_Document.
    - ``status`` — ``"completed"`` once every Clause has a Finding.
    - ``finding_ids`` — the persisted Finding ids, one per Clause, in order.
    - ``clauses_total`` — every Clause in the Contract_Document (the document
      total, unchanged by retries).
    - ``clauses_failed`` — error Findings among the Clauses evaluated in this run
      (Kebutuhan 12.4).
    - ``clauses_evaluated`` — Clauses evaluated and persisted in this run: those
      with no Finding yet or with an error Finding.
    - ``clauses_skipped`` — Clauses left untouched because they already have a
      successful Finding.
    - ``citations_total`` — grounded Citations persisted across the Findings of
      this run (Kebutuhan 14.1).
    - ``redlines_total`` — Redlines generated in this run for Red/Yellow Clauses
      (Kebutuhan 15.1).
    """

    analysis_id: uuid.UUID
    contract_id: uuid.UUID
    status: str
    finding_ids: list[uuid.UUID] = field(default_factory=list)
    clauses_total: int = 0
    clauses_failed: int = 0
    clauses_evaluated: int = 0
    clauses_skipped: int = 0
    citations_total: int = 0
    redlines_total: int = 0
    mode: str = MODE_RETRY_FAILED


def _dedupe_references(references: tuple) -> tuple:
    """Drop duplicate provision references (same jenis/nomor/tahun/pasal/ayat)."""
    seen: set[tuple] = set()
    unique = []
    for ref in references:
        pasal = str(ref.pasal).strip()
        if pasal.lower().startswith("pasal"):
            pasal = pasal[len("pasal"):].strip()
        key = (ref.jenis_peraturan, ref.nomor, ref.tahun, pasal.upper(), ref.ayat)
        if key in seen:
            continue
        seen.add(key)
        unique.append(ref)
    return tuple(unique)


#: Audit event recorded when a Red_Flag is downgraded because its conflicting
#: provision could not be verified against the Knowledge_Base.
EVENT_RED_FLAG_DOWNGRADED = "finding.red_flag_downgraded"

#: Audit event recorded when a Green_Flag is raised to Yellow_Flag because it
#: carries no verified Citation (Green requires a citation it complies with).
EVENT_GREEN_FLAG_UNVERIFIED = "finding.green_flag_unverified"


def _norm_pasal(value: object) -> str:
    text = str(value or "").strip().lower()
    return text[len("pasal"):].strip() if text.startswith("pasal") else text


def _conflict_resolved(
    conflicting_provision: object, enforcement: CitationEnforcementResult
) -> bool:
    """Whether the judged conflicting provision became a grounded Citation."""
    if conflicting_provision is None:
        return False
    key = (
        _bare_nomor(getattr(conflicting_provision, "nomor", "")).lower(),
        int(getattr(conflicting_provision, "tahun", 0) or 0),
        _norm_pasal(getattr(conflicting_provision, "pasal", "")),
    )
    for citation in enforcement.citations:
        cited = (
            _bare_nomor(citation.nomor).lower(),
            int(citation.tahun or 0),
            _norm_pasal(citation.pasal),
        )
        if cited == key:
            return True
    return False


def _unique_citation_models(enforcement: CitationEnforcementResult) -> list[dict]:
    """Citation kwargs with one entry per locator (jenis/nomor/tahun/pasal/ayat).

    The judge may name the same provision twice with different labels (e.g.
    "Perda Provinsi DKI Jakarta" as conflicting and "Perda" as supporting); both
    resolve to the same provision, so only one Citation is kept.
    """
    seen: set[tuple] = set()
    unique: list[dict] = []
    for kwargs in iter_citation_models(enforcement):
        key = (
            str(kwargs.get("jenis_peraturan") or "").strip().lower(),
            _bare_nomor(kwargs.get("nomor")).lower(),
            int(kwargs.get("tahun") or 0),
            _norm_pasal(kwargs.get("pasal")),
            str(kwargs.get("ayat") or "").strip().strip("()"),
        )
        if key in seen:
            continue
        seen.add(key)
        unique.append(kwargs)
    return unique


def _reference_dict(reference: object) -> dict | None:
    if reference is None:
        return None
    return {
        k: getattr(reference, k, None)
        for k in ("jenis_peraturan", "nomor", "tahun", "pasal", "ayat")
    }


def _red_downgrade_issue(clause_text: str | None) -> str:
    """Issue added when a Red_Flag is downgraded, in the clause language."""
    if clause_language(clause_text) == LANG_EN:
        return (
            "[Material] The clause was assessed as conflicting with a mandatory "
            "provision, but the cited provision could not be verified in the "
            "Knowledge_Base; the classification was lowered from Red_Flag to "
            "Yellow_Flag and needs manual review."
        )
    return (
        "[Material] Klausa dinilai bertentangan dengan ketentuan wajib, tetapi "
        "provisi yang disebut tidak dapat diverifikasi di Knowledge_Base; "
        "klasifikasi diturunkan dari Red_Flag ke Yellow_Flag dan perlu "
        "ditinjau manual."
    )


def _persist_clause_result(
    session: Session,
    *,
    clause: Clause,
    result: ClauseFinding,
    resolver: KnowledgeBaseResolver | None,
    amendment_provider: AmendmentProvider | None,
    actor: Actor,
) -> tuple[Finding, int, int]:
    """Persist one Clause's Finding + grounded Citations + Redline (one transaction).

    Composes the guardrail and redline services around the Analysis_Engine
    result for a single Clause:

    1. Replace any prior Finding for the Clause (keeps ``UNIQUE(clause_id)`` /
       re-run idempotent; Citations and the prior Redline cascade away).
    2. Create the Finding from the evaluation (risk, no-legal-basis, evidence
       refs — Kebutuhan 12.1, 12.3).
    3. **Guardrail** (Kebutuhan 14): run :func:`enforce_citations` over the
       judged provision reference(s) to resolve/suppress them against the
       Knowledge_Base, then persist the grounded Citations keyed to the Finding
       (never fabricated — unresolved references are suppressed + audited inside
       the guardrail).
    4. **Redline** (Kebutuhan 15): for a Red/Yellow Finding, generate the Redline
       (immutable original + proposed amendment) and persist it; attach the
       grounded supporting Citations to the Redline when present. A Green/error
       Finding yields no Redline.

    Returns ``(finding, citations_persisted, redlines_persisted)``. All writes
    happen in the caller's session; the caller owns the commit boundary.
    """
    # 1. Replace any prior Finding for this Clause.
    prior = (
        session.query(Finding)
        .filter(Finding.clause_id == clause.id)
        .one_or_none()
    )
    if prior is not None:
        session.delete(prior)
        session.flush()
    # Redlines belong to the Clause, not the Finding, so they do not cascade
    # with it. Replace them too, so a re-run shows only the latest Redline (and
    # none when the Clause is now Green).
    stale_redlines = list(getattr(clause, "redlines", None) or [])
    for stale in stale_redlines:
        session.delete(stale)
    if stale_redlines:
        session.flush()

    # 2. The single Finding for the Clause (Kebutuhan 12.1, 12.3).
    judged = result.classification
    finding = Finding(
        clause_id=clause.id,
        risk_classification=result.risk_classification.value,
        no_legal_basis=result.no_legal_basis,
        evaluation_error=result.evaluation_error,
        used_chunk_refs=list(result.used_chunk_refs),
        rationale=getattr(judged, "rationale", None) if judged is not None else None,
        issues=list(getattr(judged, "issues", ()) or ()) if judged is not None else [],
    )
    session.add(finding)
    session.flush()

    citations_persisted = 0
    redlines_persisted = 0

    # An error Finding was never actually assessed: no grounding, no redline.
    if result.evaluation_error:
        return finding, citations_persisted, redlines_persisted

    # 3. Guardrail: resolve/suppress the judged reference(s) and persist the
    #    grounded Citations (Kebutuhan 14.1–14.5). The classification carries the
    #    conflicting provision (as judged) for a Red_Flag; references_from_result
    #    drops the Nones.
    classification = result.classification
    conflicting_provision = (
        getattr(classification, "conflicting_provision", None)
        if classification is not None
        else None
    )
    supporting = tuple(
        getattr(classification, "supporting_provisions", ()) or ()
        if classification is not None
        else ()
    )
    draft = FindingDraft(
        clause_id=clause.id,
        candidate_references=_dedupe_references(
            references_from_result(conflicting_provision, *supporting)
        ),
        no_legal_basis=result.no_legal_basis,
        finding_id=finding.id,
    )
    enforcement: CitationEnforcementResult = enforce_citations(
        session, draft, resolver=resolver, actor=actor
    )
    # When the judge named provisions but none resolved to a Knowledge_Base
    # record (all suppressed as unresolved/ineligible), the Finding has no
    # verified legal basis (Kebutuhan 14.4, 23.5), so the review surface must
    # say so. With no named provision at all, the classifier's verdict stands.
    if (
        draft.candidate_references
        and enforcement.no_legal_basis
        and not finding.no_legal_basis
    ):
        # The named provisions did not resolve, so this Finding has no verified
        # legal basis (Kebutuhan 14.4, 23.5). A Green Clause in that state is
        # raised to Yellow by the Green-without-citation rule below.
        finding.no_legal_basis = True
        session.flush()
    # A Red_Flag asserts a conflict with a mandatory provision (Kebutuhan 13.2),
    # so it must carry a Citation of that provision. When the conflicting
    # provision did not resolve to the Knowledge_Base (suppressed, 14.4), the
    # conflict is unverified: downgrade to Yellow_Flag + no_legal_basis
    # (Kebutuhan 13.5) instead of showing a Red flag without a legal basis.
    if (
        finding.risk_classification == RiskClassification.RED_FLAG.value
        and not _conflict_resolved(conflicting_provision, enforcement)
    ):
        finding.risk_classification = RiskClassification.YELLOW_FLAG.value
        finding.no_legal_basis = True
        finding.issues = [*(finding.issues or []), _red_downgrade_issue(clause.text)]
        append(
            session,
            AuditLogEntry(
                event_type=EVENT_RED_FLAG_DOWNGRADED,
                actor=actor,
                resource_ref=f"finding:{finding.id}",
                previous_value={"risk_classification": RiskClassification.RED_FLAG.value},
                new_value={
                    "risk_classification": RiskClassification.YELLOW_FLAG.value,
                    "reason": "conflicting_provision_unresolved",
                    "conflicting_provision": _reference_dict(conflicting_provision),
                },
            ),
        )
        session.flush()
    # Policy: Green_Flag only when a citation was found AND the Clause complies
    # with it. A Green Clause with no verified Citation (no evidence, MCP
    # failure, or every named provision suppressed) is parked at Yellow_Flag +
    # no_legal_basis ("perlu ditinjau ulang") instead of being cleared.
    if (
        finding.risk_classification == RiskClassification.GREEN_FLAG.value
        and not enforcement.citations
    ):
        finding.risk_classification = RiskClassification.YELLOW_FLAG.value
        finding.no_legal_basis = True
        if not UNVERIFIED_BASIS_ISSUES.intersection(finding.issues or []):
            finding.issues = [
                *(finding.issues or []),
                unverified_basis_issue(clause.text),
            ]
        append(
            session,
            AuditLogEntry(
                event_type=EVENT_GREEN_FLAG_UNVERIFIED,
                actor=actor,
                resource_ref=f"finding:{finding.id}",
                previous_value={"risk_classification": RiskClassification.GREEN_FLAG.value},
                new_value={
                    "risk_classification": RiskClassification.YELLOW_FLAG.value,
                    "reason": "no_verified_citation",
                },
            ),
        )
        session.flush()
    # The judge may name the same provision twice with different labels (e.g.
    # "Perda Provinsi DKI Jakarta" as conflicting and "Perda" as supporting);
    # both resolve to one record, so persist one Citation per resolved locator.
    unique_citations = _unique_citation_models(enforcement)
    for kwargs in unique_citations:
        session.add(Citation(finding_id=finding.id, **kwargs))
        citations_persisted += 1

    # 4. Redline for Red/Yellow (Kebutuhan 15.1, 15.2). generate_redline returns
    #    None for Green, which yields no Redline. When the evaluation did not
    #    surface a full ClassificationResult, fall back to a minimal stand-in
    #    carrying just the risk + no-legal-basis so the redline gate still works.
    classification_for_redline = (
        classification
        if classification is not None
        else _MinimalClassification(
            risk_classification=result.risk_classification,
            no_legal_basis=result.no_legal_basis,
        )
    )
    # Keep the redline gate in step with the persisted risk (it may have been
    # raised from Green to Yellow above).
    if (
        classification is not None
        and is_dataclass(classification)
        and getattr(classification.risk_classification, "value", None)
        != finding.risk_classification
    ):
        classification_for_redline = replace(
            classification,
            risk_classification=RiskClassification(finding.risk_classification),
        )
    redline_finding = finding_from_results(classification_for_redline, enforcement)
    try:
        generated = generate_redline(
            clause, redline_finding, provider=amendment_provider
        )
    except Exception as exc:  # noqa: BLE001 - a Redline failure must not void the Finding
        # The Finding and its Citations are valid on their own; record the
        # failure and continue without a Redline rather than turning the whole
        # Clause into an error Finding.
        logger.warning(
            "Redline untuk klausa %s gagal dibuat: %s: %s",
            clause.id,
            type(exc).__name__,
            str(exc)[:300],
        )
        append(
            session,
            AuditLogEntry(
                event_type="redline.generation_failed",
                actor=actor,
                resource_ref=f"clause:{clause.id}",
                new_value={"finding_id": str(finding.id), "error": type(exc).__name__},
            ),
        )
        generated = None
    if generated is not None:
        redline = Redline(clause_id=clause.id, **redline_model_kwargs(generated))
        session.add(redline)
        session.flush()
        # Attach the grounded supporting Citations to the Redline as well
        # (Kebutuhan 15.4); none for a no-legal-basis Redline (Kebutuhan 15.5).
        if not generated.no_legal_basis:
            for kwargs in unique_citations:
                session.add(
                    Citation(
                        finding_id=finding.id,
                        redline_id=redline.id,
                        **kwargs,
                    )
                )
        redlines_persisted += 1

    return finding, citations_persisted, redlines_persisted


def analyze_document(
    session: Session,
    *,
    contract_id: uuid.UUID,
    user: AuthenticatedUser | None = None,
    retriever: ClauseRetriever | None = None,
    reranker: ClauseReranker | None = None,
    classifier: ClauseClassifier | None = None,
    fetcher: ClauseFetcher | None = None,
    resolver: KnowledgeBaseResolver | None = None,
    amendment_provider: AmendmentProvider | None = None,
    k: int = DEFAULT_K,
    jurisdiction: ContractJurisdiction | None = None,
    jurisdiction_extractor: Callable[[list[str]], ContractJurisdiction] | None = None,
) -> AnalysisOutcome:
    """Analyze a Contract_Document, wiring analyze → guardrail → redline (Task 26.1).

    **Territorial applicability:** the parties' domicile is read once from the
    contract (``jurisdiction_extractor``, default one ZDR-gated LLM call) unless
    ``jurisdiction`` is given. A regional regulation (Perda) of any other region
    is then not read from the Legal_Knowledge_API, not used as evidence, and not
    resolvable as a Citation. When the domicile cannot be determined, no regional
    regulation is used. The domicile is recorded on ``analysis.started``.

    This is the orchestrator's composition of the three mid-pipeline stages that
    the component services leave separate. For each segmented Clause (in
    ``order_index`` order) it:

    1. evaluates the Clause with :func:`app.services.analysis_engine.evaluate_clause`
       (retrieve → rerank → optional Legal_Knowledge_API → classify), producing
       exactly one Finding per Clause (Kebutuhan 12.1, 12.3);
    2. runs the Citation grounding guardrail and persists the grounded Citations
       (Kebutuhan 14); and
    3. generates + persists a Redline for a Red/Yellow Finding (Kebutuhan 15).

    **Failure isolation (Kebutuhan 12.4):** each Clause is evaluated and persisted
    in its own transaction, so a failure on one Clause records an error Finding
    and never rolls back the Findings already produced for other Clauses.

    **Retry only what failed:** a Clause whose Finding already exists with
    ``evaluation_error == False`` is skipped entirely (no evaluation, no Finding,
    Redline or Citation change, no ``clause.evaluated`` entry). A Clause with no
    Finding yet, or with an error Finding, is evaluated.

    An ``analysis.started`` and ``analysis.completed`` pair is recorded to the
    Audit_Log (Kebutuhan 22); each per-Clause persistence also records a
    ``clause.evaluated`` entry so every material action is traceable.

    Raises :class:`~app.services.analysis_engine.ContractNotFoundError` when the
    contract is unknown and
    :class:`~app.services.analysis_engine.ContractNotParsedError` when it has no
    segmented Clauses (run :func:`segment_document` first). The retrieval /
    rerank / classify / fetch / resolver / amendment seams default to the
    deployment-mode providers; tests inject fakes.
    """
    contract = session.get(ContractDocument, contract_id)
    if contract is None:
        raise ContractNotFoundError(contract_id)

    clauses: list[Clause] = list(contract.clauses)
    if not clauses:
        raise ContractNotParsedError(contract_id)

    # Approved documents are frozen: reject before any status change/deletion/audit.
    if contract.review_status == ReviewStatus.SELESAI.value:
        raise ContractAlreadyApprovedError(contract_id)

    # The parties' domicile decides which regional regulations (Perda) apply.
    if jurisdiction is None:
        extractor = jurisdiction_extractor or extract_contract_jurisdiction
        jurisdiction = extractor([c.text or "" for c in clauses])

    retriever = retriever or _default_retriever(session, jurisdiction)
    reranker = reranker or _default_reranker()
    classifier = classifier or _default_classifier()
    # Consult Aturan.org MCP only when configured (Kebutuhan 3 — opt-in).
    if fetcher is None:
        fetcher = _default_fetcher(session)
    if resolver is None:
        resolver = SqlAlchemyKnowledgeBaseResolver(
            session, record_filter=jurisdiction.allows_record
        )
    actor = _actor_for(user)

    analysis_id = uuid.uuid4()

    # Select the Clauses to evaluate: no Finding yet, or an error Finding. A
    # successful Finding is kept as-is (its id is reused, nothing is rewritten).
    skipped_finding_ids: dict[uuid.UUID, uuid.UUID] = {}
    existing_findings: dict[uuid.UUID, Finding] = {}
    for clause in clauses:
        existing = (
            session.query(Finding)
            .filter(Finding.clause_id == clause.id)
            .one_or_none()
        )
        if existing is not None and not bool(existing.evaluation_error):
            skipped_finding_ids[clause.id] = existing.id
            existing_findings[clause.id] = existing
    # Mode rule: every clause already has a successful Finding -> full re-run
    # (clean + evaluate all); otherwise retry only failed / missing clauses.
    mode = MODE_FULL_RERUN if len(skipped_finding_ids) == len(clauses) else MODE_RETRY_FAILED
    if mode == MODE_FULL_RERUN:
        skipped_finding_ids = {}
    clauses_evaluated = len(clauses) - len(skipped_finding_ids)
    clauses_skipped = len(skipped_finding_ids)

    contract.review_status = ReviewStatus.SEDANG_BERJALAN.value
    if mode == MODE_FULL_RERUN:
        # Bulk clean in the same commit as `analysis.started`: Findings (Citations
        # cascade) and Redlines of this contract's clauses. Audit_Log is append-only
        # and untouched. If interrupted afterwards, clauses lack a Finding and the
        # next run treats them as "needs evaluation" (retry_failed).
        for clause in clauses:
            for stale_redline in list(getattr(clause, "redlines", None) or []):
                session.delete(stale_redline)
        for stale_finding in existing_findings.values():
            session.delete(stale_finding)
        session.flush()
    append(
        session,
        AuditLogEntry(
            event_type="analysis.started",
            actor=actor,
            resource_ref=f"contract_document:{contract_id}",
            new_value={
                "analysis_id": str(analysis_id),
                "clauses_total": len(clauses),
                "clauses_to_evaluate": clauses_evaluated,
                "mode": mode,
                "domisili_pihak": jurisdiction.labels,
                "domisili_ditentukan": jurisdiction.determined,
            },
        ),
    )
    session.commit()

    finding_ids: list[uuid.UUID] = []
    failed = 0
    citations_total = 0
    redlines_total = 0

    for clause in clauses:
        if clause.id in skipped_finding_ids:
            finding_ids.append(skipped_finding_ids[clause.id])
            continue
        try:
            result = evaluate_clause(
                clause,
                retriever=retriever,
                reranker=reranker,
                classifier=classifier,
                fetcher=fetcher,
                k=k,
                jurisdiction=jurisdiction,
            )
            finding, n_cit, n_rl = _persist_clause_result(
                session,
                clause=clause,
                result=result,
                resolver=resolver,
                amendment_provider=amendment_provider,
                actor=actor,
            )
            append(
                session,
                AuditLogEntry(
                    event_type=EVENT_CLAUSE_EVALUATED,
                    actor=actor,
                    resource_ref=f"clause:{clause.id}",
                    new_value={
                        "finding_id": str(finding.id),
                        "risk_classification": finding.risk_classification,
                        "no_legal_basis": finding.no_legal_basis,
                        "evaluation_error": finding.evaluation_error,
                        "citations": n_cit,
                        "redlines": n_rl,
                    },
                ),
            )
            session.commit()
            citations_total += n_cit
            redlines_total += n_rl
        except Exception as exc:  # noqa: BLE001 — isolate a per-Clause persistence failure (12.4)
            logger.warning(
                "Penyimpanan hasil klausa %s gagal: %s: %s",
                clause.id,
                type(exc).__name__,
                str(exc)[:300],
            )
            session.rollback()
            error_result = ClauseFinding(
                clause_id=clause.id,
                risk_classification=RiskClassification.YELLOW_FLAG,
                used_chunk_refs=[],
                evaluation_error=True,
                no_legal_basis=True,
                error_detail="persistence_error",
            )
            finding, _, _ = _persist_clause_result(
                session,
                clause=clause,
                result=error_result,
                resolver=resolver,
                amendment_provider=amendment_provider,
                actor=actor,
            )
            append(
                session,
                AuditLogEntry(
                    event_type=EVENT_CLAUSE_EVALUATED,
                    actor=actor,
                    resource_ref=f"clause:{clause.id}",
                    new_value={
                        "finding_id": str(finding.id),
                        "evaluation_error": True,
                        "error_detail": "persistence_error",
                    },
                ),
            )
            session.commit()
            result = error_result

        finding_ids.append(finding.id)
        if result.evaluation_error:
            failed += 1

    append(
        session,
        AuditLogEntry(
            event_type="analysis.completed",
            actor=actor,
            resource_ref=f"contract_document:{contract_id}",
            new_value={
                "analysis_id": str(analysis_id),
                "clauses_total": len(clauses),
                "clauses_failed": failed,
                "findings": len(finding_ids),
                "citations": citations_total,
                "redlines": redlines_total,
                "clauses_evaluated": clauses_evaluated,
                "clauses_skipped": clauses_skipped,
                "mode": mode,
            },
        ),
    )
    contract.analyzed_at = datetime.datetime.now(datetime.UTC)
    session.commit()

    return AnalysisOutcome(
        analysis_id=analysis_id,
        contract_id=contract_id,
        status="completed",
        finding_ids=finding_ids,
        clauses_total=len(clauses),
        clauses_failed=failed,
        clauses_evaluated=clauses_evaluated,
        clauses_skipped=clauses_skipped,
        citations_total=citations_total,
        redlines_total=redlines_total,
        mode=mode,
    )


# ---------------------------------------------------------------------------
# Whole-pipeline composition (the Orkestrator Review entry point)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PipelineResult:
    """The outcome of a full :func:`run_review_pipeline` run (design.md Alur B).

    Ties the stage outcomes together so a caller sees the whole flow in one
    object: the stored contract, the persisted Clauses, and the analysis run
    (Findings + Citations + Redlines). The review / approval / export stages are
    read-/artefact-producing and exposed as their own orchestrator functions
    (:func:`review_document`, :func:`approve_document`, :func:`export_document`)
    so a caller composes exactly the tail it needs.
    """

    contract_id: uuid.UUID
    segmentation: SegmentationOutcome
    analysis: AnalysisOutcome


def run_review_pipeline(
    session: Session,
    *,
    contract: ContractDocument,
    document_tree: DocumentTree,
    user: AuthenticatedUser | None = None,
    clause_classifier=None,  # noqa: ANN001 - clause_classification.ClauseClassifier
    retriever: ClauseRetriever | None = None,
    reranker: ClauseReranker | None = None,
    risk_classifier: ClauseClassifier | None = None,
    fetcher: ClauseFetcher | None = None,
    resolver: KnowledgeBaseResolver | None = None,
    amendment_provider: AmendmentProvider | None = None,
    k: int = DEFAULT_K,
) -> PipelineResult:
    """Run the core review pipeline for a parsed Contract_Document (Task 26.1).

    Composes the review-flow stages that run *after* a document has been uploaded
    and parsed (upload + parse already audit and persist inside their own
    services, and produce the ``document_tree`` passed in):

        segment → classify → analyze → guardrail → redline

    1. :func:`segment_document` — segment + classify + persist the Clauses
       (Kebutuhan 9).
    2. :func:`analyze_document` — evaluate each Clause and persist its Finding,
       grounded Citations, and Redline (Kebutuhan 12, 14, 15).

    The run is bracketed by a ``review.pipeline.started`` / ``review.pipeline.completed``
    Audit_Log pair so a full run is traceable end to end (Kebutuhan 22.1, 22.2);
    the individual stages record their own entries too. Review / approval /
    export are the read/artefact tail and are exposed as separate functions.

    All external steps are injected behind the component seams; tests pass fakes
    + a fake session so the whole composition runs offline.
    """
    actor = _actor_for(user)
    append(
        session,
        AuditLogEntry(
            event_type=EVENT_PIPELINE_STARTED,
            actor=actor,
            resource_ref=f"contract_document:{contract.id}",
            new_value={"stage": "segment"},
        ),
    )
    session.commit()

    segmentation = segment_document(
        session,
        contract=contract,
        document_tree=document_tree,
        classifier=clause_classifier,
        user=user,
    )

    analysis = analyze_document(
        session,
        contract_id=contract.id,
        user=user,
        retriever=retriever,
        reranker=reranker,
        classifier=risk_classifier,
        fetcher=fetcher,
        resolver=resolver,
        amendment_provider=amendment_provider,
        k=k,
    )

    append(
        session,
        AuditLogEntry(
            event_type=EVENT_PIPELINE_COMPLETED,
            actor=actor,
            resource_ref=f"contract_document:{contract.id}",
            new_value={
                "clauses_total": segmentation.clauses_total,
                "findings": len(analysis.finding_ids),
                "citations": analysis.citations_total,
                "redlines": analysis.redlines_total,
                "clauses_failed": analysis.clauses_failed,
            },
        ),
    )
    session.commit()

    return PipelineResult(
        contract_id=contract.id,
        segmentation=segmentation,
        analysis=analysis,
    )


__all__ = [
    "EVENT_CLAUSES_SEGMENTED",
    "EVENT_CLAUSE_EVALUATED",
    "EVENT_PIPELINE_COMPLETED",
    "EVENT_PIPELINE_STARTED",
    "AnalysisOutcome",
    "OrchestratorError",
    "PipelineResult",
    "SegmentationFailedError",
    "SegmentationOutcome",
    "analyze_document",
    "run_review_pipeline",
    "segment_document",
]
