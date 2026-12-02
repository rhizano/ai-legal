"""Tests for the Review Orchestrator wiring (Task 26.1).

Covers ``app.services.review_orchestrator``: the cohesive composition that wires
the review-flow components end to end —

    (upload → parse →) segment → classify → analyze → guardrail → redline
                      (→ review → approval → export)

— verifying the two stages the orchestrator introduces (clause segmentation
persistence; grounded Finding + Citation + Redline persistence) connect the
component services, that every material action writes to the append-only
Audit_Log (Kebutuhan 22.1, 22.2), and that per-Clause failures are isolated
(Kebutuhan 12.4).

Environment note
----------------
No live PostgreSQL / cross-encoder / network. The retrieve / rerank / classify /
guardrail-resolver / amendment seams are injected as fakes and the ORM is
exercised through a lightweight fake ``Session`` mirroring the fake-session style
used across the other service tests.
"""

from __future__ import annotations

import uuid

import pytest

from app.models.audit_log import AuditLog
from app.models.citation import Citation
from app.models.clause import Clause
from app.models.contract_document import ContractDocument
from app.models.enums import (
    CitationSourceType,
    IndexSourceType,
    RegulationStatus,
    ReviewStatus,
    RiskClassification,
)
from app.models.finding import Finding
from app.models.redline import Redline
from app.services import review_orchestrator
from app.services.citation_guardrails import ResolvedRecord
from app.services.jurisdiction import UNDETERMINED
from app.services.document_tree import DocumentNode, DocumentTree, NodeKind
from app.services.reranking import RankedCandidate
from app.services.retrieval import Candidate
from app.services.review_orchestrator import (
    EVENT_CLAUSE_EVALUATED,
    EVENT_CLAUSES_SEGMENTED,
    EVENT_GREEN_FLAG_UNVERIFIED,
    EVENT_PIPELINE_COMPLETED,
    EVENT_PIPELINE_STARTED,
    AnalysisOutcome,
    ContractAlreadyApprovedError,
    SegmentationFailedError,
    analyze_document,
    run_review_pipeline,
    segment_document,
)
from app.services.risk_classification import (
    UNVERIFIED_BASIS_ISSUE,
    ClassificationResult,
    ProvisionReference,
)

# ---------------------------------------------------------------------------
# DocumentTree builders (model what the parser produced)
# ---------------------------------------------------------------------------


def _pasal(identifier: str, text: str) -> DocumentNode:
    return DocumentNode(kind=NodeKind.PASAL, identifier=identifier, text=text)


def _tree_with_pasals(n: int) -> DocumentTree:
    """A tree with ``n`` Pasal nodes (no preamble) → ``n`` clauses."""
    root = DocumentNode(kind=NodeKind.ROOT)
    for i in range(n):
        root.children.append(_pasal(f"Pasal {i + 1}", f"Isi pasal {i + 1}."))
    return DocumentTree(root=root)


def _empty_tree() -> DocumentTree:
    """A tree with no Pasal structure (only a title) → segmentation error (9.6)."""
    root = DocumentNode(kind=NodeKind.ROOT)
    root.children.append(
        DocumentNode(kind=NodeKind.JUDUL, text="PERJANJIAN TANPA PASAL")
    )
    return DocumentTree(root=root)


# ---------------------------------------------------------------------------
# Fake pipeline seams
# ---------------------------------------------------------------------------


def _candidate(*, text: str = "chunk") -> Candidate:
    return Candidate(
        chunk_id=uuid.uuid4(),
        source_type=IndexSourceType.REGULATION_DOCUMENT,
        source_id=uuid.uuid4(),
        pasal="Pasal 1",
        ayat=None,
        text=text,
        dense_score=0.0,
        sparse_score=0.0,
        combined_score=0.5,
    )


class FakeRetriever:
    def __init__(self, candidates: list[Candidate]) -> None:
        self._candidates = candidates

    def __call__(self, clause_text: str, k: int) -> list[Candidate]:
        return list(self._candidates)


class FakeReranker:
    def __call__(
        self, clause_text: str, candidates: list[Candidate]
    ) -> list[RankedCandidate]:
        n = len(candidates)
        return [
            RankedCandidate(candidate=c, rerank_score=float(n - i))
            for i, c in enumerate(candidates)
        ]


