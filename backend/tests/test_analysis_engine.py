"""Tests for the Analysis_Engine clause-by-clause orchestration (Task 15.2).

Covers ``app.services.analysis_engine``: the per-Clause evaluation
(:func:`evaluate_clause`) and the whole-document orchestration
(:func:`analyze_contract`), plus the ``POST /contracts/{id}/analyze`` endpoint.

Requirements under test
-----------------------
- **Kebutuhan 12.1** — each Clause is evaluated individually and produces exactly
  one Finding.
- **Kebutuhan 12.3** — the Finding references every reranked chunk used
  (``used_chunk_refs``).
- **Kebutuhan 12.4** — a single Clause's evaluation failure yields an error
  Finding, the run continues over the remaining Clauses, and previously produced
  Findings are preserved.

Environment note
----------------
These tests use neither a live PostgreSQL / cross-encoder nor the network. The
retrieve / rerank / Legal_Knowledge_API steps are injected as fakes, and the ORM
persistence is exercised through a lightweight fake ``Session`` that mimics the
small surface the orchestration uses (``get`` / ``query...one_or_none`` / ``add``
/ ``flush`` / ``commit`` / ``delete`` / ``rollback``). This mirrors the
fake-session style used by the other service tests.
"""

from __future__ import annotations

import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.contracts import get_analysis_session_factory
from app.api.contracts import router as contracts_router
from app.auth import AUTH_REQUIRED_MESSAGE, get_auth_backend
from app.auth.dependencies import StaticTokenAuthBackend, build_authenticated_user
from app.db import get_db
from app.models.audit_log import AuditLog
from app.models.clause import Clause
from app.models.contract_document import ContractDocument
from app.models.enums import (
    ClauseType,
    IndexSourceType,
    ReviewStatus,
    RiskClassification,
    UserRole,
)
from app.models.finding import Finding
from app.services.analysis_engine import (
    ERROR_RISK_CLASSIFICATION,
    ContractNotFoundError,
    ContractNotParsedError,
    analyze_contract,
    chunk_ref,
    evaluate_clause,
)
from app.services.legal_knowledge_api_client import CandidateDoc, FetchResult
from app.services.reranking import RankedCandidate
from app.services.retrieval import Candidate
from app.services.risk_classification import ClassificationResult

# ---------------------------------------------------------------------------
# Builders
# ---------------------------------------------------------------------------


def _clause(
    *,
    text: str = "Pasal 1 kerahasiaan informasi.",
    clause_type: ClauseType = ClauseType.CONFIDENTIALITY,
    order_index: int = 0,
    clause_id: uuid.UUID | None = None,
    contract_id: uuid.UUID | None = None,
) -> Clause:
    """Build a Clause without touching the database."""
    clause = Clause(
        contract_id=contract_id or uuid.uuid4(),
        order_index=order_index,
        clause_type=clause_type.value,
        text=text,
        node_path="Pasal 1",
    )
    clause.id = clause_id or uuid.uuid4()
    return clause


def _candidate(*, text: str = "chunk text", chunk_id: uuid.UUID | None = None) -> Candidate:
    return Candidate(
        chunk_id=chunk_id or uuid.uuid4(),
        source_type=IndexSourceType.REGULATION_DOCUMENT,
        source_id=uuid.uuid4(),
        pasal="Pasal 1",
        ayat=None,
        text=text,
        dense_score=0.0,
        sparse_score=0.0,
        combined_score=0.5,
    )


# ---------------------------------------------------------------------------
# Fakes for the pipeline seams
# ---------------------------------------------------------------------------


class FakeRetriever:
    """Returns a preconfigured candidate list and records call args."""

    def __init__(self, candidates: list[Candidate]) -> None:
        self._candidates = candidates
        self.calls: list[tuple[str, int]] = []

    def __call__(self, clause_text: str, k: int) -> list[Candidate]:
        self.calls.append((clause_text, k))
        return list(self._candidates)


