"""Analysis_Engine — clause-by-clause RAG orchestration (Task 15.2).

Implements the orchestration slice of the **Analysis_Engine** component
(design.md §6): evaluate a Contract_Document one Clause at a time, producing
**exactly one Finding per Clause** that references the reranked evidence chunks
used, isolating per-Clause failures so one bad Clause cannot lose the Findings
already produced.

Scope (Task 15.2 only)
----------------------
This module is the *orchestration and Finding-per-Clause wiring*. For each Clause
it runs the retrieve → rerank → (optional) Legal_Knowledge_API pipeline, calls
risk classification (``classify`` — Task 16.1) on the reranked evidence to assign
the Clause's single Risk_Classification, and records a Finding that points at the
reranked chunks. It deliberately does **not** do the citation / grounding
guardrails (``enforceCitations`` — Task 16.2); that is a separate task, so the
exact Citation rows for a Red_Flag's conflicting provision are resolved there.
A failed Clause records an *error* Finding (``evaluation_error=True``) flagged
``no_legal_basis`` with no evidence and no Citations.

Requirements covered (Task 15.2)
--------------------------------
- **Kebutuhan 12.1** — the Analysis_Engine evaluates each Clause individually and
  produces exactly one Finding per Clause. ``evaluate_clause`` returns one
  :class:`ClauseFinding`; :func:`analyze_contract` persists exactly one
  ``Finding`` row per Clause (the ``UNIQUE(clause_id)`` on ``findings``
  structurally guarantees "tepat satu Finding per Clause").
- **Kebutuhan 12.3** — the Finding references *every* reranked chunk used to
  evaluate the Clause: ``Finding.used_chunk_refs`` is populated from the
  reranked candidate list (:func:`chunk_ref` of each kept candidate).
- **Kebutuhan 12.4** — when evaluating a single Clause fails, the engine records
  an error Finding for *that* Clause (``evaluation_error=True``), continues with
  the remaining Clauses, and preserves the Findings already produced. The
  per-Clause try/except plus a per-Clause commit boundary make this hold even
  when one Clause raises.
- **Kebutuhan 12.5** — target latency: a standard 10–20 page document completes
  in ≤180 s. Orchestration keeps the per-Clause cost bounded (one retrieval, one
  batched rerank call, at most one Legal_Knowledge_API fetch) so the full
  document stays within the target; the latency *assertion* is the Task 15.3
  integration test.

Pipeline per Clause (design.md §6)
----------------------------------
1. **Retrieve** 1–50 candidate chunks from the Hybrid_Search_Index for the
   Clause text (:func:`app.services.retrieval.retrieve`, ≤50 — Kebutuhan 5.7).
2. **Rerank** those candidates with the Reranking_Engine cross-encoder
   (:func:`app.services.reranking.rerank`) and keep the reordered list
   (Kebutuhan 12.2). The kept candidates' refs become ``used_chunk_refs``.
3. **Optionally** call the Legal_Knowledge_API for the Clause
   (:func:`app.services.legal_knowledge_api_client.fetch_for_clause`); its
   failure is non-fatal (``fallback=True``) and never aborts the Clause
   (Kebutuhan 3.6). This step is opt-in via a supplied fetcher.

Seams & testability
--------------------
The retrieval, rerank, and Legal_Knowledge_API steps all need PostgreSQL / a
cross-encoder / the network, so each is injected behind a tiny callable seam
(:class:`ClauseRetriever` / :class:`ClauseReranker` / :class:`ClauseFetcher`).
Production wiring builds the defaults over the request ``Session`` and the
deployment-mode providers; tests pass fakes so the whole orchestration — the
Finding-per-Clause wiring, the evidence refs, and the failure isolation — runs
entirely offline. This mirrors the repository/provider seams used across the
other services (retrieval, reranking, pattern matching).

Audit note
----------
The analysis run is a material action, so :func:`analyze_contract` records an
``analysis.started`` entry when it begins and an ``analysis.completed`` entry
(carrying the per-flag / error counts) when it finishes, via the shared
append-only Audit_Log (Kebutuhan 22). Each is committed with the work it
describes.

Environment note
----------------
PostgreSQL / a live cross-encoder / the Legal_Knowledge_API are not available in
this environment, so the default production seams are written but exercised only
against a live stack in integration; the unit tests drive the orchestration via
injected fakes.
"""

from __future__ import annotations

