"""Tests for Document_Category & storage recommendation (Task 13.1).

Covers ``app.services.document_classification``: recommending **exactly one**
Document_Category + its mapped library storage location with a 0–100% confidence
score, and the manual-review guardrail that fires below 70% (suppressing the
automatic category assignment). Also exercises the orchestration helper that
records a recommendation onto a Contract_Document and audits it.

Requirements under test (Task 13.1 → Kebutuhan 10.1, 10.2, 10.3, 10.4)
----------------------------------------------------------------------
- **10.1** — recommend exactly one Document_Category from the configured
  taxonomy based on content/metadata.
- **10.2** — recommend the library storage location mapped to that category.
- **10.3** — include a confidence score in the range 0–100%.
- **10.4** — confidence < 70% → flag for manual review and do not auto-assign
  a Document_Category.

Environment note
----------------
PostgreSQL is not available in this environment. The pure recommender is tested
offline with the default deterministic :class:`HeuristicDocumentClassifier`; the
orchestration helper is exercised with a lightweight fake ``Session`` plus the
shared :func:`app.services.audit_log.append` write path — mirroring the Task 9.1
/ 10.2 test style. No DB or network is required. The LLM provider placeholders
are never invoked here except to assert they raise.
"""

from __future__ import annotations

import uuid

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from app.models.audit_log import AuditLog
from app.services.audit_log import Actor
from app.services.document_classification import (
    DEFAULT_TAXONOMY,
    EVENT_CATEGORY_RECOMMENDED,
    MANUAL_REVIEW_THRESHOLD,
    DocumentClassificationError,
    HeuristicDocumentClassifier,
    RecommendationResult,
    TaxonomyCategory,
    VertexAIDocumentClassifier,
    apply_recommendation,
    get_document_classifier,
    recommend_category,
)

# Taxonomy names and their mapped storage locations, from DEFAULT_TAXONOMY.
_TAXONOMY_NAMES = {c.name for c in DEFAULT_TAXONOMY}
_STORAGE_BY_NAME = {c.name: c.storage_location for c in DEFAULT_TAXONOMY}


# ---------------------------------------------------------------------------
# Test doubles (same shape as Task 9.1 / 10.2 fake session)
# ---------------------------------------------------------------------------


class _FakeSession:
    """Records add/flush/commit; AuditLog rows are observable via a helper."""

    def __init__(self) -> None:
        self.added: list[object] = []
        self.flushed = 0
        self.committed = 0

    def add(self, obj: object) -> None:
        self.added.append(obj)

    def flush(self) -> None:
        self.flushed += 1
        for obj in self.added:
            if getattr(obj, "id", None) is None:
                obj.id = uuid.uuid4()

    def commit(self) -> None:
        self.committed += 1

    @property
    def audit_entries(self) -> list[AuditLog]:
        return [o for o in self.added if isinstance(o, AuditLog)]


class _FakeContract:
    """Minimal stand-in for a ContractDocument (fake-session friendly)."""

    def __init__(self) -> None:
        self.id = uuid.uuid4()
        self.document_category: str | None = None
        self.storage_location: str | None = None
        self.category_confidence: float = 0.0
        self.needs_manual_review: bool = False


# ===========================================================================
# Kebutuhan 10.1 / 10.2 — one category + its mapped storage, high confidence
# ===========================================================================


def test_nda_text_recommends_nda_category_and_location_high_confidence():
    """Clear NDA/confidentiality text → NDA category + mapped location, no review."""
    text = (
        "PERJANJIAN KERAHASIAAN (NON-DISCLOSURE AGREEMENT). Para pihak sepakat "
        "menjaga kerahasiaan atas seluruh informasi rahasia yang dipertukarkan."
    )
    result = recommend_category(text)

    # Exactly one category, drawn from the configured taxonomy (Kebutuhan 10.1).
    assert result.document_category == "NDA"
    assert result.document_category in _TAXONOMY_NAMES
    # Its mapped library storage location (Kebutuhan 10.2).
    assert result.storage_location == _STORAGE_BY_NAME["NDA"]
    # High confidence → not flagged for manual review (Kebutuhan 10.3, 10.4).
    assert result.confidence >= MANUAL_REVIEW_THRESHOLD
    assert result.needs_manual_review is False


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "PERJANJIAN KERAHASIAAN. Informasi rahasia wajib dijaga; "
            "non-disclosure berlaku lima tahun.",
            "NDA",
        ),
        (
            "Perjanjian Kerja Sama strategis; kedua pihak membentuk usaha "
            "patungan (joint venture) untuk kolaborasi proyek.",
            "Perjanjian Kerja Sama",
        ),
        (
            "Perjanjian Pengadaan barang dan jasa; pemasok (vendor) wajib "
            "memenuhi pesanan pembelian (purchase order) sesuai jadwal.",
            "Perjanjian Pengadaan",
        ),
        (
            "Perjanjian Sewa menyewa gedung; penyewa membayar sewa bulanan "
            "kepada pemberi sewa selama masa lease.",
            "Perjanjian Sewa",
        ),
    ],
)
def test_each_default_category_recommended_from_representative_text(text, expected):
    result = recommend_category(text)
    assert result.document_category == expected
    assert result.storage_location == _STORAGE_BY_NAME[expected]
    assert result.needs_manual_review is False
    assert result.confidence >= MANUAL_REVIEW_THRESHOLD


