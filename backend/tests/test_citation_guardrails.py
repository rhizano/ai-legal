"""Tests for Citation / Grounding Guardrails — ``enforce_citations`` (Task 16.2).

Covers ``app.services.citation_guardrails``: the anti-hallucination grounding
gate that resolves a Finding's candidate legal references against the
Knowledge_Base, builds exact Citations only for references that resolve, flags
Diubah records, excludes Dicabut (revoked) records from new analysis, restricts
grounding to the Indonesian jurisdiction, and audits every suppression.

Requirements under test (Task 16.2 → Kebutuhan 14.1–14.5, 23.4, 23.5, 2.5)
--------------------------------------------------------------------------
- **14.1** — a grounded Citation carries jenis + nomor + tahun + Pasal (+ Ayat
  only when the reference cited one).
- **14.2** — a Finding that came in with ``no_legal_basis`` yields no Citation
  and states no legal basis.
- **14.3** — every Citation resolves to a real Knowledge_Base record.
- **14.4** — an unresolved reference is suppressed and audited.
- **14.5** — a Diubah record keeps its Citation flagged with that Status.
- **2.5** — a Dicabut (revoked) record is excluded from new analysis: suppressed
  + audited, never cited.
- **23.4 / 23.5** — grounding is restricted to the Indonesian jurisdiction; a
  non-Indonesian match is suppressed and the Finding is never grounded to it.

Environment note
----------------
These tests need no live PostgreSQL and no network. The Knowledge_Base lookup is
hidden behind the :class:`KnowledgeBaseResolver` seam (a fake returns controlled
resolutions), and the Audit_Log write path is driven through a fake Session that
records ``add``/``flush`` (mirroring ``test_audit_log``), so the whole guardrail
runs offline.
"""

from __future__ import annotations

import uuid

import pytest

from app.models.audit_log import AuditLog
from app.models.enums import (
    CitationSourceType,
    CitationStatusFlag,
    RegulationStatus,
)
from app.services.citation_guardrails import (
    CITATION_SUPPRESSED_EVENT,
    INDONESIA_JURISDICTION,
    NO_LEGAL_BASIS_NOTE,
    FindingDraft,
    ResolvedRecord,
    SuppressionReason,
    enforce_citations,
    iter_citation_models,
    references_from_result,
)
from app.services.risk_classification import ProvisionReference

# ---------------------------------------------------------------------------
# Test doubles
# ---------------------------------------------------------------------------


class _FakeSession:
    """Records add/flush and simulates the server-generated id on flush.

    Mirrors the fake used by ``test_audit_log`` so suppression audit entries are
    exercised without a live PostgreSQL.
    """

    def __init__(self, *, fail_on_flush: bool = False) -> None:
        self.added: list[object] = []
        self.flushed = 0
        self._fail_on_flush = fail_on_flush

    def add(self, obj: object) -> None:
        self.added.append(obj)

    def flush(self) -> None:
        self.flushed += 1
        if self._fail_on_flush:
            raise RuntimeError("simulated write failure")
        for obj in self.added:
            if getattr(obj, "id", None) is None:
                obj.id = uuid.uuid4()


class _FakeResolver:
    """Resolves references from a preset mapping; records calls.

    Keyed on the reference's (jenis, nomor, tahun, pasal, ayat) tuple so a test
    can map specific references to a :class:`ResolvedRecord` (or ``None`` for an
    unresolved — potentially hallucinated — reference).
    """

    def __init__(self, resolutions: dict[tuple, ResolvedRecord | None]) -> None:
        self._resolutions = resolutions
        self.calls: list[ProvisionReference] = []

    def resolve(self, reference: ProvisionReference) -> ResolvedRecord | None:
        self.calls.append(reference)
        key = (
            reference.jenis_peraturan,
            reference.nomor,
            reference.tahun,
            reference.pasal,
            reference.ayat,
        )
        return self._resolutions.get(key)


