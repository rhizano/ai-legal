"""Document_Category & storage-location recommendation (Task 13.1).

This module implements the *recommendation* slice of the *Document
Classification & Storage Recommendation* component (design.md §13,
Kebutuhan 10). When a Contract_Document is ingested it recommends **exactly
one** :class:`~app.models.document_category.DocumentCategory` from the
configured taxonomy, together with the library storage location mapped to that
category and a 0–100% confidence score. When confidence falls **below 70%** the
document is flagged for manual review and **no** Document_Category is assigned
automatically.

Requirements covered (Task 13.1)
--------------------------------
- **Kebutuhan 10.1** — recommend **exactly one** Document_Category from the
  configured taxonomy based on the Contract_Document's content and metadata.
- **Kebutuhan 10.2** — recommend the library storage location mapped to that
  Document_Category (``DocumentCategory.storage_location_mapping``).
- **Kebutuhan 10.3** — include a confidence score in the range 0–100%.
- **Kebutuhan 10.4** — when confidence < 70%, flag the Contract_Document for
  manual review and do **not** auto-assign a Document_Category.

Scope boundary (Task 13.1 vs 13.2)
----------------------------------
Task 13.1 is the recommendation + an orchestration helper that records the
recommendation onto a Contract_Document (confidence/needs_manual_review always;
category/storage only when confidence ≥ threshold) and audits it. Applying a
*User's* accept/correct choice and configuring the taxonomy are Task 13.2
(``PATCH /contracts/{id}/category`` and the ``/taxonomy/categories`` endpoints);
they are deliberately NOT implemented here.

Approach: deterministic keyword heuristic behind a seam
-------------------------------------------------------
Mirroring the clause-type classifier (Task 12.2,
:mod:`app.services.clause_classification`), the recommender is a
**deterministic, bilingual (Indonesian + English) keyword heuristic** — the
simplest fully-testable, DB-/network-free approach that yields identical output
for identical input. It is exposed behind a :class:`DocumentClassifier` seam:

- :class:`HeuristicDocumentClassifier` — the deterministic default, offline.
- :class:`VertexAIDocumentClassifier` — LLM placeholder; it raises
  :class:`DocumentClassificationError` until a real client is wired so an
  LLM-backed path can never be used accidentally without network access.

:func:`get_document_classifier` picks a classifier from the active deployment
mode but, because no LLM client is wired yet, defaults to the heuristic so the
pipeline runs offline and in tests.

Taxonomy input
--------------
The taxonomy is injected rather than read from the database so the pure
recommendation stays DB-free and testable. A :class:`TaxonomyCategory`
(``name`` + ``storage_location``) is a lightweight projection of the
:class:`~app.models.document_category.DocumentCategory` ORM row; callers can
build it from configured rows or from :data:`DEFAULT_TAXONOMY` (the example
taxonomy from Kebutuhan 10: NDA, Perjanjian Kerja Sama, Perjanjian Pengadaan,
Perjanjian Sewa).

Confidence model
----------------
Confidence is derived deterministically from keyword evidence and is always in
[0, 100] (Kebutuhan 10.3). The winning category's keyword hit-count is mapped to
a bounded score, with a margin bonus when it clearly out-scores the runner-up
and a penalty when the top two are close (an ambiguous document should land
below the 70% threshold so it is routed to manual review — Kebutuhan 10.4). No
keyword evidence at all ⇒ confidence 0 ⇒ manual review.

Environment note
----------------
PostgreSQL is not available in this environment. The pure recommender is fully
exercised offline; the orchestration helper is exercised with a fake session
plus the shared :func:`app.services.audit_log.append` write path, mirroring the
Task 9.1 / 10.2 test style. The production DB path is written but only exercised
against a live database in integration.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.services.audit_log import Actor, AuditLogEntry, append

#: Confidence threshold (percent). A recommendation whose confidence is strictly
#: below this routes the Contract_Document to manual review and suppresses the
#: automatic Document_Category assignment (Kebutuhan 10.4).
MANUAL_REVIEW_THRESHOLD: float = 70.0

#: Audit event type recorded when a recommendation is applied to a document.
EVENT_CATEGORY_RECOMMENDED = "contract.category_recommended"

#: Component recorded as the Audit_Log actor (the recommendation is produced by
#: the System, not a User; a User's accept/correct is Task 13.2).
_ACTOR_COMPONENT = "Document_Classification"


class DocumentClassificationError(RuntimeError):
    """Raised when a document classifier cannot produce a recommendation.

    The heuristic classifier never raises (it always returns a result, falling
    back to confidence 0 when there is no evidence); the LLM placeholders raise
    this until wired, so a caller that opts into an LLM classifier without
    network access fails loudly rather than silently mis-recommending.
    """


@dataclass(frozen=True, slots=True)
class TaxonomyCategory:
    """A configured Document_Category projected for recommendation (Kebutuhan 10.1, 10.2).

    DB-free projection of a :class:`~app.models.document_category.DocumentCategory`
    row carrying exactly what the recommender needs: the category ``name`` and
    the library ``storage_location`` it maps to
    (``DocumentCategory.storage_location_mapping``).
    """

    name: str
    storage_location: str


@dataclass(frozen=True, slots=True)
class RecommendationResult:
    """Outcome of :func:`recommend_category` (Kebutuhan 10.1–10.4).

    - ``document_category`` — the recommended category name, or ``None`` when
      confidence < threshold (Kebutuhan 10.4) or no candidate matched. This is
      the value that may be auto-assigned.
    - ``storage_location`` — the library location mapped to the recommended
      category (Kebutuhan 10.2), or ``None`` under the same conditions.
    - ``confidence`` — the 0–100% confidence score (Kebutuhan 10.3), always set
      even when the category is suppressed, so the UI can show how close the
      document was to the threshold.
    - ``needs_manual_review`` — ``True`` iff ``confidence`` is below the
      threshold (Kebutuhan 10.4).
    - ``suggested_category`` / ``suggested_storage_location`` — the best-guess
      category/location even when suppressed, so a manual reviewer sees what the
      System leaned toward without it being auto-applied. ``None`` only when no
      candidate matched at all.
    """

    confidence: float
    needs_manual_review: bool
    document_category: str | None = None
    storage_location: str | None = None
    suggested_category: str | None = None
    suggested_storage_location: str | None = None


# ---------------------------------------------------------------------------
# Default example taxonomy (Kebutuhan 10 — NDA, Perjanjian Kerja Sama,
# Perjanjian Pengadaan, Perjanjian Sewa) with illustrative library locations.
# ---------------------------------------------------------------------------
DEFAULT_TAXONOMY: tuple[TaxonomyCategory, ...] = (
    TaxonomyCategory(name="NDA", storage_location="library/nda"),
    TaxonomyCategory(
        name="Perjanjian Kerja Sama", storage_location="library/kerja-sama"
    ),
    TaxonomyCategory(
        name="Perjanjian Pengadaan", storage_location="library/pengadaan"
    ),
    TaxonomyCategory(name="Perjanjian Sewa", storage_location="library/sewa"),
)

# ---------------------------------------------------------------------------
# Keyword lexicon (Indonesian + English) keyed by canonical category name.
# ---------------------------------------------------------------------------
#
# Keyed by the category *name* (not an enum) because the taxonomy is configured
# data, not a fixed enum. A configured category whose name is not in this lexicon
# simply has no keyword evidence (contributes zero hits) — it can still win via
# the fallback below if nothing else matches, but normally scores zero. Phrases
# are matched case-insensitively on word boundaries (see ``_count_hits``).
_CATEGORY_KEYWORDS: dict[str, tuple[str, ...]] = {
    "NDA": (
        "nda",
        "non-disclosure",
        "non disclosure",
        "nondisclosure",
        "kerahasiaan",
        "informasi rahasia",
        "perjanjian kerahasiaan",
        "confidentiality agreement",
        "confidential information",
    ),
    "Perjanjian Kerja Sama": (
        "perjanjian kerja sama",
        "kerja sama",
        "kerjasama",
        "kolaborasi",
        "usaha patungan",
        "joint venture",
        "cooperation agreement",
        "collaboration",
        "kemitraan",
        "partnership",
    ),
    "Perjanjian Pengadaan": (
        "pengadaan",
        "perjanjian pengadaan",
        "pembelian barang",
        "pengadaan barang",
        "pengadaan jasa",
        "pemasok",
        "vendor",
        "procurement",
        "purchase agreement",
        "supply agreement",
        "pesanan pembelian",
        "purchase order",
    ),
    "Perjanjian Sewa": (
        "sewa",
        "perjanjian sewa",
        "sewa menyewa",
        "menyewa",
        "penyewa",
        "pemberi sewa",
        "lease",
        "lease agreement",
        "tenancy",
        "rental",
        "rent",
    ),
}


def _count_hits(text_lower: str, keywords: tuple[str, ...]) -> int:
    """Count how many of ``keywords`` occur in ``text_lower`` on word boundaries.

    ``text_lower`` is expected to be already lower-cased by the caller. Each
    keyword only counts when it appears as a whole word/phrase, not as a
    substring of an unrelated word.
    """
    hits = 0
    for keyword in keywords:
        pattern = r"\b" + re.escape(keyword) + r"\b"
        if re.search(pattern, text_lower):
            hits += 1
    return hits


def _confidence_from_scores(top: int, runner_up: int) -> float:
    """Map keyword hit-counts to a bounded 0–100 confidence (Kebutuhan 10.3).

    Deterministic model designed so that an ambiguous document (top category
    barely ahead of the runner-up) lands below the manual-review threshold
    (Kebutuhan 10.4), while a document with clear, distinctive evidence scores
    high:

    - No evidence (``top == 0``) ⇒ 0.0.
    - Base score grows with the number of distinct keyword hits for the winner,
      saturating so three or more strong hits already read as confident.
    - A separation bonus rewards the winner clearly out-scoring the runner-up;
      a near-tie (``margin == 0``, i.e. two categories equally matched) is
      penalised so it drops below the threshold.

    The result is always clamped to [0, 100].
    """
    if top <= 0:
        return 0.0

    # Base: 55 for a single hit, +20 per extra hit, saturating around 95.
    base = 55.0 + 20.0 * (top - 1)
    base = min(base, 95.0)

    margin = top - runner_up
    if margin <= 0:
        # Two categories tied on evidence → genuinely ambiguous. Pull well below
        # the threshold so it is routed to manual review (Kebutuhan 10.4).
        separation = -30.0
    elif margin == 1:
        separation = 5.0
    else:
        separation = 15.0

    score = base + separation
    # Clamp to the required 0–100 range (Kebutuhan 10.3).
    return max(0.0, min(100.0, score))


@runtime_checkable
class DocumentClassifier(Protocol):
    """Recommends exactly one category from a taxonomy for a document (Kebutuhan 10.1).

    Implementations MUST return a :class:`RecommendationResult` for any input,
    using confidence 0 (and ``needs_manual_review=True``) when there is no
    evidence. An implementation MAY raise :class:`DocumentClassificationError`
    when structurally unable to run (e.g. an unwired LLM provider); the heuristic
    default never raises.
    """

    def recommend(
        self, text: str, taxonomy: tuple[TaxonomyCategory, ...], threshold: float
    ) -> RecommendationResult:
        """Return the single best category recommendation for ``text``."""
        ...


class HeuristicDocumentClassifier:
    """Deterministic, offline, bilingual keyword recommender (MVP default).

    Scores every configured category by the number of its keyword phrases
    present in the document text and picks the highest-scoring one, breaking
    ties by the taxonomy's given order (stable, deterministic). The winner's
    score and the runner-up's score drive a bounded confidence
    (:func:`_confidence_from_scores`). When confidence is below ``threshold`` the
    recommended ``document_category``/``storage_location`` are suppressed
    (``None``) and ``needs_manual_review`` is set (Kebutuhan 10.4), while the
    best guess is still exposed via ``suggested_*``. The classifier is pure:
    same input → same output, with no DB or network access.
    """

    def recommend(
        self, text: str, taxonomy: tuple[TaxonomyCategory, ...], threshold: float
    ) -> RecommendationResult:
        if not taxonomy:
            # Nothing to recommend from → always manual review, no suggestion.
            return RecommendationResult(
                confidence=0.0, needs_manual_review=True
            )

        text_lower = (text or "").lower()

        best: TaxonomyCategory | None = None
        best_score = 0
        runner_up_score = 0
        for category in taxonomy:
            keywords = _CATEGORY_KEYWORDS.get(category.name, ())
            score = _count_hits(text_lower, keywords)
            if score > best_score:
                # Current best becomes the runner-up (stable: first-seen wins ties).
                runner_up_score = best_score
                best = category
                best_score = score
            elif score > runner_up_score:
                runner_up_score = score

        if best is None or best_score == 0:
            # No keyword evidence anywhere → confidence 0, manual review,
            # and no suggestion to avoid implying a guess we do not have.
            return RecommendationResult(
                confidence=0.0, needs_manual_review=True
            )

        confidence = _confidence_from_scores(best_score, runner_up_score)
        needs_manual_review = confidence < threshold

        if needs_manual_review:
            # Suppress the automatic assignment but surface the best guess so a
            # manual reviewer sees what the System leaned toward (Kebutuhan 10.4).
            return RecommendationResult(
                confidence=confidence,
                needs_manual_review=True,
                document_category=None,
                storage_location=None,
                suggested_category=best.name,
                suggested_storage_location=best.storage_location,
            )

        return RecommendationResult(
            confidence=confidence,
            needs_manual_review=False,
            document_category=best.name,
            storage_location=best.storage_location,
            suggested_category=best.name,
            suggested_storage_location=best.storage_location,
        )


class VertexAIDocumentClassifier:
    """On-cloud LLM document classifier backed by Gemini / Vertex AI (placeholder).

    Mirrors :class:`app.services.clause_classification.VertexAIClauseClassifier`:
    the real client call is out of scope for the offline environment, so
    :meth:`recommend` raises :class:`DocumentClassificationError` until wired.
    """

    def __init__(self, settings: Settings | None = None) -> None:
        self._settings = settings if settings is not None else get_settings()

    def recommend(  # pragma: no cover - placeholder
        self, text: str, taxonomy: tuple[TaxonomyCategory, ...], threshold: float
    ) -> RecommendationResult:
        raise DocumentClassificationError(
            "VertexAIDocumentClassifier.recommend is not yet wired to a live "
            "Vertex AI endpoint; use HeuristicDocumentClassifier (the default) "
            "in environments without network access."
        )


# A single shared heuristic instance (stateless, so safe to reuse).
_DEFAULT_CLASSIFIER = HeuristicDocumentClassifier()


def get_document_classifier(settings: Settings | None = None) -> DocumentClassifier:
    """Return the document classifier.

    Dependency getter mirroring
    :func:`app.services.clause_classification.get_clause_classifier`. For the MVP
    the deterministic :class:`HeuristicDocumentClassifier` is returned because no
    LLM classifier client is wired yet; the ``settings`` argument is accepted so a
    later task can switch to :class:`VertexAIDocumentClassifier` here without
    touching callers.
    """
    _ = settings
    return _DEFAULT_CLASSIFIER


def recommend_category(
    contract_text: str,
    *,
    taxonomy: tuple[TaxonomyCategory, ...] = DEFAULT_TAXONOMY,
    classifier: DocumentClassifier | None = None,
    threshold: float = MANUAL_REVIEW_THRESHOLD,
) -> RecommendationResult:
    """Recommend exactly one Document_Category + storage location (Kebutuhan 10.1–10.4).

    Runs ``classifier`` (default: the deployment-mode classifier, i.e. the
    offline heuristic for the MVP) over ``contract_text`` against ``taxonomy`` and
    returns a :class:`RecommendationResult`:

    - exactly one recommended category + its mapped storage location when
      confidence ≥ ``threshold`` (Kebutuhan 10.1, 10.2);
    - a 0–100% confidence score in every case (Kebutuhan 10.3);
    - ``needs_manual_review=True`` with the category/location suppressed when
      confidence < ``threshold`` (Kebutuhan 10.4).

    ``threshold`` defaults to :data:`MANUAL_REVIEW_THRESHOLD` (70%). Pass an
    explicit ``classifier`` to override (e.g. in tests). This function is pure
    and DB-free.
    """
    active = classifier if classifier is not None else get_document_classifier()
    return active.recommend(contract_text or "", taxonomy, threshold)


@dataclass(frozen=True, slots=True)
class CategoryAssignment:
    """What :func:`apply_recommendation` recorded onto a Contract_Document.

    Exposes the resulting state so callers / tests can assert it without reading
    the ORM object back: the (possibly suppressed) ``document_category`` /
    ``storage_location`` actually assigned, the ``confidence`` stored, and
    whether the document was flagged for manual review.
    """

    confidence: float
    needs_manual_review: bool
    document_category: str | None = None
    storage_location: str | None = None


def apply_recommendation(
    session: Session,
    contract: object,
    recommendation: RecommendationResult,
    *,
    actor: Actor | None = None,
) -> CategoryAssignment:
    """Record a recommendation onto a Contract_Document and audit it (Task 13.1).

    Orchestration helper (not a User accept/correct — that is Task 13.2). On the
    given ``contract`` (a :class:`~app.models.contract_document.ContractDocument`
    or any object with the matching attributes, so it stays fake-session
    friendly) it sets:

    - ``category_confidence`` — always (the 0–100 score; Kebutuhan 10.3);
    - ``needs_manual_review`` — always (Kebutuhan 10.4);
    - ``document_category`` / ``storage_location`` — **only** when the
      recommendation was not flagged for manual review, i.e. confidence ≥
      threshold (Kebutuhan 10.4); otherwise they are left as ``None`` so no
      Document_Category is auto-assigned.

    It then appends one Audit_Log entry describing the recommendation and
    commits, within the caller's session — mirroring the Task 9.1 / 10.2
    transaction+audit contract. If any step raises, the caller's transaction is
    rolled back and nothing is persisted.

    ``actor`` defaults to the ``Document_Classification`` system component. The
    resulting state is returned as a :class:`CategoryAssignment`.
    """
    audit_actor = actor if actor is not None else Actor(component=_ACTOR_COMPONENT)

    previous = {
        "document_category": getattr(contract, "document_category", None),
        "storage_location": getattr(contract, "storage_location", None),
        "category_confidence": _as_float(
            getattr(contract, "category_confidence", None)
        ),
        "needs_manual_review": getattr(contract, "needs_manual_review", None),
    }

    # Confidence and the review flag are recorded unconditionally (Kebutuhan
    # 10.3, 10.4). The category/location are applied only when not flagged for
    # manual review (confidence ≥ threshold), so a low-confidence recommendation
    # never auto-assigns a Document_Category (Kebutuhan 10.4).
    contract.category_confidence = recommendation.confidence
    contract.needs_manual_review = recommendation.needs_manual_review
    if recommendation.needs_manual_review:
        contract.document_category = None
        contract.storage_location = None
    else:
        contract.document_category = recommendation.document_category
        contract.storage_location = recommendation.storage_location

    contract_id = getattr(contract, "id", None)
    append(
        session,
        AuditLogEntry(
            event_type=EVENT_CATEGORY_RECOMMENDED,
            actor=audit_actor,
            resource_ref=f"contract_document:{contract_id}",
            previous_value=previous,
            new_value={
                "document_category": contract.document_category,
                "storage_location": contract.storage_location,
                "category_confidence": recommendation.confidence,
                "needs_manual_review": recommendation.needs_manual_review,
                "suggested_category": recommendation.suggested_category,
                "suggested_storage_location": (
                    recommendation.suggested_storage_location
                ),
            },
        ),
    )
    session.commit()

    return CategoryAssignment(
        confidence=recommendation.confidence,
        needs_manual_review=recommendation.needs_manual_review,
        document_category=contract.document_category,
        storage_location=contract.storage_location,
    )


def _as_float(value: object) -> float | None:
    """Best-effort float coercion for an existing confidence value (for audit).

    ``category_confidence`` is stored as ``Numeric`` (Decimal) in PostgreSQL;
    coerce it to a plain float for the JSON audit snapshot, tolerating ``None``.
    """
    if value is None:
        return None
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


__all__ = [
    "DEFAULT_TAXONOMY",
    "EVENT_CATEGORY_RECOMMENDED",
    "MANUAL_REVIEW_THRESHOLD",
    "CategoryAssignment",
    "DocumentClassificationError",
    "DocumentClassifier",
    "HeuristicDocumentClassifier",
    "RecommendationResult",
    "TaxonomyCategory",
    "VertexAIDocumentClassifier",
    "apply_recommendation",
    "get_document_classifier",
    "recommend_category",
]