def test_exactly_one_category_recommended():
    """The recommendation names exactly one category, never a set/list."""
    text = "Perjanjian pengadaan barang; pemasok dan purchase order."
    result = recommend_category(text)
    assert isinstance(result.document_category, str)
    assert result.document_category in _TAXONOMY_NAMES


# ===========================================================================
# Kebutuhan 10.4 — ambiguous / low-confidence → manual review, no assignment
# ===========================================================================


def test_ambiguous_text_flags_manual_review_without_assignment():
    """Two categories equally evidenced → confidence < 70% → manual review."""
    # One confidentiality keyword and one lease keyword → tie → penalised below
    # the threshold.
    text = "Dokumen ini menyinggung kerahasiaan dan juga soal sewa."
    result = recommend_category(text)

    assert result.confidence < MANUAL_REVIEW_THRESHOLD
    assert result.needs_manual_review is True
    # No Document_Category is auto-assigned (Kebutuhan 10.4).
    assert result.document_category is None
    assert result.storage_location is None


def test_no_keyword_evidence_is_zero_confidence_manual_review():
    """Text with no category signal → confidence 0, manual review, no suggestion."""
    text = "Lampiran A memuat jadwal pembayaran dan daftar harga barang."
    result = recommend_category(text)

    assert result.confidence == 0.0
    assert result.needs_manual_review is True
    assert result.document_category is None
    assert result.storage_location is None
    assert result.suggested_category is None


def test_empty_text_is_manual_review():
    for text in ("", "   "):
        result = recommend_category(text)
        assert result.confidence == 0.0
        assert result.needs_manual_review is True
        assert result.document_category is None


# ===========================================================================
# Kebutuhan 10.4 — threshold boundary (exactly 70% is NOT manual review)
# ===========================================================================


class _FixedConfidenceClassifier:
    """Test double returning a caller-chosen confidence for threshold tests."""

    def __init__(self, confidence: float, category: str, storage: str) -> None:
        self._confidence = confidence
        self._category = category
        self._storage = storage

    def recommend(self, text, taxonomy, threshold):
        needs_review = self._confidence < threshold
        return RecommendationResult(
            confidence=self._confidence,
            needs_manual_review=needs_review,
            document_category=None if needs_review else self._category,
            storage_location=None if needs_review else self._storage,
            suggested_category=self._category,
            suggested_storage_location=self._storage,
        )


def test_confidence_exactly_at_threshold_is_not_manual_review():
    """Confidence == 70% is 'below' only if strictly less → 70% assigns (Kebutuhan 10.4)."""
    classifier = _FixedConfidenceClassifier(70.0, "NDA", "library/nda")
    result = recommend_category("apa pun", classifier=classifier)

    assert result.confidence == 70.0
    assert result.needs_manual_review is False
    assert result.document_category == "NDA"
    assert result.storage_location == "library/nda"


def test_confidence_just_below_threshold_is_manual_review():
    classifier = _FixedConfidenceClassifier(69.99, "NDA", "library/nda")
    result = recommend_category("apa pun", classifier=classifier)

    assert result.confidence == pytest.approx(69.99)
    assert result.needs_manual_review is True
    assert result.document_category is None


# ===========================================================================
# Kebutuhan 10.3 — confidence always within [0, 100]
# ===========================================================================


def test_confidence_always_in_range_for_samples():
    samples = [
        "perjanjian kerahasiaan dan informasi rahasia non-disclosure nda",
        "kerja sama kolaborasi usaha patungan joint venture kemitraan partnership",
        "pengadaan barang jasa pemasok vendor procurement purchase order",
        "sewa menyewa penyewa pemberi sewa lease tenancy rental",
        "teks tanpa kategori apa pun",
        "kerahasiaan dan sewa",
        "",
    ]
    for text in samples:
        result = recommend_category(text)
        assert 0.0 <= result.confidence <= 100.0


# ===========================================================================
# Custom taxonomy + empty taxonomy
# ===========================================================================


def test_custom_taxonomy_storage_location_is_used():
    taxonomy = (
        TaxonomyCategory(name="NDA", storage_location="custom/secret-store"),
    )
    text = "Perjanjian kerahasiaan; informasi rahasia non-disclosure."
    result = recommend_category(text, taxonomy=taxonomy)
    assert result.document_category == "NDA"
    assert result.storage_location == "custom/secret-store"


def test_empty_taxonomy_always_manual_review():
    result = recommend_category("perjanjian kerahasiaan", taxonomy=())
    assert result.confidence == 0.0
    assert result.needs_manual_review is True
    assert result.document_category is None


# ===========================================================================
# Seam: default classifier is the offline heuristic; LLM placeholders raise
# ===========================================================================


def test_default_classifier_is_heuristic():
    assert isinstance(get_document_classifier(), HeuristicDocumentClassifier)