import datetime
import logging
import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field, replace

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth.authorization import AuthenticatedUser
from app.models.chunk import Chunk
from app.models.clause import Clause
from app.models.contract_document import ContractDocument
from app.models.enums import (
    IndexSourceType,
    RegulationStatus,
    ReviewStatus,
    RiskClassification,
    UserRole,
)
from app.models.finding import Finding
from app.models.legal_article import LegalArticle
from app.models.regulation_document import RegulationDocument
from app.services.audit_log import Actor, AuditLogEntry, append
from app.services.jurisdiction import ContractJurisdiction
from app.services.legal_knowledge_api_client import (
    ClauseContext,
    FetchResult,
)
from app.services.reranking import RankedCandidate, RerankingError, rerank
from app.services.retrieval import DEFAULT_K, Candidate, retrieve
from app.services.risk_classification import (
    ClassificationResult,
    RiskJudgmentProvider,
    classify,
)

#: Fallback Risk_Classification used only if risk classification (Task 16.1) is
#: somehow bypassed (e.g. a caller injects a classifier that returns nothing).
#: In the normal path :func:`evaluate_clause` now calls
#: :func:`app.services.risk_classification.classify` to assign the real
#: Risk_Classification, overwriting what the orchestration stage used to park.
#: ``Yellow_Flag`` is the safe "needs a closer look" middle value so a Finding is
#: never mistaken for a cleared (Green_Flag) or definitively conflicting
#: (Red_Flag) one when classification did not run.
PROVISIONAL_RISK_CLASSIFICATION = RiskClassification.YELLOW_FLAG

logger = logging.getLogger(__name__)

#: Risk_Classification recorded on an *error* Finding (Kebutuhan 12.4). A Clause
#: whose evaluation failed has no basis to be cleared, so it is parked at
#: ``Yellow_Flag`` and flagged ``evaluation_error=True`` / ``no_legal_basis`` so
#: the review surface shows it needs attention and was not actually assessed.
ERROR_RISK_CLASSIFICATION = RiskClassification.YELLOW_FLAG

#: Audit event emitted when an analysis run begins (Kebutuhan 22, 12.1).
_ANALYSIS_STARTED_EVENT = "analysis.started"
#: Audit event emitted when an analysis run finishes (Kebutuhan 22, 12.1).
_ANALYSIS_COMPLETED_EVENT = "analysis.completed"
#: Component recorded as the Audit_Log actor for engine-originated steps.
_ACTOR_COMPONENT = "Analysis_Engine"


class ContractNotFoundError(Exception):
    """Raised when the Contract_Document to analyze does not exist."""

    def __init__(self, contract_id: uuid.UUID) -> None:
        self.contract_id = contract_id
        super().__init__(f"Contract_Document {contract_id} tidak ditemukan.")


class ContractNotParsedError(Exception):
    """Raised when the Contract_Document has no segmented Clauses to analyze.

    Analysis runs over the Clauses produced by segmentation (Task 12.1). A
    contract that has not been parsed/segmented yet has no Clauses, so there is
    nothing to evaluate; the caller surfaces this rather than producing an empty
    analysis that looks "done".
    """

    def __init__(self, contract_id: uuid.UUID) -> None:
        self.contract_id = contract_id
        super().__init__(
            f"Contract_Document {contract_id} belum memiliki Clause tersegmentasi "
            "untuk dianalisis."
        )


def chunk_ref(candidate: Candidate) -> str:
    """Build the stable chunk reference recorded in ``Finding.used_chunk_refs``.

    A reranked candidate is identified by its Hybrid_Search_Index ``chunk_id``;
    the ref is ``"chunk:<chunk_id>"`` so the stored reference is unambiguous and
    traceable back to the exact chunk that grounded the evaluation (Kebutuhan
    12.3). Prefixed so the ref namespace is self-describing alongside the other
    ``<type>:<id>`` refs used across the system.
    """
    return f"chunk:{candidate.chunk_id}"


# ---------------------------------------------------------------------------
# Injectable seams (retrieve / rerank / optional Legal_Knowledge_API)
# ---------------------------------------------------------------------------

#: Retrieves up to ``k`` candidate chunks for a clause text (Kebutuhan 5.7).
ClauseRetriever = Callable[[str, int], list[Candidate]]
#: Reranks retrieved candidates against the clause text (Kebutuhan 12.2).
ClauseReranker = Callable[[str, list[Candidate]], list[RankedCandidate]]
#: Optionally fetches Legal_Knowledge_API candidates for a clause (Kebutuhan 3.2).
#: Returns ``None`` to skip the call entirely.
ClauseFetcher = Callable[[ClauseContext], FetchResult | None]
#: Classifies a clause's risk from its reranked evidence (Kebutuhan 13.1–13.6).
#: Takes the clause text and the reranked candidate list and returns the single
#: Risk_Classification result that overwrites the Finding's risk.
ClauseClassifier = Callable[[str, list[RankedCandidate]], ClassificationResult]