_RED_PROVISION = ProvisionReference(
    jenis_peraturan="UU", nomor="11", tahun=2008, pasal="Pasal 5"
)


class FakeClassifier:
    """Returns a fixed classification; Red_Flag carries a conflicting provision."""

    def __init__(
        self,
        risk: RiskClassification,
        green_support: ProvisionReference | None = _RED_PROVISION,
    ) -> None:
        self._risk = risk
        self._green_support = green_support

    def __call__(
        self, clause_text: str, evidence: list[RankedCandidate]
    ) -> ClassificationResult:
        if not evidence:
            return ClassificationResult(
                risk_classification=RiskClassification.YELLOW_FLAG,
                no_legal_basis=True,
            )
        if self._risk is RiskClassification.RED_FLAG:
            return ClassificationResult(
                risk_classification=RiskClassification.RED_FLAG,
                no_legal_basis=False,
                conflicting_provision=_RED_PROVISION,
            )
        if self._risk is RiskClassification.GREEN_FLAG:
            # A Green Clause must carry the provision it complies with.
            return ClassificationResult(
                risk_classification=RiskClassification.GREEN_FLAG,
                no_legal_basis=False,
                supporting_provisions=(self._green_support,) if self._green_support else (),
            )
        return ClassificationResult(
            risk_classification=self._risk, no_legal_basis=False
        )


class FakeResolver:
    """Guardrail resolver: resolves the known Red provision, else None."""

    def resolve(self, reference: ProvisionReference) -> ResolvedRecord | None:
        if (reference.jenis_peraturan, reference.nomor, reference.tahun) == (
            _RED_PROVISION.jenis_peraturan,
            _RED_PROVISION.nomor,
            _RED_PROVISION.tahun,
        ):
            return ResolvedRecord(
                source_record_type=CitationSourceType.REGULATION_DOCUMENT,
                source_record_id=uuid.uuid4(),
                status=RegulationStatus.AKTIF,
            )
        return None


class FakeAmendmentProvider:
    def propose_amendment(self, original_text: str, finding: object) -> str:
        return f"USULAN: {original_text}"


# ---------------------------------------------------------------------------
# Fake session
# ---------------------------------------------------------------------------


class _FakeQuery:
    def __init__(self, session: FakeSession, model) -> None:  # noqa: ANN001
        self._session = session
        self._model = model
        self._value = None

    def filter(self, criterion):  # noqa: ANN001 - SQLAlchemy expr
        self._value = getattr(criterion.right, "value", None)
        return self

    def _rows(self) -> list:
        if self._model is Finding:
            return [f for f in self._session.findings if f.clause_id == self._value]
        if self._model is Clause:
            return [
                c for c in self._session.clauses if c.contract_id == self._value
            ]
        return []

    def one_or_none(self):
        rows = self._rows()
        return rows[0] if rows else None

    def all(self) -> list:
        return list(self._rows())


class FakeSession:
    """Minimal Session mirroring the orchestrator's usage."""

    def __init__(self, contract: ContractDocument | None) -> None:
        self._contract = contract
        self.clauses: list[Clause] = []
        self.findings: list[Finding] = []
        self.citations: list[Citation] = []
        self.redlines: list[Redline] = []
        self.audit: list[AuditLog] = []
        self.commits = 0
        self.rollbacks = 0
        self._pending: list[object] = []

    def get(self, model, pk):  # noqa: ANN001
        if (
            model is ContractDocument
            and self._contract is not None
            and self._contract.id == pk
        ):
            return self._contract
        return None

    def query(self, model):  # noqa: ANN001
        return _FakeQuery(self, model)

    def add(self, obj: object) -> None:
        self._pending.append(obj)
        if isinstance(obj, AuditLog):
            self.audit.append(obj)
        elif isinstance(obj, Clause):
            self.clauses.append(obj)
            self._sync_contract_clauses()
        elif isinstance(obj, Finding):
            self.findings.append(obj)
        elif isinstance(obj, Citation):
            self.citations.append(obj)
        elif isinstance(obj, Redline):
            self.redlines.append(obj)

    def delete(self, obj: object) -> None:
        for bucket in (self.clauses, self.findings, self.citations, self.redlines):
            if obj in bucket:
                bucket.remove(obj)
        if isinstance(obj, Clause):
            self._sync_contract_clauses()

    def flush(self) -> None:
        for obj in self._pending:
            if getattr(obj, "id", None) is None:
                obj.id = uuid.uuid4()
        self._pending.clear()

    def commit(self) -> None:
        self.commits += 1

    def rollback(self) -> None:
        self.rollbacks += 1
        self._pending.clear()

    def _sync_contract_clauses(self) -> None:
        if self._contract is not None:
            ordered = sorted(
                (c for c in self.clauses if c.contract_id == self._contract.id),
                key=lambda c: c.order_index,
            )
            self._contract.__dict__["clauses"] = ordered