class FakeReranker:
    """Reranks by wrapping candidates with descending synthetic scores."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def __call__(self, clause_text: str, candidates: list[Candidate]) -> list[RankedCandidate]:
        self.calls.append(clause_text)
        n = len(candidates)
        return [
            RankedCandidate(candidate=c, rerank_score=float(n - i))
            for i, c in enumerate(candidates)
        ]


class RaisingRetriever:
    """Raises to simulate a per-Clause pipeline failure (Kebutuhan 12.4)."""

    def __call__(self, clause_text: str, k: int) -> list[Candidate]:
        raise RuntimeError("retrieval backend unavailable")


class FakeClassifier:
    """Risk classifier seam that returns a fixed classification offline.

    The default classifier would consult the deployment-mode LLM judge (which
    raises without a network). Tests inject this so the orchestration runs
    offline; it mirrors the no-legal-basis rule (Kebutuhan 13.5) when no evidence
    is supplied so the Finding's ``no_legal_basis`` flag stays correct.
    """

    def __init__(
        self, risk: RiskClassification = RiskClassification.YELLOW_FLAG
    ) -> None:
        self._risk = risk
        self.calls: list[tuple[str, int]] = []

    def __call__(
        self, clause_text: str, evidence: list[RankedCandidate]
    ) -> ClassificationResult:
        self.calls.append((clause_text, len(evidence)))
        if not evidence:
            return ClassificationResult(
                risk_classification=RiskClassification.YELLOW_FLAG,
                no_legal_basis=True,
            )
        return ClassificationResult(
            risk_classification=self._risk, no_legal_basis=False
        )


# ---------------------------------------------------------------------------
# Fake session for analyze_contract
# ---------------------------------------------------------------------------


class _FakeQuery:
    def __init__(self, findings: list[Finding], clause_id: uuid.UUID | None = None) -> None:
        self._findings = findings
        self._clause_id = clause_id

    def filter(self, criterion) -> _FakeQuery:  # noqa: ANN001 - SQLAlchemy expr
        # The only filter used is Finding.clause_id == <value>; pull the value
        # off the BinaryExpression's right-hand side.
        value = getattr(criterion.right, "value", None)
        return _FakeQuery(self._findings, value)

    def one_or_none(self) -> Finding | None:
        for f in self._findings:
            if f.clause_id == self._clause_id:
                return f
        return None


class FakeSession:
    """Minimal Session mimicking the surface analyze_contract uses."""

    def __init__(self, contract: ContractDocument | None) -> None:
        self._contract = contract
        self.findings: list[Finding] = []
        self.audit: list[AuditLog] = []
        self.commits = 0
        self.rollbacks = 0
        self._pending: list[object] = []

    def get(self, model, pk):  # noqa: ANN001
        if model is ContractDocument and self._contract is not None and self._contract.id == pk:
            return self._contract
        return None

    def query(self, model):  # noqa: ANN001
        assert model is Finding
        return _FakeQuery(self.findings)

    def add(self, obj: object) -> None:
        self._pending.append(obj)
        if isinstance(obj, AuditLog):
            self.audit.append(obj)
        if isinstance(obj, Finding):
            self.findings.append(obj)

    def delete(self, obj: object) -> None:
        if obj in self.findings:
            self.findings.remove(obj)

    def flush(self) -> None:
        for obj in self._pending:
            if getattr(obj, "id", None) is None:
                obj.id = uuid.uuid4()
        self._pending.clear()

    def commit(self) -> None:
        self.commits += 1

    def rollback(self) -> None:
        self.rollbacks += 1

    def close(self) -> None:
        pass


def _contract_with_clauses(clauses: list[Clause]) -> ContractDocument:
    contract = ContractDocument(nama_file="c.pdf", format="pdf", file_ref="s3://c")
    contract.id = uuid.uuid4()
    for cl in clauses:
        cl.contract_id = contract.id
    # Bypass the relationship loader with the in-memory list.
    contract.__dict__["clauses"] = clauses
    return contract


# ===========================================================================
# evaluate_clause — one Finding per Clause (Kebutuhan 12.1, 12.3)
# ===========================================================================


def test_evaluate_clause_references_every_reranked_chunk() -> None:
    cands = [_candidate(text=f"c{i}") for i in range(3)]
    retriever = FakeRetriever(cands)
    reranker = FakeReranker()
    clause = _clause()

    result = evaluate_clause(
        clause, retriever=retriever, reranker=reranker, classifier=FakeClassifier()
    )

    # Exactly one Finding for the Clause, referencing every reranked chunk (12.3).
    assert result.clause_id == clause.id
    assert result.used_chunk_refs == [chunk_ref(c) for c in cands]
    assert result.evaluation_error is False
    assert result.no_legal_basis is False
    # Risk classification (Task 16.1) assigned the Finding's classification.
    assert result.risk_classification is RiskClassification.YELLOW_FLAG
    # Clause text drove both retrieval and rerank.
    assert retriever.calls[0][0] == clause.text
    assert reranker.calls == [clause.text]


def test_evaluate_clause_no_candidates_flags_no_legal_basis() -> None:
    retriever = FakeRetriever([])
    reranker = FakeReranker()

    result = evaluate_clause(
        _clause(), retriever=retriever, reranker=reranker, classifier=FakeClassifier()
    )

    assert result.used_chunk_refs == []
    assert result.no_legal_basis is True
    assert result.evaluation_error is False
    # No candidates → reranker is not called.
    assert reranker.calls == []


def test_evaluate_clause_empty_text_is_no_basis_without_querying() -> None:
    retriever = FakeRetriever([_candidate()])
    reranker = FakeReranker()

    result = evaluate_clause(
        _clause(text="   "),
        retriever=retriever,
        reranker=reranker,
        classifier=FakeClassifier(),
    )

    assert result.no_legal_basis is True
    assert result.used_chunk_refs == []
    assert retriever.calls == []  # never queried with an empty clause


def test_evaluate_clause_consults_legal_knowledge_api_when_fetcher_supplied() -> None:
    retriever = FakeRetriever([_candidate()])
    reranker = FakeReranker()
    seen: list[str] = []

    def fetcher(context):  # noqa: ANN001
        seen.append(context.text)
        return FetchResult(candidates=(CandidateDoc(title="UU"),), attempts=1)

    result = evaluate_clause(
        _clause(text="klausa"),
        retriever=retriever,
        reranker=reranker,
        classifier=FakeClassifier(),
        fetcher=fetcher,
    )

    assert result.legal_knowledge_api_consulted is True
    assert seen == ["klausa"]


def test_evaluate_clause_fetch_fallback_is_non_fatal() -> None:
    retriever = FakeRetriever([_candidate()])
    reranker = FakeReranker()

    def fetcher(context):  # noqa: ANN001
        return FetchResult(fallback=True, attempts=3)

    result = evaluate_clause(
        _clause(),
        retriever=retriever,
        reranker=reranker,
        classifier=FakeClassifier(),
        fetcher=fetcher,
    )

    # Fallback does not abort the Clause; we still produce a normal Finding.
    assert result.evaluation_error is False
    assert result.legal_knowledge_api_consulted is False
    assert result.used_chunk_refs  # evidence still recorded from rerank


def test_evaluate_clause_failure_yields_error_finding() -> None:
    result = evaluate_clause(
        _clause(), retriever=RaisingRetriever(), reranker=FakeReranker()
    )

    assert result.evaluation_error is True
    assert result.no_legal_basis is True
    assert result.used_chunk_refs == []
    assert result.risk_classification is ERROR_RISK_CLASSIFICATION
    assert result.error_detail == "RuntimeError"


# ===========================================================================
# analyze_contract — orchestration & failure isolation (Kebutuhan 12.1, 12.4)
# ===========================================================================


def test_analyze_contract_persists_one_finding_per_clause() -> None:
    clauses = [_clause(order_index=i, text=f"Pasal {i}") for i in range(3)]
    contract = _contract_with_clauses(clauses)
    session = FakeSession(contract)

    result = analyze_contract(
        session,
        contract_id=contract.id,
        retriever=FakeRetriever([_candidate()]),
        reranker=FakeReranker(),
        classifier=FakeClassifier(),
    )

    assert result.status == "completed"
    assert result.clauses_total == 3
    assert result.clauses_failed == 0
    # Exactly one Finding per Clause (Kebutuhan 12.1).
    assert len(session.findings) == 3
    assert {f.clause_id for f in session.findings} == {c.id for c in clauses}
    assert len(result.finding_ids) == 3


def test_analyze_contract_isolates_one_clause_failure_and_preserves_rest() -> None:
    clauses = [_clause(order_index=i, text=f"Pasal {i}") for i in range(3)]
    contract = _contract_with_clauses(clauses)
    session = FakeSession(contract)

    # A retriever that raises only for the middle clause's text.
    class SelectiveRetriever:
        def __call__(self, clause_text: str, k: int) -> list[Candidate]:
            if clause_text == "Pasal 1":
                raise RuntimeError("boom")
            return [_candidate()]

    result = analyze_contract(
        session,
        contract_id=contract.id,
        retriever=SelectiveRetriever(),
        reranker=FakeReranker(),
        classifier=FakeClassifier(),
    )

    # The run completes over all clauses; only the middle one errored (12.4).
    assert result.clauses_total == 3
    assert result.clauses_failed == 1
    assert len(session.findings) == 3

    by_clause = {f.clause_id: f for f in session.findings}
    # The two good clauses keep real Findings; the failed one is an error Finding.
    assert by_clause[clauses[0].id].evaluation_error is False
    assert by_clause[clauses[1].id].evaluation_error is True
    assert by_clause[clauses[2].id].evaluation_error is False
    # Prior Findings preserved: the good clauses carry evidence refs.
    assert by_clause[clauses[0].id].used_chunk_refs
    assert by_clause[clauses[2].id].used_chunk_refs
    assert by_clause[clauses[1].id].used_chunk_refs == []


def test_analyze_contract_records_start_and_completion_audit_entries() -> None:
    clauses = [_clause()]
    contract = _contract_with_clauses(clauses)
    session = FakeSession(contract)

    analyze_contract(
        session,
        contract_id=contract.id,
        retriever=FakeRetriever([_candidate()]),
        reranker=FakeReranker(),
        classifier=FakeClassifier(),
    )

    events = [a.event_type for a in session.audit]
    assert "analysis.started" in events
    assert "analysis.completed" in events


def test_analyze_contract_unknown_contract_raises() -> None:
    session = FakeSession(None)
    with pytest.raises(ContractNotFoundError):
        analyze_contract(
            session,
            contract_id=uuid.uuid4(),
            retriever=FakeRetriever([]),
            reranker=FakeReranker(),
        )


def test_analyze_contract_without_clauses_raises() -> None:
    contract = _contract_with_clauses([])
    session = FakeSession(contract)
    with pytest.raises(ContractNotParsedError):
        analyze_contract(
            session,
            contract_id=contract.id,
            retriever=FakeRetriever([]),
            reranker=FakeReranker(),
        )


def test_analyze_contract_reanalysis_replaces_prior_finding() -> None:
    clauses = [_clause()]
    contract = _contract_with_clauses(clauses)
    session = FakeSession(contract)

    analyze_contract(
        session,
        contract_id=contract.id,
        retriever=FakeRetriever([_candidate()]),
        reranker=FakeReranker(),
        classifier=FakeClassifier(),
    )
    first_count = len(session.findings)

    analyze_contract(
        session,
        contract_id=contract.id,
        retriever=FakeRetriever([_candidate(), _candidate()]),
        reranker=FakeReranker(),
        classifier=FakeClassifier(),
    )

    # Still exactly one Finding per Clause after re-analysis (Kebutuhan 12.1).
    assert first_count == 1
    assert len(session.findings) == 1


# ===========================================================================
# POST /contracts/{id}/analyze endpoint
# ===========================================================================


def _app_with_overrides(session: FakeSession, backend: StaticTokenAuthBackend) -> FastAPI:
    app = FastAPI()
    app.include_router(contracts_router)
    app.dependency_overrides[get_db] = lambda: session
    app.dependency_overrides[get_auth_backend] = lambda: backend
    # Background jobs open their own session; hand them the same fake.
    app.dependency_overrides[get_analysis_session_factory] = lambda: (lambda: session)
    return app


def test_analyze_endpoint_returns_analysis_id_and_status() -> None:
    clauses = [_clause(order_index=i, text=f"Pasal {i}") for i in range(2)]
    contract = _contract_with_clauses(clauses)
    session = FakeSession(contract)

    backend = StaticTokenAuthBackend()
    backend.register(
        "legal-token",
        build_authenticated_user(auth_identity="u1", roles=[UserRole.LEGAL_REVIEWER]),
    )

    # Inject deterministic pipeline seams via a monkeypatch-free override: the
    # endpoint builds its own defaults, so stub the retrieval/rerank through the
    # analysis_engine module-level functions used by the default seams.
    import app.services.analysis_engine as engine

    original_retrieve = engine.retrieve
    original_rerank = engine.rerank
    original_classify = engine.classify
    engine.retrieve = lambda text, k, session=None: [_candidate()]  # type: ignore[assignment]
    engine.rerank = lambda text, cands: [  # type: ignore[assignment]
        RankedCandidate(candidate=c, rerank_score=1.0) for c in cands
    ]
    engine.classify = lambda text, evidence, provider=None: ClassificationResult(  # type: ignore[assignment]
        risk_classification=RiskClassification.GREEN_FLAG, no_legal_basis=False
    )
    try:
        app = _app_with_overrides(session, backend)
        client = TestClient(app)
        resp = client.post(
            f"/contracts/{contract.id}/analyze",
            headers={"Authorization": "Bearer legal-token"},
        )
    finally:
        engine.retrieve = original_retrieve
        engine.rerank = original_rerank
        engine.classify = original_classify

    assert resp.status_code == 202
    assert resp.json() == {"contract_id": str(contract.id), "status": "running"}

    # TestClient finishes background tasks before returning, so the run is done.
    status_resp = client.get(
        f"/contracts/{contract.id}/analysis-status",
        headers={"Authorization": "Bearer legal-token"},
    )
    assert status_resp.status_code == 200
    state = status_resp.json()
    assert state["running"] is False
    assert state["last_error"] is None
    body = state["last_result"]
    assert body["status"] == "completed"
    assert body["contract_id"] == str(contract.id)
    assert body["clauses_total"] == 2
    assert body["clauses_failed"] == 0
    assert len(body["finding_ids"]) == 2
    uuid.UUID(body["analysis_id"])  # well-formed id


def _endpoint_backend() -> StaticTokenAuthBackend:
    backend = StaticTokenAuthBackend()
    backend.register(
        "legal-token",
        build_authenticated_user(auth_identity="u1", roles=[UserRole.LEGAL_REVIEWER]),
    )
    return backend


def _stub_engine_seams(monkeypatch: pytest.MonkeyPatch, retrieve_calls: list[str]) -> None:
    """Offline retrieval/rerank/classify; records every retrieval call."""
    import app.services.analysis_engine as engine

    def _retrieve(text, k, session=None):  # noqa: ANN001, ANN202
        retrieve_calls.append(text)
        return [_candidate()]

    monkeypatch.setattr(engine, "retrieve", _retrieve)
    monkeypatch.setattr(
        engine,
        "rerank",
        lambda text, cands: [RankedCandidate(candidate=c, rerank_score=1.0) for c in cands],
    )
    monkeypatch.setattr(
        engine,
        "classify",
        lambda text, evidence, provider=None: ClassificationResult(
            risk_classification=RiskClassification.GREEN_FLAG, no_legal_basis=False
        ),
    )


def _analyze_via_endpoint(session: FakeSession, contract_id: uuid.UUID) -> dict:
    """Start a run, let the background job finish, and return its result summary."""
    client = TestClient(_app_with_overrides(session, _endpoint_backend()))
    headers = {"Authorization": "Bearer legal-token"}
    resp = client.post(f"/contracts/{contract_id}/analyze", headers=headers)
    assert resp.status_code == 202
    state = client.get(f"/contracts/{contract_id}/analysis-status", headers=headers).json()
    assert state["running"] is False
    assert state["last_error"] is None, state["last_error"]
    return state["last_result"]


def test_analyze_endpoint_second_run_is_full_rerun(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Superseded: a second run over an all-success document used to evaluate nothing.
    clauses = [_clause(order_index=i, text=f"Pasal {i + 1} kerahasiaan.") for i in range(2)]
    contract = _contract_with_clauses(clauses)
    session = FakeSession(contract)
    retrieve_calls: list[str] = []
    _stub_engine_seams(monkeypatch, retrieve_calls)

    first = _analyze_via_endpoint(session, contract.id)
    assert first["clauses_total"] == 2
    assert first["clauses_evaluated"] == 2
    assert first["clauses_skipped"] == 0
    assert first["mode"] == "retry_failed"
    assert len(retrieve_calls) == 2

    second = _analyze_via_endpoint(session, contract.id)
    assert second["mode"] == "full_rerun"
    assert second["clauses_total"] == 2
    assert second["clauses_evaluated"] == 2
    assert second["clauses_skipped"] == 0
    assert second["clauses_failed"] == 0
    assert second["finding_ids"] != first["finding_ids"]
    assert len(retrieve_calls) == 4
    assert len(session.findings) == 2


def test_analyze_endpoint_approved_document_returns_409(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clauses = [_clause(order_index=0, text="Pasal 1 kerahasiaan.")]
    contract = _contract_with_clauses(clauses)
    contract.review_status = ReviewStatus.SELESAI.value
    session = FakeSession(contract)
    retrieve_calls: list[str] = []
    _stub_engine_seams(monkeypatch, retrieve_calls)

    client = TestClient(_app_with_overrides(session, _endpoint_backend()))
    resp = client.post(
        f"/contracts/{contract.id}/analyze",
        headers={"Authorization": "Bearer legal-token"},
    )

    assert resp.status_code == 409
    assert resp.json()["detail"] == "Dokumen sudah disetujui; analisis ulang tidak diizinkan."
    assert retrieve_calls == []
    assert contract.review_status == ReviewStatus.SELESAI.value
    assert session.findings == []
    assert session.audit == []

def test_analyze_endpoint_retries_only_the_error_finding(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clauses = [_clause(order_index=i, text=f"Pasal {i + 1} kerahasiaan.") for i in range(2)]
    contract = _contract_with_clauses(clauses)
    session = FakeSession(contract)
    retrieve_calls: list[str] = []
    _stub_engine_seams(monkeypatch, retrieve_calls)

    failed = Finding(
        clause_id=clauses[0].id,
        risk_classification=RiskClassification.YELLOW_FLAG.value,
        no_legal_basis=True,
        evaluation_error=True,
        used_chunk_refs=[],
        issues=[],
    )
    failed.id = uuid.uuid4()
    ok = Finding(
        clause_id=clauses[1].id,
        risk_classification=RiskClassification.GREEN_FLAG.value,
        no_legal_basis=False,
        evaluation_error=False,
        used_chunk_refs=[],
        issues=[],
    )
    ok.id = uuid.uuid4()
    session.findings.extend([failed, ok])

    body = _analyze_via_endpoint(session, contract.id)

    assert body["clauses_total"] == 2
    assert body["clauses_evaluated"] == 1
    assert body["clauses_skipped"] == 1
    assert body["clauses_failed"] == 0
    assert len(retrieve_calls) == 1
    assert body["finding_ids"][1] == str(ok.id)
    assert body["finding_ids"][0] != str(failed.id)
    assert ok in session.findings
    assert failed not in session.findings


def test_all_clauses_analyzed_requires_a_successful_finding_for_every_clause() -> None:
    from app.api.contracts import _all_clauses_analyzed

    clauses = [_clause(order_index=i, text=f"Pasal {i + 1}") for i in range(2)]
    contract = _contract_with_clauses(clauses)
    session = FakeSession(contract)
    assert _all_clauses_analyzed(session, contract) is False  # no findings yet

    def _finding(clause: Clause, *, error: bool) -> Finding:
        f = Finding(
            clause_id=clause.id,
            risk_classification=RiskClassification.GREEN_FLAG.value,
            no_legal_basis=False,
            evaluation_error=error,
            used_chunk_refs=[],
            issues=[],
        )
        f.id = uuid.uuid4()
        return f

    session.findings.extend([_finding(clauses[0], error=False), _finding(clauses[1], error=True)])
    assert _all_clauses_analyzed(session, contract) is False  # one failed

    session.findings[1].evaluation_error = False
    assert _all_clauses_analyzed(session, contract) is True


def test_analyze_endpoint_requires_authentication() -> None:
    contract = _contract_with_clauses([_clause()])
    session = FakeSession(contract)
    app = _app_with_overrides(session, StaticTokenAuthBackend())
    client = TestClient(app)

    resp = client.post(f"/contracts/{contract.id}/analyze")

    assert resp.status_code == 401
    assert resp.json()["detail"] == AUTH_REQUIRED_MESSAGE


def test_analyze_endpoint_unknown_contract_returns_404() -> None:
    session = FakeSession(None)
    backend = StaticTokenAuthBackend()
    backend.register(
        "legal-token",
        build_authenticated_user(auth_identity="u1", roles=[UserRole.LEGAL_REVIEWER]),
    )
    app = _app_with_overrides(session, backend)
    client = TestClient(app)

    resp = client.post(
        f"/contracts/{uuid.uuid4()}/analyze",
        headers={"Authorization": "Bearer legal-token"},
    )

    assert resp.status_code == 404


def test_analyze_endpoint_unparsed_contract_reports_error_in_status() -> None:
    # No Clauses and no stored bytes: the background parse step fails, and the
    # failure is reported through the status endpoint instead of the 202 response.
    contract = _contract_with_clauses([])
    session = FakeSession(contract)
    backend = StaticTokenAuthBackend()
    backend.register(
        "legal-token",
        build_authenticated_user(auth_identity="u1", roles=[UserRole.LEGAL_REVIEWER]),
    )
    app = _app_with_overrides(session, backend)
    client = TestClient(app)
    headers = {"Authorization": "Bearer legal-token"}

    resp = client.post(f"/contracts/{contract.id}/analyze", headers=headers)
    assert resp.status_code == 202

    state = client.get(f"/contracts/{contract.id}/analysis-status", headers=headers).json()
    assert state["running"] is False
    assert state["last_result"] is None
    assert state["last_error"]


def test_analyze_endpoint_rejects_second_start_while_running() -> None:
    import app.services.analysis_jobs as analysis_jobs

    contract = _contract_with_clauses([_clause()])
    session = FakeSession(contract)
    backend = _endpoint_backend()
    analysis_jobs.try_start(contract.id)  # simulate an active run
    try:
        client = TestClient(_app_with_overrides(session, backend))
        resp = client.post(
            f"/contracts/{contract.id}/analyze",
            headers={"Authorization": "Bearer legal-token"},
        )
    finally:
        analysis_jobs.finish(contract.id, error="reset")

    assert resp.status_code == 409
    assert session.findings == []