@dataclass(frozen=True, slots=True)
class ClauseFinding:
    """The in-memory result of evaluating a single Clause (one per Clause).

    A transport-neutral projection of what will be persisted as a ``Finding``
    row (design Data Models — Finding), produced by :func:`evaluate_clause`
    before :func:`analyze_contract` writes it. Exactly one is produced per Clause
    (Kebutuhan 12.1).

    - ``clause_id`` — the Clause this Finding belongs to.
    - ``risk_classification`` — provisional at this stage (see
      :data:`PROVISIONAL_RISK_CLASSIFICATION`); Task 16.1 overwrites it.
    - ``used_chunk_refs`` — every reranked chunk used, in rerank order
      (Kebutuhan 12.3). Empty on an error Finding.
    - ``evaluation_error`` — True when evaluating the Clause failed (Kebutuhan
      12.4); ``error_detail`` then carries a short, content-free reason.
    - ``no_legal_basis`` — True when no grounding evidence was found (and always
      on an error Finding, which was never actually assessed).
    - ``ranked_candidates`` — the reranked evidence (kept for the caller / later
      stages); not persisted directly.
    - ``legal_knowledge_api_consulted`` — whether the optional external fetch ran
      and returned without falling back.
    - ``classification`` — the full :class:`ClassificationResult` from risk
      classification, retained so a later stage (the Citation grounding
      guardrail, Task 16.2) can read the Red_Flag's ``conflicting_provision``
      without re-running classification. ``None`` on an error Finding (the Clause
      was never assessed).
    """

    clause_id: uuid.UUID
    risk_classification: RiskClassification
    used_chunk_refs: list[str] = field(default_factory=list)
    evaluation_error: bool = False
    no_legal_basis: bool = False
    error_detail: str | None = None
    ranked_candidates: list[RankedCandidate] = field(default_factory=list)
    legal_knowledge_api_consulted: bool = False
    classification: ClassificationResult | None = None


@dataclass(frozen=True, slots=True)
class AnalysisResult:
    """Summary returned by :func:`analyze_contract` (design.md §6 — ``analyze``).

    - ``analysis_id`` — a unique id identifying this analysis run (surfaced by
      ``POST /contracts/{id}/analyze``).
    - ``contract_id`` — the analyzed Contract_Document.
    - ``status`` — ``"completed"`` once every Clause has a Finding.
    - ``finding_ids`` — the persisted Finding ids, one per Clause, in Clause
      order.
    - ``clauses_total`` / ``clauses_failed`` — how many Clauses were evaluated
      and how many produced an *error* Finding (Kebutuhan 12.4).
    """

    analysis_id: uuid.UUID
    contract_id: uuid.UUID
    status: str
    finding_ids: list[uuid.UUID] = field(default_factory=list)
    clauses_total: int = 0
    clauses_failed: int = 0


# ---------------------------------------------------------------------------
# Default production seams
# ---------------------------------------------------------------------------


def _regulation_label(doc: RegulationDocument) -> str:
    """Human-readable identity of a Regulation_Document for the LLM evidence.

    A regional regulation carries its issuing region ("Perda Kabupaten X ...")
    so the judge sees where it applies.
    """
    wilayah = (getattr(doc, "wilayah", None) or "").strip()
    jenis = f"{doc.jenis_peraturan} {wilayah}" if wilayah else f"{doc.jenis_peraturan}"
    label = f"{jenis} Nomor {doc.nomor} Tahun {doc.tahun} tentang {doc.judul}"
    # Dates and amendment status let the judge apply lex posterior and avoid
    # reasoning on a Pasal whose wording has been amended.
    tanggal = getattr(doc, "tanggal_berlaku", None)
    if isinstance(tanggal, datetime.date) and tanggal.year > 1900:
        label += f"; berlaku sejak {tanggal.isoformat()}"
    if str(getattr(doc, "status", "") or "") == RegulationStatus.DIUBAH.value:
        note = (getattr(doc, "status_note", None) or "").strip()
        label += f"; STATUS: DIUBAH{f' - {note}' if note else ''}; teks ini bukan bunyi yang berlaku"
    return label


_AYAT_REF = re.compile(r"dimaksud\s+pada\s+ayat\s*\((\d+)\)", re.IGNORECASE)