def _contract() -> ContractDocument:
    contract = ContractDocument(nama_file="c.pdf", format="pdf", file_ref="s3://c")
    contract.id = uuid.uuid4()
    contract.__dict__["clauses"] = []
    return contract


# ===========================================================================
# segment_document — segment + classify + persist Clauses (Kebutuhan 9, 22)
# ===========================================================================


def test_segment_document_persists_one_clause_per_pasal_and_audits() -> None:
    contract = _contract()
    session = FakeSession(contract)

    outcome = segment_document(
        session,
        contract=contract,
        document_tree=_tree_with_pasals(3),
        classifier=None,
    )

    assert outcome.clauses_total == 3
    assert len(session.clauses) == 3
    assert {c.contract_id for c in session.clauses} == {contract.id}
    # Segmentation is a material action → one audit entry (Kebutuhan 22).
    assert EVENT_CLAUSES_SEGMENTED in [a.event_type for a in session.audit]


def test_segment_document_no_pasal_structure_raises_without_persisting() -> None:
    contract = _contract()
    session = FakeSession(contract)

    with pytest.raises(SegmentationFailedError):
        segment_document(
            session, contract=contract, document_tree=_empty_tree()
        )

    # No partial Clauses persisted (Kebutuhan 9.6).
    assert session.clauses == []


def test_segment_document_is_idempotent_on_rerun() -> None:
    contract = _contract()
    session = FakeSession(contract)

    segment_document(session, contract=contract, document_tree=_tree_with_pasals(2))
    segment_document(session, contract=contract, document_tree=_tree_with_pasals(2))

    # Prior Clauses replaced, not duplicated.
    assert len(session.clauses) == 2


# ===========================================================================
# analyze_document — analyze → guardrail → redline wiring (Kebutuhan 12,14,15)
# ===========================================================================


def _segment_first(session: FakeSession, contract: ContractDocument, n: int) -> None:
    segment_document(session, contract=contract, document_tree=_tree_with_pasals(n))


def test_analyze_document_persists_finding_citation_and_redline_for_red_flag() -> None:
    contract = _contract()
    session = FakeSession(contract)
    _segment_first(session, contract, 1)

    outcome = analyze_document(
        session,
        contract_id=contract.id,
        retriever=FakeRetriever([_candidate()]),
        reranker=FakeReranker(),
        classifier=FakeClassifier(RiskClassification.RED_FLAG),
        resolver=FakeResolver(),
        amendment_provider=FakeAmendmentProvider(),
    )

    # Exactly one Finding (Kebutuhan 12.1).
    assert len(session.findings) == 1
    assert session.findings[0].risk_classification == RiskClassification.RED_FLAG.value
    # Guardrail resolved the conflicting provision → grounded Citation (14.1).
    assert outcome.citations_total >= 1
    assert any(c.finding_id == session.findings[0].id for c in session.citations)
    # Red_Flag → a Redline was generated (Kebutuhan 15.1).
    assert outcome.redlines_total == 1
    assert len(session.redlines) == 1
    rl = session.redlines[0]
    # Original phrasing preserved; proposed amendment present (Kebutuhan 15.2/15.3).
    assert rl.original_text == "Isi pasal 1."
    assert rl.proposed_text == "USULAN: Isi pasal 1."