def _ref(
    *,
    jenis: str = "UU",
    nomor: str = "13",
    tahun: int = 2003,
    pasal: str = "Pasal 5",
    ayat: str | None = "(1)",
) -> ProvisionReference:
    return ProvisionReference(
        jenis_peraturan=jenis, nomor=nomor, tahun=tahun, pasal=pasal, ayat=ayat
    )


def _key(ref: ProvisionReference) -> tuple:
    return (ref.jenis_peraturan, ref.nomor, ref.tahun, ref.pasal, ref.ayat)


def _resolved(
    *,
    status: RegulationStatus | None = RegulationStatus.AKTIF,
    jurisdiction: str = INDONESIA_JURISDICTION,
    source_type: CitationSourceType = CitationSourceType.REGULATION_DOCUMENT,
) -> ResolvedRecord:
    return ResolvedRecord(
        source_record_type=source_type,
        source_record_id=uuid.uuid4(),
        status=status,
        jurisdiction=jurisdiction,
    )


def _suppressed_entries(session: _FakeSession) -> list[AuditLog]:
    return [
        obj
        for obj in session.added
        if isinstance(obj, AuditLog) and obj.event_type == CITATION_SUPPRESSED_EVENT
    ]


# ===========================================================================
# Kebutuhan 14.1 / 14.3 — resolved reference → exact Citation to a KB record
# ===========================================================================


def test_resolved_reference_builds_exact_citation() -> None:
    ref = _ref(ayat="(2)")
    record = _resolved(status=RegulationStatus.AKTIF)
    resolver = _FakeResolver({_key(ref): record})
    session = _FakeSession()

    result = enforce_citations(
        session,
        FindingDraft(clause_id=uuid.uuid4(), candidate_references=(ref,)),
        resolver=resolver,
    )

    assert result.no_legal_basis is False
    assert result.suppressed == []
    assert len(result.citations) == 1
    citation = result.citations[0]
    # Exact citation fields (Kebutuhan 14.1).
    assert citation.jenis_peraturan == "UU"
    assert citation.nomor == "13"
    assert citation.tahun == 2003
    assert citation.pasal == "Pasal 5"
    assert citation.ayat == "(2)"
    # Grounded to the resolved KB record (Kebutuhan 14.3).
    assert citation.source_record_type is CitationSourceType.REGULATION_DOCUMENT
    assert citation.source_record_id == record.source_record_id
    # Aktif record carries no status flag.
    assert citation.status_flag is None


def test_ayat_omitted_when_reference_has_no_ayat() -> None:
    # Pasal-level citation: no Ayat on the reference → no Ayat on the Citation
    # (Kebutuhan 14.1 — Ayat only "jika ... menyebutkannya").
    ref = _ref(ayat=None)
    resolver = _FakeResolver({_key(ref): _resolved()})
    session = _FakeSession()

    result = enforce_citations(
        session,
        FindingDraft(clause_id=uuid.uuid4(), candidate_references=(ref,)),
        resolver=resolver,
    )

    assert len(result.citations) == 1
    assert result.citations[0].ayat is None


# ===========================================================================
# Kebutuhan 14.4 — unresolved reference → suppressed + audited (anti-hallucination)
# ===========================================================================


def test_unresolved_reference_is_suppressed_and_audited() -> None:
    ref = _ref()
    resolver = _FakeResolver({_key(ref): None})  # does not resolve
    session = _FakeSession()
    clause_id = uuid.uuid4()

    result = enforce_citations(
        session,
        FindingDraft(clause_id=clause_id, candidate_references=(ref,)),
        resolver=resolver,
    )

    # No Citation, and the Finding has no legal basis (nothing resolved).
    assert result.citations == []
    assert result.no_legal_basis is True
    assert result.note == NO_LEGAL_BASIS_NOTE

    # Suppression recorded to the result and the Audit_Log (Kebutuhan 14.4).
    assert len(result.suppressed) == 1
    assert result.suppressed[0].reason == SuppressionReason.UNRESOLVED
    entries = _suppressed_entries(session)
    assert len(entries) == 1
    assert entries[0].new_value["reason"] == SuppressionReason.UNRESOLVED
    assert entries[0].new_value["reference"]["nomor"] == "13"
    assert entries[0].resource_ref == f"clause:{clause_id}"


