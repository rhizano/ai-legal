"""Clause-type classification over segmented clauses (Task 12.2).

This module implements the *classification* slice of the Contract_Parser
component (design.md §5). Task 12.1 (``app.services.clause_segmentation``)
turned a parsed :class:`~app.services.document_tree.DocumentTree` into an ordered
partition of :class:`~app.services.clause_segmentation.ClauseSegment` — one per
Pasal, plus a leading preamble segment for pre-Pasal text. This module assigns
**exactly one** ``clause_type`` to each such segment (Kebutuhan 9.3) and
produces a DB-free :class:`ClassifiedClause` per segment, retaining *every*
segment — including those that classify as ``Unclassified`` (Kebutuhan 9.5).

Requirements covered (Task 12.2)
--------------------------------
- **Kebutuhan 9.3** — every Clause is given **exactly one** clause-type.
  :func:`classify_clause` returns a single :class:`~app.models.enums.ClauseType`
  member, and :func:`classify_segments` emits one :class:`ClassifiedClause` per
  input segment.
- **Kebutuhan 9.4** — when a clause matches a recognised category, it is
  classified as exactly one of ``Confidentiality``, ``Limitation of Liability``,
  ``Rights and Obligations``, ``Termination`` or ``Dispute Resolution``.
- **Kebutuhan 9.5** — when a clause cannot be classified into a recognised
  category it is given ``Unclassified`` and **retained** in the output
  (segmentation stays a complete partition: every segment in → every segment
  out, order preserved).

Approach: deterministic keyword heuristic (MVP) behind a seam
-------------------------------------------------------------
For the MVP the classifier is a **deterministic, bilingual (Indonesian +
English) keyword heuristic** — the simplest approach that is fully testable with
no database or network dependency, and that produces identical output for
identical input. It is exposed behind a :class:`ClauseClassifier` seam mirroring
the embedding-provider pattern in :mod:`app.services.embeddings`:

- :class:`HeuristicClauseClassifier` — the deterministic default, dependency-
  free and offline. Used everywhere unless overridden.
- :class:`VertexAIClauseClassifier` — LLM placeholder. It raises
  :class:`ClassificationError` until a real client is wired, so an LLM-backed
  classifier can never be used *accidentally* without network access.

:func:`get_clause_classifier` returns the heuristic because no LLM classifier
is wired yet, so the pipeline runs offline and in tests. A later task can swap
in an LLM classifier without changing callers.

Tie-break / precedence (deterministic)
---------------------------------------
A clause's text may contain keywords for more than one category (e.g. a
termination clause that also mentions confidentiality). To keep classification
**deterministic** and to assign *exactly one* type (Kebutuhan 9.3), the
heuristic scores every category by how many of its keywords occur in the text
and picks the highest score. Ties are broken by a fixed category precedence
(see :data:`_CATEGORY_PRECEDENCE`) rather than by dict/iteration order, so the
same text always yields the same type regardless of platform. A clause with no
category keyword at all scores zero everywhere and is ``Unclassified``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from app.config import Settings, get_settings
from app.models.enums import ClauseType
from app.services.clause_segmentation import ClauseSegment


class ClassificationError(RuntimeError):
    """Raised when a clause classifier cannot classify a text.

    The heuristic classifier never raises (it always returns a type, falling
    back to ``Unclassified``); the LLM placeholders raise this until wired, so
    a caller that opts into an LLM classifier without network access fails
    loudly rather than silently mislabelling clauses.
    """


# ---------------------------------------------------------------------------
# Keyword lexicon (Indonesian + English) per recognised category (Kebutuhan 9.4)
# ---------------------------------------------------------------------------
#
# Each recognised ClauseType maps to the keyword phrases that signal it. Phrases
# are matched case-insensitively on word boundaries (see ``_count_hits``) so
# "confidential" does not spuriously match inside another word. Both Indonesian
# and English phrasings are included because contracts in scope are Indonesian
# but frequently use English legal terms.
_CATEGORY_KEYWORDS: dict[ClauseType, tuple[str, ...]] = {
    ClauseType.CONFIDENTIALITY: (
        "kerahasiaan",
        "rahasia",
        "informasi rahasia",
        "confidential",
        "confidentiality",
        "non-disclosure",
        "non disclosure",
        "nondisclosure",
    ),
    ClauseType.LIMITATION_OF_LIABILITY: (
        "pembatasan tanggung jawab",
        "batasan tanggung jawab",
        "tanggung jawab terbatas",
        "ganti rugi terbatas",
        "limitation of liability",
        "limited liability",
        "liability cap",
        "indemnification",
    ),
    ClauseType.RIGHTS_AND_OBLIGATIONS: (
        "hak dan kewajiban",
        "hak dan tanggung jawab",
        "kewajiban para pihak",
        "rights and obligations",
        "rights and duties",
        "obligations of the parties",
    ),
    ClauseType.TERMINATION: (
        "pemutusan",
        "pengakhiran",
        "mengakhiri perjanjian",
        "berakhirnya perjanjian",
        "termination",
        "terminate",
    ),
    ClauseType.DISPUTE_RESOLUTION: (
        "penyelesaian sengketa",
        "penyelesaian perselisihan",
        "sengketa",
        "perselisihan",
        "arbitrase",
        "dispute resolution",
        "dispute",
        "arbitration",
        "governing law",
    ),
}

# Fixed precedence used to break ties when two categories score equally
# (Kebutuhan 9.3 — exactly one type, deterministically). Order reflects how
# strongly a keyword hit signals that category for contract clauses: the more
# specific / less ambiguous categories win over broader ones. This ordering is
# the single source of truth for both the heuristic and the tests.
_CATEGORY_PRECEDENCE: tuple[ClauseType, ...] = (
    ClauseType.CONFIDENTIALITY,
    ClauseType.LIMITATION_OF_LIABILITY,
    ClauseType.DISPUTE_RESOLUTION,
    ClauseType.TERMINATION,
    ClauseType.RIGHTS_AND_OBLIGATIONS,
)


def _count_hits(text_lower: str, keywords: tuple[str, ...]) -> int:
    """Count how many of ``keywords`` occur in ``text_lower``.

    Each keyword is matched case-insensitively on word boundaries so a keyword
    only counts as a hit when it appears as a whole word/phrase, not as a
    substring of an unrelated word. ``text_lower`` is expected to already be
    lower-cased by the caller (done once per clause).
    """
    hits = 0
    for keyword in keywords:
        pattern = r"\b" + re.escape(keyword) + r"\b"
        if re.search(pattern, text_lower):
            hits += 1
    return hits


@runtime_checkable
class ClauseClassifier(Protocol):
    """Assigns exactly one :class:`ClauseType` to a clause's text (Kebutuhan 9.3).

    Implementations MUST return a single :class:`ClauseType` member for any
    input, using :attr:`ClauseType.UNCLASSIFIED` when no recognised category
    applies (Kebutuhan 9.5). A classifier may raise
    :class:`ClassificationError` when it is structurally unable to run (e.g. an
    LLM provider without a wired endpoint); the heuristic default never raises.
    """

    def classify(self, text: str) -> ClauseType:
        """Return the single clause-type for ``text``."""
        ...


class HeuristicClauseClassifier:
    """Deterministic, offline, bilingual keyword classifier (MVP default).

    Scores each recognised category by the number of its keyword phrases present
    in the clause text and returns the highest-scoring category, breaking ties
    by :data:`_CATEGORY_PRECEDENCE`. A clause with no category keyword scores
    zero everywhere and is classified ``Unclassified`` (Kebutuhan 9.5). The
    classifier is pure: same input → same output, with no DB or network access.
    """

    def classify(self, text: str) -> ClauseType:
        if not text or not text.strip():
            # Empty / whitespace-only clause carries no signal → Unclassified,
            # still a valid single type (Kebutuhan 9.3/9.5).
            return ClauseType.UNCLASSIFIED

        text_lower = text.lower()
        best_type = ClauseType.UNCLASSIFIED
        best_score = 0
        best_rank = len(_CATEGORY_PRECEDENCE)
        for category in _CATEGORY_PRECEDENCE:
            score = _count_hits(text_lower, _CATEGORY_KEYWORDS[category])
            if score == 0:
                continue
            rank = _CATEGORY_PRECEDENCE.index(category)
            # Higher score wins; on a tie the earlier precedence rank wins. This
            # makes the choice independent of iteration/platform order.
            if score > best_score or (score == best_score and rank < best_rank):
                best_type = category
                best_score = score
                best_rank = rank

        return best_type


class VertexAIClauseClassifier:
    """On-cloud LLM clause classifier backed by Gemini / Vertex AI (placeholder).

    Mirrors :class:`app.services.embeddings.VertexAIEmbeddingProvider`: the real
    client call is out of scope for the offline environment, so :meth:`classify`
    raises :class:`ClassificationError` until wired. This keeps the seam honest
    — an LLM-backed path can be selected later without changing callers, and can
    never be used accidentally without network access.
    """

    def __init__(self, settings: Settings | None = None) -> None:
        self._settings = settings if settings is not None else get_settings()

    def classify(self, text: str) -> ClauseType:  # pragma: no cover - placeholder
        raise ClassificationError(
            "VertexAIClauseClassifier.classify is not yet wired to a live Vertex "
            "AI endpoint; use HeuristicClauseClassifier (the default) in "
            "environments without network access."
        )


# A single shared heuristic instance (stateless, so safe to reuse).
_DEFAULT_CLASSIFIER = HeuristicClauseClassifier()


def get_clause_classifier(settings: Settings | None = None) -> ClauseClassifier:
    """Return the clause classifier.

    Dependency getter mirroring
    :func:`app.services.embeddings.get_embedding_provider`. For the MVP the
    deterministic :class:`HeuristicClauseClassifier` is returned because no LLM
    classifier client is wired yet; the ``settings`` argument is accepted so a
    later task can switch to :class:`VertexAIClauseClassifier` here without
    touching callers. Tests and offline runs can also pass an explicit
    classifier to :func:`classify_clause` / :func:`classify_segments`.
    """
    _ = settings
    return _DEFAULT_CLASSIFIER


def classify_clause(
    text: str, classifier: ClauseClassifier | None = None
) -> ClauseType:
    """Return the single :class:`ClauseType` for a clause's ``text`` (Kebutuhan 9.3).

    When ``text`` matches a recognised category it returns exactly one of the
    five recognised types (Kebutuhan 9.4); otherwise it returns
    :attr:`ClauseType.UNCLASSIFIED` (Kebutuhan 9.5). ``classifier`` defaults to
    the deployment-mode classifier (the offline heuristic for the MVP); pass an
    explicit classifier to override (e.g. in tests).
    """
    clause_classifier = classifier if classifier is not None else get_clause_classifier()
    return clause_classifier.classify(text)


@dataclass(frozen=True, slots=True)
class ClassifiedClause:
    """A segmented clause together with its assigned clause-type (Task 12.2).

    DB-free, persist-ready projection that pairs a Task 12.1
    :class:`~app.services.clause_segmentation.ClauseSegment` with its single
    ``clause_type`` (Kebutuhan 9.3). It carries exactly the fields needed to
    build an ORM :class:`~app.models.clause.Clause` for a Contract_Document
    (``contract_id`` is supplied at persist time): ``order_index``,
    ``clause_type``, ``text`` and ``node_path``. ``is_preamble`` is retained so a
    caller can tell a real Pasal clause from the synthetic preamble carrier.
    """

    order_index: int
    clause_type: ClauseType
    text: str
    node_path: str
    is_preamble: bool = False


def classify_segments(
    segments: list[ClauseSegment],
    classifier: ClauseClassifier | None = None,
) -> list[ClassifiedClause]:
    """Classify every segment, retaining all of them (Kebutuhan 9.3, 9.4, 9.5).

    Maps each Task 12.1 :class:`ClauseSegment` to a :class:`ClassifiedClause`
    carrying exactly one ``clause_type``:

    - A **preamble** segment (``is_preamble``) is a structural carrier, not a
      recognised clause category, so it is always ``Unclassified`` (it never
      gets a recognised type even if its title text happens to contain a
      keyword).
    - Every other segment is classified by ``classifier`` into one recognised
      type (Kebutuhan 9.4) or ``Unclassified`` (Kebutuhan 9.5).

    **All** input segments appear in the output, in the same order and with the
    same ``order_index`` — including ``Unclassified`` ones — so the result stays
    a complete partition of the Contract_Document (Kebutuhan 9.5). The input
    list is not mutated.
    """
    clause_classifier = classifier if classifier is not None else get_clause_classifier()
    classified: list[ClassifiedClause] = []
    for segment in segments:
        if segment.is_preamble:
            clause_type = ClauseType.UNCLASSIFIED
        else:
            clause_type = clause_classifier.classify(segment.text)
        classified.append(
            ClassifiedClause(
                order_index=segment.order_index,
                clause_type=clause_type,
                text=segment.text,
                node_path=segment.node_path,
                is_preamble=segment.is_preamble,
            )
        )
    return classified


__all__ = [
    "ClassificationError",
    "ClassifiedClause",
    "ClauseClassifier",
    "HeuristicClauseClassifier",
    "VertexAIClauseClassifier",
    "classify_clause",
    "classify_segments",
    "get_clause_classifier",
]