def test_analyze_document_green_flag_has_no_redline() -> None:
    contract = _contract()
    session = FakeSession(contract)
    _segment_first(session, contract, 1)

    outcome = analyze_document(
        session,
        contract_id=contract.id,
        retriever=FakeRetriever([_candidate()]),
        reranker=FakeReranker(),
        classifier=FakeClassifier(RiskClassification.GREEN_FLAG),
        resolver=FakeResolver(),
        amendment_provider=FakeAmendmentProvider(),
    )

    assert len(session.findings) == 1
    assert session.findings[0].risk_classification == RiskClassification.GREEN_FLAG.value
    assert outcome.citations_total >= 1
    assert outcome.redlines_total == 0
    assert session.redlines == []


@pytest.mark.parametrize(
    "support",
    [
        None,  # judge named no provision
        ProvisionReference(jenis_peraturan="UU", nomor="99", tahun=1999, pasal="Pasal 1"),
    ],
    ids=["no-provision", "unresolved-provision"],
)
def test_analyze_document_green_without_citation_becomes_yellow(
    support: ProvisionReference | None,
) -> None:
    """Green requires a verified citation; without one the Clause is Yellow."""
    contract = _contract()
    session = FakeSession(contract)
    _segment_first(session, contract, 1)

    outcome = analyze_document(
        session,
        contract_id=contract.id,
        retriever=FakeRetriever([_candidate()]),
        reranker=FakeReranker(),
        classifier=FakeClassifier(RiskClassification.GREEN_FLAG, green_support=support),
        resolver=FakeResolver(),
        amendment_provider=FakeAmendmentProvider(),
    )

    finding = session.findings[0]
    assert finding.risk_classification == RiskClassification.YELLOW_FLAG.value
    assert finding.no_legal_basis is True
    assert UNVERIFIED_BASIS_ISSUE in finding.issues
    assert outcome.citations_total == 0
    assert EVENT_GREEN_FLAG_UNVERIFIED in [a.event_type for a in session.audit]


def test_analyze_document_records_per_clause_and_run_audit() -> None:
    contract = _contract()
    session = FakeSession(contract)
    _segment_first(session, contract, 2)

    analyze_document(
        session,
        contract_id=contract.id,
        retriever=FakeRetriever([_candidate()]),
        reranker=FakeReranker(),
        classifier=FakeClassifier(RiskClassification.YELLOW_FLAG),
        resolver=FakeResolver(),
        amendment_provider=FakeAmendmentProvider(),
    )

    events = [a.event_type for a in session.audit]
    # Start + completion + one per-Clause entry each (Kebutuhan 22).
    assert "analysis.started" in events
    assert "analysis.completed" in events
    assert events.count(EVENT_CLAUSE_EVALUATED) == 2


def test_analyze_document_isolates_a_clause_failure() -> None:
    contract = _contract()
    session = FakeSession(contract)
    _segment_first(session, contract, 3)

    class SelectiveRetriever:
        def __call__(self, clause_text: str, k: int) -> list[Candidate]:
            if clause_text == "Isi pasal 2.":
                raise RuntimeError("boom")
            return [_candidate()]

    outcome = analyze_document(
        session,
        contract_id=contract.id,
        retriever=SelectiveRetriever(),
        reranker=FakeReranker(),
        classifier=FakeClassifier(RiskClassification.YELLOW_FLAG),
        resolver=FakeResolver(),
        amendment_provider=FakeAmendmentProvider(),
    )

    # Run completes over all Clauses; the middle one errored (Kebutuhan 12.4).
    assert outcome.clauses_total == 3
    assert outcome.clauses_failed == 1
    assert len(session.findings) == 3
    errored = [f for f in session.findings if f.evaluation_error]
    assert len(errored) == 1


# ===========================================================================
# analyze_document — retry only failed or missing Clauses
# ===========================================================================


class _RecordingRetriever(FakeRetriever):
    """Counts retrieval calls, one per evaluated Clause."""

    def __init__(self, candidates: list[Candidate]) -> None:
        super().__init__(candidates)
        self.calls: list[str] = []

    def __call__(self, clause_text: str, k: int) -> list[Candidate]:
        self.calls.append(clause_text)
        return super().__call__(clause_text, k)