# ===========================================================================
# Kebutuhan 14.5 — Diubah record → keep Citation, flag Status
# ===========================================================================


def test_diubah_record_keeps_citation_flagged() -> None:
    ref = _ref()
    resolver = _FakeResolver({_key(ref): _resolved(status=RegulationStatus.DIUBAH)})
    session = _FakeSession()

    result = enforce_citations(
        session,
        FindingDraft(clause_id=uuid.uuid4(), candidate_references=(ref,)),
        resolver=resolver,
    )

    assert result.no_legal_basis is False
    assert len(result.citations) == 1
    assert result.citations[0].status_flag is CitationStatusFlag.DIUBAH
    assert result.suppressed == []


# ===========================================================================
# Kebutuhan 2.5 — Dicabut (revoked) record → excluded from new analysis
# ===========================================================================


def test_dicabut_record_is_excluded_and_suppressed() -> None:
    ref = _ref()
    resolver = _FakeResolver({_key(ref): _resolved(status=RegulationStatus.DICABUT)})
    session = _FakeSession()

    result = enforce_citations(
        session,
        FindingDraft(clause_id=uuid.uuid4(), candidate_references=(ref,)),
        resolver=resolver,
    )

    # Revoked record never becomes a Citation (Kebutuhan 2.5).
    assert result.citations == []
    assert result.no_legal_basis is True
    assert len(result.suppressed) == 1
    assert result.suppressed[0].reason == SuppressionReason.REVOKED
    entries = _suppressed_entries(session)
    assert len(entries) == 1
    assert entries[0].new_value["reason"] == SuppressionReason.REVOKED


# ===========================================================================
# Kebutuhan 23.4 / 23.5 — grounding restricted to Indonesian jurisdiction
# ===========================================================================


def test_non_indonesian_record_is_suppressed_never_grounded() -> None:
    ref = _ref()
    resolver = _FakeResolver(
        {_key(ref): _resolved(jurisdiction="SG")}  # non-Indonesian
    )
    session = _FakeSession()

    result = enforce_citations(
        session,
        FindingDraft(clause_id=uuid.uuid4(), candidate_references=(ref,)),
        resolver=resolver,
    )

    # Never grounded to a non-Indonesian source (Kebutuhan 23.5).
    assert result.citations == []
    assert result.no_legal_basis is True
    assert len(result.suppressed) == 1
    assert result.suppressed[0].reason == SuppressionReason.NON_INDONESIAN_JURISDICTION
    entries = _suppressed_entries(session)
    assert entries[0].new_value["reason"] == (
        SuppressionReason.NON_INDONESIAN_JURISDICTION
    )


# ===========================================================================
# Kebutuhan 14.2 — Finding already without legal basis → no Citation
# ===========================================================================


def test_no_legal_basis_in_yields_no_citation() -> None:
    # A Finding flagged no_legal_basis by risk classification (Kebutuhan 13.5)
    # must attach no Citation (Kebutuhan 14.2), even if stray references exist.
    stray = _ref()
    resolver = _FakeResolver({_key(stray): _resolved()})  # would resolve if asked
    session = _FakeSession()

    result = enforce_citations(
        session,
        FindingDraft(
            clause_id=uuid.uuid4(),
            candidate_references=(stray,),
            no_legal_basis=True,
        ),
        resolver=resolver,
    )

    assert result.citations == []
    assert result.no_legal_basis is True
    assert result.note == NO_LEGAL_BASIS_NOTE
    # The stray reference is suppressed + audited, not silently dropped.
    assert len(result.suppressed) == 1
    assert _suppressed_entries(session)