def _with_referenced_ayat(session: Session, c: Candidate) -> str:
    """Prepend the same-Pasal ayat a chunk refers to ("dimaksud pada ayat (1)").

    An ayat is indexed on its own, so e.g. UU 27/2026 Pasal 82 ayat (2) ("jangka
    waktu ... sebagaimana dimaksud pada ayat (1) paling lama 2 tahun") loses the
    subject (PKWT) that only ayat (1) names; the judge then fails to apply it to
    a PKWT clause. Best-effort: returns the original text on any failure.
    """
    refs = sorted({m.group(1) for m in _AYAT_REF.finditer(c.text or "")})
    own = (c.ayat or "").strip("() ")
    refs = [r for r in refs if r != own]
    if not refs or c.source_type is not IndexSourceType.REGULATION_DOCUMENT:
        return c.text
    try:
        rows = session.execute(
            select(Chunk.ayat, Chunk.text).where(
                Chunk.source_id == c.source_id,
                Chunk.pasal == c.pasal,
                Chunk.ayat.in_([f"({r})" for r in refs] + refs),
            )
        ).all()
    except Exception:  # noqa: BLE001 - context is optional
        logger.warning("Gagal memuat ayat rujukan untuk evidence", exc_info=True)
        return c.text
    if not rows:
        return c.text
    ctx = " ".join(
        f"(konteks ayat {(a or '').strip('() ')}: {(tx or '').strip()})" for a, tx in rows
    )
    return f"{ctx} {c.text}"

#: Prefix of a Legal_Article evidence label; the judge prompt keys on it.
ARTICLE_LABEL_PREFIX = "ARTIKEL HUKUM (bukan peraturan; hanya bukti pendukung, jangan dikutip)"


def _with_article_identity(session: Session, candidates: list[Candidate]) -> list[Candidate]:
    """Label Legal_Article chunks so the judge treats them as supporting only.

    A manually uploaded article is commentary, not law: it may inform the
    judge's reasoning but must never be the conflicting/supporting provision
    (Kebutuhan 14.3). Chunks of an article that no longer exists are dropped.
    """
    art_ids = {
        c.source_id for c in candidates if c.source_type is IndexSourceType.LEGAL_ARTICLE
    }
    if not art_ids:
        return candidates
    try:
        arts = {
            a.id: a
            for a in session.query(LegalArticle).filter(LegalArticle.id.in_(art_ids)).all()
        }
    except Exception:  # noqa: BLE001 - enrichment is best-effort, never fatal
        logger.warning("Gagal memuat identitas artikel untuk evidence", exc_info=True)
        return [c for c in candidates if c.source_type is not IndexSourceType.LEGAL_ARTICLE]
    out: list[Candidate] = []
    for c in candidates:
        if c.source_type is not IndexSourceType.LEGAL_ARTICLE:
            out.append(c)
            continue
        art = arts.get(c.source_id)
        if art is None:
            continue
        meta = ", ".join(
            x for x in (art.judul, art.sumber, str(art.tahun) if art.tahun else "") if x
        )
        out.append(replace(c, text=f"[{ARTICLE_LABEL_PREFIX}: {meta}] {c.text}"))
    return out


def _with_regulation_identity(
    session: Session,
    candidates: list[Candidate],
    jurisdiction: ContractJurisdiction | None = None,
) -> list[Candidate]:
    """Prefix each regulation chunk's text with its regulation identity.

    A chunk only carries its Pasal/Ayat; without the regulation's Jenis / Nomor
    / Tahun the risk judge cannot name the conflicting provision (Kebutuhan
    13.2), so the Citation guardrail would have nothing to resolve. The chunk id
    (and so ``used_chunk_refs``) is unchanged.

    With a ``jurisdiction``, a regional regulation (Perda) outside the contract
    parties' domicile is dropped from the evidence, so it can be neither judged
    on nor cited.

    Legal_Article chunks are labelled as non-normative supporting material
    (see :func:`_with_article_identity`).
    """
    candidates = _with_article_identity(session, candidates)
    reg_ids = {
        c.source_id
        for c in candidates
        if c.source_type is IndexSourceType.REGULATION_DOCUMENT
    }
    if not reg_ids:
        return candidates
    try:
        docs = {
            doc.id: doc
            for doc in session.query(RegulationDocument)
            .filter(RegulationDocument.id.in_(reg_ids))
            .all()
        }
    except Exception:  # noqa: BLE001 - enrichment is best-effort, never fatal
        logger.warning("Gagal memuat identitas regulasi untuk evidence", exc_info=True)
        return candidates
    enriched: list[Candidate] = []
    dropped = 0
    for c in candidates:
        doc = docs.get(c.source_id)
        if doc is None:
            enriched.append(c)
            continue
        # A Dicabut (revoked) regulation is excluded from new analysis (Kebutuhan
        # 2.5, 2.6): the judge must not reason on, or cite, law no longer in force.
        if str(getattr(doc, "status", "") or "") == RegulationStatus.DICABUT.value:
            dropped += 1
            continue
        if jurisdiction is not None and not jurisdiction.allows_record(doc):
            dropped += 1
            continue
        body = _with_referenced_ayat(session, c)
        enriched.append(replace(c, text=f"[{_regulation_label(doc)}] {body}"))
    if dropped:
        logger.info(
            "Evidence: %d chunk dibuang (peraturan dicabut / peraturan daerah di luar domisili)",
            dropped,
        )
    return enriched