def _run_analysis(
    session: FakeSession,
    contract: ContractDocument,
    retriever: FakeRetriever,
    risk: RiskClassification = RiskClassification.RED_FLAG,
) -> AnalysisOutcome:
    return analyze_document(
        session,
        contract_id=contract.id,
        retriever=retriever,
        reranker=FakeReranker(),
        classifier=FakeClassifier(risk),
        resolver=FakeResolver(),
        amendment_provider=FakeAmendmentProvider(),
    )


def _finding_for(session: FakeSession, clause: Clause) -> Finding:
    return next(f for f in session.findings if f.clause_id == clause.id)


def _redlines_for(session: FakeSession, clause: Clause) -> list[Redline]:
    return [r for r in session.redlines if r.clause_id == clause.id]


def test_analyze_retry_evaluates_only_failed_or_missing_clauses() -> None:
    contract = _contract()
    session = FakeSession(contract)
    _segment_first(session, contract, 4)
    c0, c1, c2, c3 = list(contract.clauses)
    _run_analysis(session, contract, FakeRetriever([_candidate()]))

    # Clause 0: successful with user validation. Clause 1: error Finding.
    # Clause 2: Finding removed (interrupted run). Clause 3: successful Red
    # Flag with a Redline the user already accepted.
    f0 = _finding_for(session, c0)
    f0.validation_status = "accepted"
    f0.validation_reason = "sudah sesuai"
    f0.feedback = "catatan"
    _finding_for(session, c1).evaluation_error = True
    session.delete(_finding_for(session, c2))
    f3 = _finding_for(session, c3)
    rl3 = _redlines_for(session, c3)[0]
    rl3.decision = "accepted"

    retriever = _RecordingRetriever([_candidate()])
    outcome = _run_analysis(session, contract, retriever)

    assert retriever.calls == ["Isi pasal 2.", "Isi pasal 3."]
    assert outcome.clauses_total == 4
    assert outcome.clauses_evaluated == 2
    assert outcome.clauses_skipped == 2
    assert outcome.clauses_failed == 0
    assert outcome.finding_ids[0] == f0.id
    assert outcome.finding_ids[3] == f3.id

    # Successful Findings are the same objects with identical user state.
    assert _finding_for(session, c0) is f0
    assert (f0.validation_status, f0.validation_reason, f0.feedback) == (
        "accepted",
        "sudah sesuai",
        "catatan",
    )
    assert _finding_for(session, c3) is f3
    assert _redlines_for(session, c3) == [rl3]
    assert rl3.decision == "accepted"

    # The retried Clauses now hold fresh, successful Findings.
    assert _finding_for(session, c1).evaluation_error is False
    assert _finding_for(session, c2).evaluation_error is False


def _attach_redlines(session: FakeSession, contract: ContractDocument) -> None:
    """Mirror the ORM ``clause.redlines`` relationship on the fake session."""
    for c in contract.clauses:
        c.__dict__["redlines"] = [r for r in session.redlines if r.clause_id == c.id]


def test_analyze_all_success_document_runs_full_rerun_and_cleans() -> None:
    # Superseded: previously an all-success document evaluated nothing.
    contract = _contract()
    session = FakeSession(contract)
    _segment_first(session, contract, 3)
    first = _run_analysis(session, contract, FakeRetriever([_candidate()]))
    assert first.mode == "retry_failed"
    for f in session.findings:
        f.validation_status = "accepted"
        f.feedback = "catatan"
    _attach_redlines(session, contract)
    old_finding_ids = {f.id for f in session.findings}
    old_redline_ids = {r.id for r in session.redlines}
    audit_before = len(session.audit)

    retriever = _RecordingRetriever([_candidate()])
    outcome = _run_analysis(session, contract, retriever)

    assert outcome.mode == "full_rerun"
    assert len(retriever.calls) == 3
    assert outcome.clauses_total == 3
    assert outcome.clauses_evaluated == 3
    assert outcome.clauses_skipped == 0
    assert outcome.clauses_failed == 0
    assert len(session.findings) == 3
    assert {f.id for f in session.findings}.isdisjoint(old_finding_ids)
    assert {r.id for r in session.redlines}.isdisjoint(old_redline_ids)
    assert len(session.redlines) == 3
    assert all(f.validation_status in (None, "none") for f in session.findings)
    assert all(f.feedback is None for f in session.findings)
    # Audit is append-only and records the mode.
    assert len(session.audit) > audit_before
    new = session.audit[audit_before:]
    started = next(a for a in new if a.event_type == "analysis.started")
    completed = next(a for a in new if a.event_type == "analysis.completed")
    assert started.new_value["mode"] == "full_rerun"
    assert completed.new_value["mode"] == "full_rerun"