def test_llm_placeholder_classifiers_raise():
    with pytest.raises(DocumentClassificationError):
        VertexAIDocumentClassifier().recommend("x", DEFAULT_TAXONOMY, 70.0)


# ===========================================================================
# Orchestration helper — records onto a Contract_Document + audits (Task 13.1)
# ===========================================================================


def test_apply_recommendation_high_confidence_assigns_and_audits():
    """Confidence ≥ threshold → category+location assigned, confidence stored, audited."""
    session = _FakeSession()
    contract = _FakeContract()
    recommendation = recommend_category(
        "PERJANJIAN KERAHASIAAN non-disclosure; informasi rahasia dijaga."
    )
    assert recommendation.needs_manual_review is False  # guard the premise

    assignment = apply_recommendation(session, contract, recommendation)

    # Document now carries the assigned category + mapped location.
    assert contract.document_category == "NDA"
    assert contract.storage_location == _STORAGE_BY_NAME["NDA"]
    assert contract.category_confidence == recommendation.confidence
    assert contract.needs_manual_review is False
    # Returned assignment mirrors the stored state.
    assert assignment.document_category == "NDA"
    assert assignment.needs_manual_review is False

    # Exactly one recommendation audit entry, committed atomically.
    entries = [
        e for e in session.audit_entries if e.event_type == EVENT_CATEGORY_RECOMMENDED
    ]
    assert len(entries) == 1
    assert entries[0].resource_ref == f"contract_document:{contract.id}"
    assert entries[0].new_value["document_category"] == "NDA"
    assert entries[0].new_value["needs_manual_review"] is False
    assert session.committed == 1


def test_apply_recommendation_low_confidence_does_not_assign_category():
    """Confidence < threshold → confidence+flag stored but category left unset (10.4)."""
    session = _FakeSession()
    contract = _FakeContract()
    recommendation = recommend_category("kerahasiaan dan sewa")
    assert recommendation.needs_manual_review is True  # guard the premise

    assignment = apply_recommendation(session, contract, recommendation)

    # Confidence + manual-review flag ARE recorded (Kebutuhan 10.3, 10.4).
    assert contract.category_confidence == recommendation.confidence
    assert contract.needs_manual_review is True
    # No Document_Category auto-assigned (Kebutuhan 10.4).
    assert contract.document_category is None
    assert contract.storage_location is None
    assert assignment.document_category is None
    assert assignment.needs_manual_review is True

    # The suppressed best guess is still captured in the audit new_value.
    entries = [
        e for e in session.audit_entries if e.event_type == EVENT_CATEGORY_RECOMMENDED
    ]
    assert len(entries) == 1
    assert entries[0].new_value["document_category"] is None
    assert entries[0].new_value["suggested_category"] is not None
    assert session.committed == 1


def test_apply_recommendation_uses_custom_actor():
    session = _FakeSession()
    contract = _FakeContract()
    user_id = uuid.uuid4()
    recommendation = recommend_category("perjanjian pengadaan barang vendor")

    apply_recommendation(
        session,
        contract,
        recommendation,
        actor=Actor(user_id=user_id),
    )

    entries = [
        e for e in session.audit_entries if e.event_type == EVENT_CATEGORY_RECOMMENDED
    ]
    assert len(entries) == 1
    assert entries[0].actor_user_id == user_id


# ===========================================================================
# Light property-based coverage (functional; formal properties are optional)
# ===========================================================================
#
# For any document text, recommend_category always returns a confidence within
# [0, 100], never auto-assigns a category below the threshold, and only ever
# names a category from the configured taxonomy with its correct mapped storage
# location.


@settings(max_examples=100)
@given(
    text=st.text(max_size=400),
)
def test_recommend_category_invariants(text: str) -> None:
    result = recommend_category(text)

    # Confidence is always a valid percentage (Kebutuhan 10.3).
    assert 0.0 <= result.confidence <= 100.0

    # needs_manual_review iff confidence strictly below the threshold (10.4).
    assert result.needs_manual_review == (result.confidence < MANUAL_REVIEW_THRESHOLD)

    if result.needs_manual_review:
        # Below threshold → never auto-assign a category/location (Kebutuhan 10.4).
        assert result.document_category is None
        assert result.storage_location is None
    else:
        # At/above threshold → exactly one taxonomy category + its mapped store.
        assert result.document_category in _TAXONOMY_NAMES
        assert result.storage_location == _STORAGE_BY_NAME[result.document_category]


@settings(max_examples=100)
@given(
    text=st.text(max_size=400),
)
def test_apply_recommendation_never_assigns_below_threshold(text: str) -> None:
    session = _FakeSession()
    contract = _FakeContract()
    recommendation = recommend_category(text)

    apply_recommendation(session, contract, recommendation)

    # Confidence + flag always recorded.
    assert 0.0 <= float(contract.category_confidence) <= 100.0
    assert contract.needs_manual_review == (
        recommendation.confidence < MANUAL_REVIEW_THRESHOLD
    )
    # Category only present when not flagged for manual review (Kebutuhan 10.4).
    if contract.needs_manual_review:
        assert contract.document_category is None
        assert contract.storage_location is None
    else:
        assert contract.document_category in _TAXONOMY_NAMES