#: Marker that separates the clause text from the contract outline in the text
#: handed to the risk judge (the judge prompt explains it).
CONTEXT_MARKER = "\n\n=== KONTEKS KONTRAK (bukan bagian klausa; jangan dinilai) ==="


def _contract_outline(clause: Clause) -> str:
    """Contract title + the heading of every other Clause, for the judge.

    Judging one Clause in isolation makes the model report standard elements as
    missing even when another Pasal covers them (e.g. "no force majeure clause"
    while Pasal 9 is Force Majeure). Best-effort: returns "" if the contract or
    its Clauses cannot be loaded.
    """
    try:
        contract = getattr(clause, "contract", None)
        siblings = list(getattr(contract, "clauses", None) or [])
    except Exception:  # noqa: BLE001 - context is optional
        return ""
    if len(siblings) < 2:
        return ""
    lines: list[str] = []
    for other in siblings:
        text = (getattr(other, "text", "") or "").strip()
        if not text:
            continue
        head = " ".join(text.splitlines()[:2])[:100]
        mark = "  <- klausa yang dinilai" if other.id == clause.id else ""
        lines.append(f"- {head}{mark}")
    if not lines:
        return ""
    return CONTEXT_MARKER + "\nDaftar pasal dalam kontrak yang sama:\n" + "\n".join(lines[:40])


def _judge_context(clause: Clause, jurisdiction: ContractJurisdiction | None) -> str:
    """Contract outline plus, when known, the parties' domicile for the judge."""
    outline = _contract_outline(clause)
    if jurisdiction is None:
        return outline
    note = jurisdiction.describe()
    return f"{outline}\n{note}" if outline else f"{CONTEXT_MARKER}\n{note}"


def _default_retriever(
    session: Session, jurisdiction: ContractJurisdiction | None = None
) -> ClauseRetriever:
    """Build the default retriever over the request ``Session`` (Kebutuhan 5.7).

    With a ``jurisdiction``, regional regulations outside the parties' domicile
    are removed from the retrieved evidence.
    """

    def _retrieve(clause_text: str, k: int) -> list[Candidate]:
        candidates = retrieve(clause_text, k, session=session)
        return _with_regulation_identity(session, candidates, jurisdiction)

    return _retrieve


#: How many reranked candidates are kept as evidence for the risk judge.
RERANK_TOP_N = 10


def _default_reranker() -> ClauseReranker:
    """Build the default reranker using the deployment-mode cross-encoder (12.2).

    The Vertex AI / Ollama cross-encoders are not wired yet and raise
    :class:`RerankingError`. Rather than failing every Clause, fall back to the
    hybrid-retrieval order (``combined_score``), which is already a relevance
    ranking.
    """

    def _rerank(clause_text: str, candidates: list[Candidate]) -> list[RankedCandidate]:
        try:
            ranked = rerank(clause_text, candidates)
        except RerankingError:
            ranked = [
                RankedCandidate(candidate=c, rerank_score=c.combined_score)
                for c in sorted(candidates, key=lambda c: c.combined_score, reverse=True)
            ]
        return ranked[:RERANK_TOP_N]

    return _rerank


def _default_fetcher(session: Session) -> ClauseFetcher | None:
    """Build a live Aturan.org MCP clause fetcher when configured, else ``None``.

    Imported lazily to avoid a module import cycle and to keep the network
    adapter out of the import path for offline runs. Any failure to build the
    client (no config, missing key, import error) yields ``None`` so analysis
    proceeds on the existing Knowledge_Base without an external call.
    """
    try:
        from app.services.legal_knowledge_mcp_factory import build_clause_fetcher

        return build_clause_fetcher(session)
    except Exception:  # noqa: BLE001 - never let MCP wiring break analysis
        return None