def test_analyze_mixed_document_uses_retry_failed_mode() -> None:
    contract = _contract()
    session = FakeSession(contract)
    _segment_first(session, contract, 2)
    c0, c1 = list(contract.clauses)
    _run_analysis(session, contract, FakeRetriever([_candidate()]))
    f0 = _finding_for(session, c0)
    _finding_for(session, c1).evaluation_error = True

    outcome = _run_analysis(session, contract, _RecordingRetriever([_candidate()]))

    assert outcome.mode == "retry_failed"
    assert outcome.clauses_evaluated == 1
    assert outcome.clauses_skipped == 1
    assert _finding_for(session, c0) is f0


def test_analyze_approved_document_is_rejected_and_nothing_changes() -> None:
    contract = _contract()
    session = FakeSession(contract)
    _segment_first(session, contract, 2)
    _run_analysis(session, contract, FakeRetriever([_candidate()]))
    contract.review_status = ReviewStatus.SELESAI.value
    findings_before = list(session.findings)
    redlines_before = list(session.redlines)
    audit_before = len(session.audit)
    commits_before = session.commits

    retriever = _RecordingRetriever([_candidate()])
    with pytest.raises(ContractAlreadyApprovedError):
        _run_analysis(session, contract, retriever)

    assert retriever.calls == []
    assert contract.review_status == ReviewStatus.SELESAI.value
    assert session.findings == findings_before
    assert session.redlines == redlines_before
    assert len(session.audit) == audit_before
    assert session.commits == commits_before


def test_analyze_full_rerun_isolates_a_mid_way_failure() -> None:
    contract = _contract()
    session = FakeSession(contract)
    _segment_first(session, contract, 3)
    _run_analysis(session, contract, FakeRetriever([_candidate()]))

    class SelectiveRetriever(FakeRetriever):
        def __call__(self, clause_text: str, k: int) -> list[Candidate]:
            if clause_text == "Isi pasal 2.":
                raise RuntimeError("boom")
            return super().__call__(clause_text, k)

    outcome = _run_analysis(session, contract, SelectiveRetriever([_candidate()]))

    assert outcome.mode == "full_rerun"
    assert outcome.clauses_total == 3
    assert outcome.clauses_evaluated == 3
    assert outcome.clauses_failed == 1
    assert len(session.findings) == 3
    assert len([f for f in session.findings if f.evaluation_error]) == 1

def test_analyze_retry_persistence_error_is_isolated_and_retried_next_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    contract = _contract()
    session = FakeSession(contract)
    _segment_first(session, contract, 3)
    c0, c1, c2 = list(contract.clauses)
    real_persist = review_orchestrator._persist_clause_result
    failing: set[uuid.UUID] = {c1.id, c2.id}

    def flaky_persist(session_, **kwargs):  # noqa: ANN001, ANN003
        clause = kwargs["clause"]
        if clause.id in failing and not kwargs["result"].evaluation_error:
            raise RuntimeError("db hiccup")
        return real_persist(session_, **kwargs)

    monkeypatch.setattr(review_orchestrator, "_persist_clause_result", flaky_persist)
    first = _run_analysis(session, contract, FakeRetriever([_candidate()]))
    assert first.clauses_failed == 2
    assert session.rollbacks == 2
    f0 = _finding_for(session, c0)

    # Next run: only clause 1 still fails to persist.
    failing.discard(c2.id)
    retriever = _RecordingRetriever([_candidate()])
    second = _run_analysis(session, contract, retriever)

    assert retriever.calls == ["Isi pasal 2.", "Isi pasal 3."]
    assert second.clauses_evaluated == 2
    assert second.clauses_skipped == 1
    assert second.clauses_failed == 1
    # One rollback for the still-failing clause; the retried success did not roll back.
    assert session.rollbacks == 3
    assert _finding_for(session, c0) is f0
    assert _finding_for(session, c1).evaluation_error is True
    assert _finding_for(session, c2).evaluation_error is False
    evaluated_for_c2 = [
        a for a in session.audit if a.resource_ref == f"clause:{c2.id}"
    ]
    assert len(evaluated_for_c2) == 2  # one from each run