# ===========================================================================
# Mixed batch — resolved + unresolved on the same Finding
# ===========================================================================


def test_mixed_references_cite_resolved_and_suppress_unresolved() -> None:
    good = _ref(nomor="13", pasal="Pasal 5")
    bad = _ref(nomor="99", pasal="Pasal 999")  # hallucinated
    resolver = _FakeResolver({_key(good): _resolved(), _key(bad): None})
    session = _FakeSession()

    result = enforce_citations(
        session,
        FindingDraft(clause_id=uuid.uuid4(), candidate_references=(good, bad)),
        resolver=resolver,
    )

    # The resolved one is cited; the hallucinated one is suppressed.
    assert len(result.citations) == 1
    assert result.citations[0].nomor == "13"
    assert result.no_legal_basis is False  # at least one Citation grounds it
    assert len(result.suppressed) == 1
    assert result.suppressed[0].reference.nomor == "99"
    assert len(_suppressed_entries(session)) == 1


def test_finding_id_used_as_resource_ref_when_known() -> None:
    ref = _ref()
    resolver = _FakeResolver({_key(ref): None})
    session = _FakeSession()
    finding_id = uuid.uuid4()

    enforce_citations(
        session,
        FindingDraft(
            clause_id=uuid.uuid4(),
            finding_id=finding_id,
            candidate_references=(ref,),
        ),
        resolver=resolver,
    )

    entries = _suppressed_entries(session)
    assert entries[0].resource_ref == f"finding:{finding_id}"


# ===========================================================================
# Empty candidate set → no legal basis, no suppression
# ===========================================================================


def test_no_candidate_references_is_no_legal_basis() -> None:
    resolver = _FakeResolver({})
    session = _FakeSession()

    result = enforce_citations(
        session,
        FindingDraft(clause_id=uuid.uuid4(), candidate_references=()),
        resolver=resolver,
    )

    assert result.citations == []
    assert result.suppressed == []
    assert result.no_legal_basis is True
    assert result.note == NO_LEGAL_BASIS_NOTE


# ===========================================================================
# Write-failure contract — a failed audit write propagates (Kebutuhan 22.6)
# ===========================================================================


def test_suppression_audit_write_failure_propagates() -> None:
    ref = _ref()
    resolver = _FakeResolver({_key(ref): None})
    session = _FakeSession(fail_on_flush=True)

    with pytest.raises(RuntimeError, match="simulated write failure"):
        enforce_citations(
            session,
            FindingDraft(clause_id=uuid.uuid4(), candidate_references=(ref,)),
            resolver=resolver,
        )


# ===========================================================================
# Helpers
# ===========================================================================


def test_references_from_result_drops_none() -> None:
    ref = _ref()
    assert references_from_result(ref, None, None) == (ref,)
    assert references_from_result(None) == ()


def test_iter_citation_models_maps_columns() -> None:
    ref = _ref(ayat="(3)")
    record = _resolved(status=RegulationStatus.DIUBAH)
    resolver = _FakeResolver({_key(ref): record})
    session = _FakeSession()

    result = enforce_citations(
        session,
        FindingDraft(clause_id=uuid.uuid4(), candidate_references=(ref,)),
        resolver=resolver,
    )
    models = list(iter_citation_models(result))

    assert len(models) == 1
    kwargs = models[0]
    assert kwargs["source_record_type"] == CitationSourceType.REGULATION_DOCUMENT.value
    assert kwargs["source_record_id"] == record.source_record_id
    assert kwargs["jenis_peraturan"] == "UU"
    assert kwargs["pasal"] == "Pasal 5"
    assert kwargs["ayat"] == "(3)"
    assert kwargs["status_flag"] == CitationStatusFlag.DIUBAH.value