def _default_classifier(
    provider: RiskJudgmentProvider | None = None,
) -> ClauseClassifier:
    """Build the default risk classifier (Task 16.1; Kebutuhan 13.1–13.6).

    Delegates to :func:`app.services.risk_classification.classify`, which uses
    the deployment-mode LLM judgement provider unless ``provider`` is supplied.
    Tests inject a classifier (or a deterministic ``provider``) so no live model
    is required.
    """

    def _classify(
        clause_text: str, evidence: list[RankedCandidate]
    ) -> ClassificationResult:
        return classify(clause_text, evidence, provider=provider)

    return _classify


# ---------------------------------------------------------------------------
# Core: evaluate a single Clause (one Finding per Clause)
# ---------------------------------------------------------------------------


def evaluate_clause(
    clause: Clause,
    *,
    retriever: ClauseRetriever,
    reranker: ClauseReranker,
    classifier: ClauseClassifier | None = None,
    fetcher: ClauseFetcher | None = None,
    k: int = DEFAULT_K,
    jurisdiction: ContractJurisdiction | None = None,
) -> ClauseFinding:
    """Evaluate one Clause and return its single Finding (Kebutuhan 12.1, 12.3, 12.4).

    ``jurisdiction`` (the contract parties' domicile) keeps out-of-region
    regional regulations from being read via the Legal_Knowledge_API and tells
    the judge where the parties are domiciled. Evidence filtering itself happens
    in the retriever (see :func:`_default_retriever`).

    Runs the clause-by-clause RAG pipeline for ``clause`` (design.md §6):

    1. **Retrieve** up to ``k`` (≤50) candidate chunks for the Clause text via
       ``retriever`` (Kebutuhan 5.7).
    2. **Rerank** them with ``reranker`` (the Reranking_Engine cross-encoder)
       and keep the reordered list (Kebutuhan 12.2). Every kept candidate's
       :func:`chunk_ref` is recorded in ``used_chunk_refs`` (Kebutuhan 12.3).
    3. **Optionally** consult the Legal_Knowledge_API via ``fetcher`` (when
       supplied). A fetch that falls back (``FetchResult.fallback``) is
       non-fatal and simply leaves ``legal_knowledge_api_consulted=False``
       (Kebutuhan 3.6).

    4. **Classify** the Clause's risk from the reranked evidence via
       ``classifier`` (risk classification, Task 16.1): the returned
       Risk_Classification is the Finding's ``risk_classification`` and its
       ``no_legal_basis`` flag is carried onto the Finding (Kebutuhan 13.1–13.6,
       13.5). When no evidence was retrieved, the classifier returns a
       ``Yellow_Flag`` with ``no_legal_basis=True`` — the Clause is never cleared
       (``Green_Flag``) without a legal basis (Kebutuhan 13.5).

    **Failure isolation (Kebutuhan 12.4):** any exception raised by a pipeline
    step is caught here and converted into an *error* Finding
    (``evaluation_error=True``, ``no_legal_basis=True``, empty evidence, a short
    content-free ``error_detail``) rather than propagating. This guarantees the
    caller (:func:`analyze_contract`) always gets exactly one Finding for the
    Clause and can continue with the rest, preserving prior Findings.
    """
    clause_text = (clause.text or "").strip()
    classifier = classifier or _default_classifier()

    try:
        if not clause_text:
            # An empty Clause cannot be grounded; record a no-basis Finding
            # rather than querying with an empty string. Risk classification over
            # empty evidence yields Yellow_Flag + no_legal_basis (Kebutuhan 13.5).
            empty_result = classifier(clause_text, [])
            return ClauseFinding(
                clause_id=clause.id,
                risk_classification=empty_result.risk_classification,
                used_chunk_refs=[],
                no_legal_basis=empty_result.no_legal_basis,
                classification=empty_result,
            )

        # 1. Optional Legal_Knowledge_API consultation (Kebutuhan 3.2, 3.6).
        #    Runs *before* retrieval: the default fetcher reads the discovered
        #    Pasal and indexes them into the Knowledge_Base, so the retrieval
        #    below can ground this Clause on them (Kebutuhan 3.4, 3.13).
        consulted = False
        if fetcher is not None:
            context = ClauseContext(
                text=clause_text,
                clause_type=clause.clause_type,
                clause_id=str(clause.id),
                candidate_filter=(
                    jurisdiction.allows_candidate if jurisdiction is not None else None
                ),
                region_hint=(
                    jurisdiction.regional_query_hint() if jurisdiction is not None else None
                ),
            )
            fetch_result = fetcher(context)
            # A None result means "not consulted"; a fallback result means the
            # external service was unavailable and we continue on existing KB.
            consulted = fetch_result is not None and not fetch_result.fallback

        # 2. Retrieve ≤50 candidates (Kebutuhan 5.7).
        candidates = retriever(clause_text, k)

        # 3. Rerank; the reranked list drives the evidence refs (Kebutuhan 12.2, 12.3).
        ranked = reranker(clause_text, candidates) if candidates else []
        used_refs = [chunk_ref(r.candidate) for r in ranked]

        # 4. Classify the Clause's risk from the reranked evidence (Task 16.1;
        #    Kebutuhan 13.1–13.6). With no evidence the classifier returns
        #    Yellow_Flag + no_legal_basis, so the Clause is never silently
        #    cleared (Green_Flag) without a legal basis (Kebutuhan 13.5).
        #    The judge also gets the contract outline so it does not report as
        #    "missing" something another Pasal already covers.
        classification = classifier(
            clause_text + _judge_context(clause, jurisdiction), ranked
        )

        return ClauseFinding(
            clause_id=clause.id,
            risk_classification=classification.risk_classification,
            used_chunk_refs=used_refs,
            no_legal_basis=classification.no_legal_basis,
            ranked_candidates=ranked,
            legal_knowledge_api_consulted=consulted,
            classification=classification,
        )
    except Exception as exc:  # noqa: BLE001 — isolate *any* per-Clause failure (12.4)
        # Evaluating this Clause failed. Record an error Finding and let the
        # caller continue with the remaining Clauses (Kebutuhan 12.4). The detail
        # names the error type only (content-free), never the clause content.
        # Log the cause server-side; without it the failure is invisible.
        logger.warning(
            "Evaluasi klausa %s gagal: %s: %s",
            clause.id,
            type(exc).__name__,
            str(exc)[:300],
        )
        return ClauseFinding(
            clause_id=clause.id,
            risk_classification=ERROR_RISK_CLASSIFICATION,
            used_chunk_refs=[],
            evaluation_error=True,
            no_legal_basis=True,
            error_detail=type(exc).__name__,
        )