def test_analyze_outcome_new_fields_default_to_zero() -> None:
    outcome = AnalysisOutcome(
        analysis_id=uuid.uuid4(), contract_id=uuid.uuid4(), status="completed"
    )

    assert outcome.clauses_evaluated == 0
    assert outcome.clauses_skipped == 0
    assert outcome.clauses_total == 0
    assert outcome.clauses_failed == 0


# ===========================================================================
# run_review_pipeline — full composition + pipeline audit bracket
# ===========================================================================


def test_run_review_pipeline_composes_stages_and_brackets_with_audit() -> None:
    contract = _contract()
    session = FakeSession(contract)

    result = run_review_pipeline(
        session,
        contract=contract,
        document_tree=_tree_with_pasals(2),
        retriever=FakeRetriever([_candidate()]),
        reranker=FakeReranker(),
        risk_classifier=FakeClassifier(RiskClassification.RED_FLAG),
        resolver=FakeResolver(),
        amendment_provider=FakeAmendmentProvider(),
    )

    assert result.segmentation.clauses_total == 2
    assert len(result.analysis.finding_ids) == 2
    # Each Red_Flag Clause produced a Redline.
    assert result.analysis.redlines_total == 2

    events = [a.event_type for a in session.audit]
    # Pipeline-level bracket + the stage events are all present (Kebutuhan 22).
    assert EVENT_PIPELINE_STARTED in events
    assert EVENT_PIPELINE_COMPLETED in events
    assert EVENT_CLAUSES_SEGMENTED in events
    assert "analysis.started" in events
    assert "analysis.completed" in events


# ===========================================================================
# A Red_Flag must carry a Citation of the provision it violates
# ===========================================================================


class _UnresolvingResolver:
    """Knowledge_Base has no record for any reference (all suppressed)."""

    def resolve(self, reference: ProvisionReference) -> ResolvedRecord | None:
        return None


def test_red_flag_with_unresolved_provision_is_downgraded_to_yellow() -> None:
    contract = _contract()
    session = FakeSession(contract)
    _segment_first(session, contract, 1)

    analyze_document(
        session,
        contract_id=contract.id,
        retriever=FakeRetriever([_candidate()]),
        reranker=FakeReranker(),
        classifier=FakeClassifier(RiskClassification.RED_FLAG),
        resolver=_UnresolvingResolver(),
        amendment_provider=FakeAmendmentProvider(),
        jurisdiction=UNDETERMINED,
    )

    finding = session.findings[0]
    # Never a Red_Flag without a Citation of the violated provision.
    assert finding.risk_classification == RiskClassification.YELLOW_FLAG.value
    assert finding.no_legal_basis is True
    assert not [c for c in session.citations if c.finding_id == finding.id]
    assert any("diturunkan dari Red_Flag" in i for i in finding.issues)
    downgrades = [a for a in session.audit if a.event_type == "finding.red_flag_downgraded"]
    assert len(downgrades) == 1
    assert downgrades[0].new_value["conflicting_provision"]["nomor"] == "11"
    # The Redline gate follows the persisted (downgraded) risk: Yellow still gets one.
    assert len(session.redlines) == 1


def test_red_flag_with_resolved_provision_stays_red() -> None:
    contract = _contract()
    session = FakeSession(contract)
    _segment_first(session, contract, 1)

    analyze_document(
        session,
        contract_id=contract.id,
        retriever=FakeRetriever([_candidate()]),
        reranker=FakeReranker(),
        classifier=FakeClassifier(RiskClassification.RED_FLAG),
        resolver=FakeResolver(),
        amendment_provider=FakeAmendmentProvider(),
        jurisdiction=UNDETERMINED,
    )

    assert session.findings[0].risk_classification == RiskClassification.RED_FLAG.value
    assert not [a for a in session.audit if a.event_type == "finding.red_flag_downgraded"]