# ---------------------------------------------------------------------------
# Orchestration: analyze a whole Contract_Document
# ---------------------------------------------------------------------------


def _actor_for(user: AuthenticatedUser | None) -> Actor:
    """Build an Audit_Log :class:`Actor` for the analysis run.

    Attributes the run to the triggering User when known (id + first role),
    falling back to the Analysis_Engine component actor for an
    engine-initiated/automated run. Mirrors the helper pattern used across the
    other services.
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


def _persist_finding(session: Session, result: ClauseFinding) -> Finding:
    """Create (or replace) the single Finding row for a Clause (Kebutuhan 12.1).

    Exactly one Finding exists per Clause (``UNIQUE(clause_id)``). Re-analysing a
    Clause replaces its prior Finding so a re-run does not violate the
    constraint and the latest evaluation wins; Citations cascade-delete with the
    replaced Finding. The Finding records the provisional/error risk, the
    evidence refs, and the error/no-basis flags.
    """
    existing = (
        session.query(Finding).filter(Finding.clause_id == result.clause_id).one_or_none()
    )
    if existing is not None:
        session.delete(existing)
        session.flush()

    finding = Finding(
        clause_id=result.clause_id,
        risk_classification=result.risk_classification.value,
        no_legal_basis=result.no_legal_basis,
        evaluation_error=result.evaluation_error,
        used_chunk_refs=list(result.used_chunk_refs),
    )
    session.add(finding)
    session.flush()  # obtain the server-generated id
    return finding


def analyze_contract(
    session: Session,
    *,
    contract_id: uuid.UUID,
    user: AuthenticatedUser | None = None,
    retriever: ClauseRetriever | None = None,
    reranker: ClauseReranker | None = None,
    classifier: ClauseClassifier | None = None,
    fetcher: ClauseFetcher | None = None,
    k: int = DEFAULT_K,
) -> AnalysisResult:
    """Analyze a Contract_Document clause by clause (Kebutuhan 12.1, 12.3, 12.4).

    Loads the Contract_Document and its segmented Clauses (in ``order_index``
    order) and evaluates each Clause with :func:`evaluate_clause`, persisting
    **exactly one Finding per Clause** (Kebutuhan 12.1). Each Finding references
    every reranked chunk used (Kebutuhan 12.3).

    **Failure isolation (Kebutuhan 12.4):** each Clause is evaluated and its
    Finding committed within its own transaction boundary. ``evaluate_clause``
    already converts a pipeline failure into an error Finding, and the per-Clause
    commit means a later Clause's problem can never roll back the Findings of the
    Clauses already evaluated — previously produced Findings are preserved and
    processing continues with the remaining Clauses.

    Records an ``analysis.started`` Audit_Log entry when the run begins and an
    ``analysis.completed`` entry (with the total / failed counts) when it
    finishes (Kebutuhan 22).

    Raises :class:`ContractNotFoundError` when the contract does not exist and
    :class:`ContractNotParsedError` when it has no segmented Clauses to analyze
    (nothing to evaluate — an empty analysis must not look "done").

    ``retriever`` / ``reranker`` / ``classifier`` default to production seams over
    ``session``, the deployment-mode cross-encoder, and the deployment-mode LLM
    risk judge; ``fetcher`` is optional (Legal_Knowledge_API is only consulted
    when supplied). Tests inject them.
    """
    contract = session.get(ContractDocument, contract_id)
    if contract is None:
        raise ContractNotFoundError(contract_id)

    clauses: list[Clause] = list(contract.clauses)
    if not clauses:
        raise ContractNotParsedError(contract_id)

    retriever = retriever or _default_retriever(session)
    reranker = reranker or _default_reranker()
    classifier = classifier or _default_classifier()
    # Consult the Legal_Knowledge_API (Aturan.org MCP) only when it is
    # configured; otherwise analysis runs on the existing Knowledge_Base
    # (Kebutuhan 3 — opt-in). Any build failure is non-fatal: skip consultation.
    if fetcher is None:
        fetcher = _default_fetcher(session)

    analysis_id = uuid.uuid4()

    # Mark the run as started and record it (Kebutuhan 22). Moving the contract
    # to "Sedang Berjalan" reflects that analysis is in progress.
    contract.review_status = ReviewStatus.SEDANG_BERJALAN.value
    append(
        session,
        AuditLogEntry(
            event_type=_ANALYSIS_STARTED_EVENT,
            actor=_actor_for(user),
            resource_ref=f"contract_document:{contract_id}",
            new_value={
                "analysis_id": str(analysis_id),
                "clauses_total": len(clauses),
            },
        ),
    )
    session.commit()

    finding_ids: list[uuid.UUID] = []
    failed = 0

    for clause in clauses:
        # Each Clause is evaluated and persisted in its own transaction so a
        # failure on a later Clause cannot roll back earlier Findings (12.4).
        try:
            result = evaluate_clause(
                clause,
                retriever=retriever,
                reranker=reranker,
                classifier=classifier,
                fetcher=fetcher,
                k=k,
            )
            finding = _persist_finding(session, result)
            session.commit()
        except Exception:  # noqa: BLE001 — a persistence failure must not abort the run
            # Even if persisting the (non-error) result failed, isolate it:
            # roll back this Clause only, record a minimal error Finding, and
            # keep going so prior Findings are preserved (Kebutuhan 12.4).
            session.rollback()
            error_result = ClauseFinding(
                clause_id=clause.id,
                risk_classification=ERROR_RISK_CLASSIFICATION,
                used_chunk_refs=[],
                evaluation_error=True,
                no_legal_basis=True,
                error_detail="persistence_error",
            )
            finding = _persist_finding(session, error_result)
            session.commit()
            result = error_result

        finding_ids.append(finding.id)
        if result.evaluation_error:
            failed += 1

    # Record completion (Kebutuhan 22). The contract's review lifecycle is
    # advanced by the review/validation workflow (Task 22), not here, so we only
    # log the completion of the analysis run itself.
    append(
        session,
        AuditLogEntry(
            event_type=_ANALYSIS_COMPLETED_EVENT,
            actor=_actor_for(user),
            resource_ref=f"contract_document:{contract_id}",
            new_value={
                "analysis_id": str(analysis_id),
                "clauses_total": len(clauses),
                "clauses_failed": failed,
                "findings": len(finding_ids),
            },
        ),
    )
    session.commit()

    return AnalysisResult(
        analysis_id=analysis_id,
        contract_id=contract_id,
        status="completed",
        finding_ids=finding_ids,
        clauses_total=len(clauses),
        clauses_failed=failed,
    )


__all__ = [
    "ERROR_RISK_CLASSIFICATION",
    "PROVISIONAL_RISK_CLASSIFICATION",
    "AnalysisResult",
    "ClauseClassifier",
    "ClauseFetcher",
    "ClauseFinding",
    "ClauseReranker",
    "ClauseRetriever",
    "ContractNotFoundError",
    "ContractNotParsedError",
    "analyze_contract",
    "chunk_ref",
    "evaluate_clause",
]
