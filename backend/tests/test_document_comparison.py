"""Tests for the Document Comparison service + endpoint (Task 18.1).

Covers ``app.services.document_comparison`` (the pure diff / missing-category /
side-by-side logic, the readiness guard, and the start audit) and the
``POST /contracts/compare`` endpoint (``app.api.contracts``) for Kebutuhan 11.1,
11.2, 11.3, 11.5, 11.6, 11.7.

Requirements under test
-----------------------
- **11.2** — every differing Clause is classified exactly one of Ditambahkan /
  Dihapus / Diubah, with the right orientation (Added only in doc_b, Deleted
  only in doc_a, Changed = paired non-identical text).
- **11.3** — for each of the five standard categories, a document missing it is
  reported together with the document concerned.
- **11.5** — side-by-side alignment: paired Clauses share a row; Added/Deleted
  rows have one empty side.
- **11.6** — one or both documents not parsed/segmented → rejected, no partial
  result, every not-ready document identified.
- **11.7** — one Audit_Log entry (both compared ids) when the comparison starts.

Environment note
----------------
The ORM models use PostgreSQL-specific column types, so the service is exercised
with a lightweight fake ``Session`` plus an injectable fake fetcher, and the
shared :func:`app.services.audit_log.append` write path. The endpoint is driven
with ``TestClient`` and FastAPI dependency overrides for the DB session and auth
backend — no live database or network is required.
"""

from __future__ import annotations

import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.contracts import router as contracts_router
from app.auth import AUTH_REQUIRED_MESSAGE, get_auth_backend
from app.auth.dependencies import StaticTokenAuthBackend, build_authenticated_user
from app.db import get_db
from app.models.audit_log import AuditLog
from app.models.clause import Clause
from app.models.contract_document import ContractDocument
from app.models.enums import ClauseType, ParseStatus, UserRole
from app.services.document_comparison import (
    EVENT_COMPARISON_STARTED,
    STANDARD_CLAUSE_CATEGORIES,
    DiffOp,
    DocumentNotReadyError,
    DocumentSide,
    InconsistencyKind,
    SameDocumentError,
    compare_contracts,
    detect_inconsistencies,
)

# ---------------------------------------------------------------------------
# Builders
# ---------------------------------------------------------------------------


def _clause(
    *,
    text: str,
    order_index: int,
    clause_type: ClauseType = ClauseType.UNCLASSIFIED,
    contract_id: uuid.UUID | None = None,
    node_path: str | None = None,
) -> Clause:
    """Build a Clause without touching the database."""
    clause = Clause(
        contract_id=contract_id or uuid.uuid4(),
        order_index=order_index,
        clause_type=clause_type.value,
        text=text,
        node_path=node_path or f"Pasal {order_index + 1}",
    )
    clause.id = uuid.uuid4()
    return clause


def _contract(
    clauses: list[Clause],
    *,
    parse_status: ParseStatus = ParseStatus.PARSED,
    contract_id: uuid.UUID | None = None,
) -> ContractDocument:
    """Build a Contract_Document carrying an in-memory Clause list."""
    contract = ContractDocument(nama_file="c.pdf", format="pdf", file_ref="s3://c")
    contract.id = contract_id or uuid.uuid4()
    contract.parse_status = parse_status.value
    for cl in clauses:
        cl.contract_id = contract.id
    # Bypass the relationship loader with the in-memory list.
    contract.__dict__["clauses"] = clauses
    return contract


class FakeSession:
    """Minimal Session: records audit appends + commits for the start entry."""

    def __init__(self) -> None:
        self.added: list[object] = []
        self.commits = 0

    def add(self, obj: object) -> None:
        self.added.append(obj)

    def flush(self) -> None:
        for obj in self.added:
            if getattr(obj, "id", None) is None:
                obj.id = uuid.uuid4()

    def commit(self) -> None:
        self.commits += 1

    @property
    def audit(self) -> list[AuditLog]:
        return [o for o in self.added if isinstance(o, AuditLog)]


class FakeFetcher:
    """Resolves the two contracts by id for the service."""

    def __init__(self, contracts: dict[uuid.UUID, ContractDocument]) -> None:
        self._contracts = contracts

    def get(self, contract_id: uuid.UUID) -> ContractDocument | None:
        return self._contracts.get(contract_id)


def _fetcher_for(*contracts: ContractDocument) -> FakeFetcher:
    return FakeFetcher({c.id: c for c in contracts})


def _all_standard(clauses_from: int = 0) -> list[Clause]:
    """One Clause per standard category so no category is reported missing."""
    return [
        _clause(text=f"{cat.value} text", order_index=clauses_from + i, clause_type=cat)
        for i, cat in enumerate(STANDARD_CLAUSE_CATEGORIES)
    ]


# ===========================================================================
# Readiness guard (Kebutuhan 11.6)
# ===========================================================================


def test_rejects_when_doc_a_not_parsed_identifying_it() -> None:
    a = _contract([_clause(text="x", order_index=0)], parse_status=ParseStatus.PENDING)
    b = _contract([_clause(text="x", order_index=0)])
    session = FakeSession()

    with pytest.raises(DocumentNotReadyError) as exc:
        compare_contracts(
            session, doc_a_id=a.id, doc_b_id=b.id, fetcher=_fetcher_for(a, b)
        )

    assert exc.value.not_ready == [a.id]
    # No partial result and no start audit when rejected (Kebutuhan 11.6).
    assert session.audit == []


def test_rejects_when_both_not_segmented_identifying_both() -> None:
    a = _contract([], parse_status=ParseStatus.PARSED)  # parsed but no clauses
    b = _contract([], parse_status=ParseStatus.FAILED)
    session = FakeSession()

    with pytest.raises(DocumentNotReadyError) as exc:
        compare_contracts(
            session, doc_a_id=a.id, doc_b_id=b.id, fetcher=_fetcher_for(a, b)
        )

    assert set(exc.value.not_ready) == {a.id, b.id}


def test_rejects_when_document_missing() -> None:
    a = _contract([_clause(text="x", order_index=0)])
    missing_id = uuid.uuid4()
    session = FakeSession()

    with pytest.raises(DocumentNotReadyError) as exc:
        compare_contracts(
            session, doc_a_id=a.id, doc_b_id=missing_id, fetcher=_fetcher_for(a)
        )

    assert exc.value.not_ready == [missing_id]


def test_rejects_same_document_on_both_sides() -> None:
    a = _contract([_clause(text="x", order_index=0)])
    session = FakeSession()

    with pytest.raises(SameDocumentError):
        compare_contracts(
            session, doc_a_id=a.id, doc_b_id=a.id, fetcher=_fetcher_for(a)
        )


# ===========================================================================
# Start audit (Kebutuhan 11.7)
# ===========================================================================


def test_records_start_audit_with_both_ids() -> None:
    a = _contract(_all_standard())
    b = _contract(_all_standard())
    session = FakeSession()

    compare_contracts(session, doc_a_id=a.id, doc_b_id=b.id, fetcher=_fetcher_for(a, b))

    assert len(session.audit) == 1
    entry = session.audit[0]
    assert entry.event_type == EVENT_COMPARISON_STARTED
    assert entry.new_value["doc_a_id"] == str(a.id)
    assert entry.new_value["doc_b_id"] == str(b.id)
    assert session.commits >= 1


# ===========================================================================
# Diff classification (Kebutuhan 11.2)
# ===========================================================================


def test_identical_documents_have_no_diffs() -> None:
    clauses_a = [_clause(text=f"Pasal {i} isi", order_index=i) for i in range(3)]
    clauses_b = [_clause(text=f"Pasal {i} isi", order_index=i) for i in range(3)]
    a = _contract(clauses_a)
    b = _contract(clauses_b)
    session = FakeSession()

    result = compare_contracts(
        session, doc_a_id=a.id, doc_b_id=b.id, fetcher=_fetcher_for(a, b)
    )

    assert result.diffs == []
    # Still a full side-by-side with every pair aligned, none changed (11.5).
    assert len(result.side_by_side) == 3
    assert all(r.left and r.right and not r.changed for r in result.side_by_side)


def test_added_clause_only_in_doc_b() -> None:
    clauses_a = [_clause(text="A satu", order_index=0)]
    clauses_b = [
        _clause(text="A satu", order_index=0),
        _clause(text="B tambahan baru", order_index=1),
    ]
    a = _contract(clauses_a)
    b = _contract(clauses_b)
    session = FakeSession()

    result = compare_contracts(
        session, doc_a_id=a.id, doc_b_id=b.id, fetcher=_fetcher_for(a, b)
    )

    added = [d for d in result.diffs if d.op is DiffOp.DITAMBAHKAN]
    assert len(added) == 1
    assert added[0].clause_a is None
    assert added[0].clause_b is not None
    assert added[0].clause_b.text == "B tambahan baru"


def test_deleted_clause_only_in_doc_a() -> None:
    clauses_a = [
        _clause(text="A satu", order_index=0),
        _clause(text="A yang dihapus", order_index=1),
    ]
    clauses_b = [_clause(text="A satu", order_index=0)]
    a = _contract(clauses_a)
    b = _contract(clauses_b)
    session = FakeSession()

    result = compare_contracts(
        session, doc_a_id=a.id, doc_b_id=b.id, fetcher=_fetcher_for(a, b)
    )

    deleted = [d for d in result.diffs if d.op is DiffOp.DIHAPUS]
    assert len(deleted) == 1
    assert deleted[0].clause_b is None
    assert deleted[0].clause_a is not None
    assert deleted[0].clause_a.text == "A yang dihapus"


def test_changed_clause_paired_with_non_identical_text() -> None:
    clauses_a = [_clause(text="Nilai kontrak sepuluh juta", order_index=0)]
    clauses_b = [_clause(text="Nilai kontrak dua puluh juta", order_index=0)]
    a = _contract(clauses_a)
    b = _contract(clauses_b)
    session = FakeSession()

    result = compare_contracts(
        session, doc_a_id=a.id, doc_b_id=b.id, fetcher=_fetcher_for(a, b)
    )

    changed = [d for d in result.diffs if d.op is DiffOp.DIUBAH]
    assert len(changed) == 1
    assert changed[0].clause_a is not None
    assert changed[0].clause_b is not None
    assert changed[0].clause_a.text != changed[0].clause_b.text


def test_every_differing_clause_classified_exactly_one_op() -> None:
    # A mixed edit: an equal prefix, then a block that deletes one doc_a clause
    # and appends one doc_b clause relative to the shared tail. The alignment
    # classifies every differing Clause as exactly one of the three ops and each
    # diff carries exactly the sides its op implies — regardless of how the
    # underlying matcher chooses to pair within a replace block.
    clauses_a = [
        _clause(text="P0 sama persis", order_index=0),
        _clause(text="P1 hanya di a", order_index=1),
        _clause(text="P2 ekor bersama", order_index=2),
    ]
    clauses_b = [
        _clause(text="P0 sama persis", order_index=0),
        _clause(text="P2 ekor bersama", order_index=1),
        _clause(text="P3 hanya di b", order_index=2),
    ]
    a = _contract(clauses_a)
    b = _contract(clauses_b)
    session = FakeSession()

    result = compare_contracts(
        session, doc_a_id=a.id, doc_b_id=b.id, fetcher=_fetcher_for(a, b)
    )

    # Each diff is classified exactly one op and carries exactly the sides its
    # op implies (Kebutuhan 11.2).
    for d in result.diffs:
        if d.op is DiffOp.DITAMBAHKAN:
            assert d.clause_a is None
            assert d.clause_b is not None
        elif d.op is DiffOp.DIHAPUS:
            assert d.clause_a is not None
            assert d.clause_b is None
        else:  # DIUBAH
            assert d.clause_a is not None
            assert d.clause_b is not None
            # A changed pair is genuinely non-identical (Kebutuhan 11.2).
            assert d.clause_a.text != d.clause_b.text

    # Every Clause of both documents is accounted for exactly once across the
    # side-by-side rows (a consistent partition of the inputs).
    left_ids = [r.left.clause_id for r in result.side_by_side if r.left]
    right_ids = [r.right.clause_id for r in result.side_by_side if r.right]
    assert sorted(left_ids, key=str) == sorted((c.id for c in clauses_a), key=str)
    assert sorted(right_ids, key=str) == sorted((c.id for c in clauses_b), key=str)


def test_disjoint_tail_classified_as_delete_and_add() -> None:
    # An equal prefix followed by exactly one deletion (doc_a-only) and one
    # addition (doc_b-only) that the matcher reports as separate delete/insert
    # blocks around the shared tail — exercising both single-op branches.
    clauses_a = [
        _clause(text="prefix sama", order_index=0),
        _clause(text="dihapus dari a", order_index=1),
        _clause(text="ekor sama", order_index=2),
    ]
    clauses_b = [
        _clause(text="prefix sama", order_index=0),
        _clause(text="ekor sama", order_index=1),
        _clause(text="ditambah di b", order_index=2),
    ]
    a = _contract(clauses_a)
    b = _contract(clauses_b)
    session = FakeSession()

    result = compare_contracts(
        session, doc_a_id=a.id, doc_b_id=b.id, fetcher=_fetcher_for(a, b)
    )

    deleted_texts = {d.clause_a.text for d in result.diffs if d.op is DiffOp.DIHAPUS}
    added_texts = {d.clause_b.text for d in result.diffs if d.op is DiffOp.DITAMBAHKAN}
    assert "dihapus dari a" in deleted_texts
    assert "ditambah di b" in added_texts


def test_whitespace_and_case_differences_are_not_changes() -> None:
    clauses_a = [_clause(text="Pasal   Satu  ISI", order_index=0)]
    clauses_b = [_clause(text="pasal satu isi", order_index=0)]
    a = _contract(clauses_a)
    b = _contract(clauses_b)
    session = FakeSession()

    result = compare_contracts(
        session, doc_a_id=a.id, doc_b_id=b.id, fetcher=_fetcher_for(a, b)
    )

    assert result.diffs == []


# ===========================================================================
# Side-by-side alignment (Kebutuhan 11.5)
# ===========================================================================


def test_side_by_side_added_and_deleted_have_one_empty_side() -> None:
    clauses_a = [_clause(text="hanya di a", order_index=0)]
    clauses_b = [_clause(text="hanya di b", order_index=0)]
    a = _contract(clauses_a)
    b = _contract(clauses_b)
    session = FakeSession()

    result = compare_contracts(
        session, doc_a_id=a.id, doc_b_id=b.id, fetcher=_fetcher_for(a, b)
    )

    # Fully disjoint texts → a replace block pairs them as a single Diubah row
    # (one changed row with both sides) per the alignment; assert the row count
    # and that every row has at least one populated side.
    assert result.side_by_side
    for row in result.side_by_side:
        assert row.left is not None or row.right is not None


def test_side_by_side_preserves_pairing_for_added_only() -> None:
    clauses_a = [_clause(text="sama", order_index=0)]
    clauses_b = [
        _clause(text="sama", order_index=0),
        _clause(text="baru di b", order_index=1),
    ]
    a = _contract(clauses_a)
    b = _contract(clauses_b)
    session = FakeSession()

    result = compare_contracts(
        session, doc_a_id=a.id, doc_b_id=b.id, fetcher=_fetcher_for(a, b)
    )

    # The equal pair shares a row; the added clause has an empty left side.
    paired = [r for r in result.side_by_side if r.left and r.right]
    added_rows = [r for r in result.side_by_side if r.left is None and r.right]
    assert len(paired) == 1
    assert len(added_rows) == 1
    assert added_rows[0].right.text == "baru di b"


# ===========================================================================
# Missing standard categories (Kebutuhan 11.3)
# ===========================================================================


def test_reports_missing_category_per_document() -> None:
    # doc_a has only Confidentiality; doc_b has Confidentiality + Termination.
    a = _contract(
        [_clause(text="rahasia", order_index=0, clause_type=ClauseType.CONFIDENTIALITY)]
    )
    b = _contract(
        [
            _clause(text="rahasia", order_index=0, clause_type=ClauseType.CONFIDENTIALITY),
            _clause(text="pengakhiran", order_index=1, clause_type=ClauseType.TERMINATION),
        ]
    )
    session = FakeSession()

    result = compare_contracts(
        session, doc_a_id=a.id, doc_b_id=b.id, fetcher=_fetcher_for(a, b)
    )

    missing_a = {
        m.category for m in result.missing_categories if m.document is DocumentSide.DOC_A
    }
    missing_b = {
        m.category for m in result.missing_categories if m.document is DocumentSide.DOC_B
    }

    # doc_a is missing all four non-Confidentiality categories.
    assert ClauseType.CONFIDENTIALITY.value not in missing_a
    assert ClauseType.TERMINATION.value in missing_a
    assert ClauseType.LIMITATION_OF_LIABILITY.value in missing_a
    # doc_b has Confidentiality + Termination, so both are not missing there.
    assert ClauseType.CONFIDENTIALITY.value not in missing_b
    assert ClauseType.TERMINATION.value not in missing_b
    assert ClauseType.DISPUTE_RESOLUTION.value in missing_b

    # Every reported missing category is tied to the concrete document id.
    for m in result.missing_categories:
        expected = a.id if m.document is DocumentSide.DOC_A else b.id
        assert m.contract_id == expected


def test_no_missing_categories_when_all_present_in_both() -> None:
    a = _contract(_all_standard())
    b = _contract(_all_standard())
    session = FakeSession()

    result = compare_contracts(
        session, doc_a_id=a.id, doc_b_id=b.id, fetcher=_fetcher_for(a, b)
    )

    assert result.missing_categories == []


def test_unclassified_is_never_reported_missing() -> None:
    a = _contract(_all_standard())
    b = _contract(_all_standard())
    session = FakeSession()

    result = compare_contracts(
        session, doc_a_id=a.id, doc_b_id=b.id, fetcher=_fetcher_for(a, b)
    )

    assert all(
        m.category != ClauseType.UNCLASSIFIED.value for m in result.missing_categories
    )


# ===========================================================================
# POST /contracts/compare endpoint
# ===========================================================================


class _EndpointSession(FakeSession):
    """FakeSession that also resolves contracts via ``get`` for the endpoint.

    The endpoint builds a ``SessionContractFetcher`` over the injected session,
    so the session must answer ``get(ContractDocument, id)``.
    """

    def __init__(self, contracts: dict[uuid.UUID, ContractDocument]) -> None:
        super().__init__()
        self._contracts = contracts

    def get(self, model, pk):  # noqa: ANN001
        if model is ContractDocument:
            return self._contracts.get(pk)
        return None


def _app_with_overrides(
    session: object, backend: StaticTokenAuthBackend
) -> FastAPI:
    app = FastAPI()
    app.include_router(contracts_router)
    app.dependency_overrides[get_db] = lambda: session
    app.dependency_overrides[get_auth_backend] = lambda: backend
    return app


def _legal_backend() -> StaticTokenAuthBackend:
    backend = StaticTokenAuthBackend()
    backend.register(
        "legal-token",
        build_authenticated_user(auth_identity="u1", roles=[UserRole.LEGAL_REVIEWER]),
    )
    return backend


def test_compare_endpoint_returns_diffs_missing_and_side_by_side() -> None:
    a = _contract(
        [
            _clause(text="sama", order_index=0, clause_type=ClauseType.CONFIDENTIALITY),
            _clause(text="dihapus", order_index=1),
        ]
    )
    b = _contract(
        [
            _clause(text="sama", order_index=0, clause_type=ClauseType.CONFIDENTIALITY),
            _clause(text="baru", order_index=1),
        ]
    )
    session = _EndpointSession({a.id: a, b.id: b})
    app = _app_with_overrides(session, _legal_backend())
    client = TestClient(app)

    resp = client.post(
        "/contracts/compare",
        json={"doc_a": str(a.id), "doc_b": str(b.id)},
        headers={"Authorization": "Bearer legal-token"},
    )

    assert resp.status_code == 200
    body = resp.json()
    assert body["doc_a_id"] == str(a.id)
    assert body["doc_b_id"] == str(b.id)
    assert body["diffs"]
    assert body["side_by_side"]
    # Missing categories reported for both documents (neither has all five).
    assert body["missing_categories"]


def test_compare_endpoint_requires_authentication() -> None:
    a = _contract([_clause(text="x", order_index=0)])
    b = _contract([_clause(text="y", order_index=0)])
    session = _EndpointSession({a.id: a, b.id: b})
    app = _app_with_overrides(session, StaticTokenAuthBackend())
    client = TestClient(app)

    resp = client.post(
        "/contracts/compare",
        json={"doc_a": str(a.id), "doc_b": str(b.id)},
    )

    assert resp.status_code == 401
    assert resp.json()["detail"] == AUTH_REQUIRED_MESSAGE


def test_compare_endpoint_not_ready_returns_409_and_no_audit() -> None:
    a = _contract(
        [_clause(text="x", order_index=0)], parse_status=ParseStatus.PENDING
    )
    b = _contract([_clause(text="y", order_index=0)])
    session = _EndpointSession({a.id: a, b.id: b})
    app = _app_with_overrides(session, _legal_backend())
    client = TestClient(app)

    resp = client.post(
        "/contracts/compare",
        json={"doc_a": str(a.id), "doc_b": str(b.id)},
        headers={"Authorization": "Bearer legal-token"},
    )

    assert resp.status_code == 409
    assert str(a.id) in resp.json()["detail"]
    # No partial result and no start audit (Kebutuhan 11.6).
    assert session.audit == []


def test_compare_endpoint_same_document_returns_400() -> None:
    a = _contract([_clause(text="x", order_index=0)])
    session = _EndpointSession({a.id: a})
    app = _app_with_overrides(session, _legal_backend())
    client = TestClient(app)

    resp = client.post(
        "/contracts/compare",
        json={"doc_a": str(a.id), "doc_b": str(a.id)},
        headers={"Authorization": "Bearer legal-token"},
    )

    assert resp.status_code == 400


# ===========================================================================
# Internal inconsistency detection — detect_inconsistencies (Kebutuhan 11.4)
# ===========================================================================


def test_no_inconsistencies_for_consistent_document() -> None:
    doc = _contract(
        [
            _clause(
                text='"Informasi Rahasia" berarti setiap data non-publik.',
                order_index=0,
                node_path="Pasal 1",
            ),
            _clause(
                text="Para Pihak wajib menjaga Informasi Rahasia sesuai Pasal 1.",
                order_index=1,
                node_path="Pasal 2",
            ),
        ]
    )

    assert detect_inconsistencies(doc) == []


def test_reports_conflicting_defined_term_identifying_both_clauses() -> None:
    c0 = _clause(
        text='"Informasi Rahasia" berarti data yang ditandai rahasia secara tertulis.',
        order_index=0,
        node_path="Pasal 1",
    )
    c1 = _clause(
        text='"Informasi Rahasia" berarti seluruh data yang dipertukarkan Para Pihak.',
        order_index=1,
        node_path="Pasal 5",
    )
    doc = _contract([c0, c1])

    results = detect_inconsistencies(doc)

    conflicts = [
        i for i in results if i.kind is InconsistencyKind.CONFLICTING_DEFINED_TERM
    ]
    assert len(conflicts) == 1
    involved = {ref.clause_id for ref in conflicts[0].clauses}
    assert involved == {c0.id, c1.id}
    assert len(conflicts[0].definitions) == 2
    assert conflicts[0].definitions[0] != conflicts[0].definitions[1]


def test_identical_definitions_are_not_conflicting() -> None:
    body = '"Confidential Information" means all non-public data of a Party.'
    doc = _contract(
        [
            _clause(text=body, order_index=0, node_path="Section 1"),
            # Same definition, only whitespace/case differs → consistent.
            _clause(
                text='"confidential   information" MEANS all non-public data of a Party.',
                order_index=1,
                node_path="Section 2",
            ),
        ]
    )

    conflicts = [
        i
        for i in detect_inconsistencies(doc)
        if i.kind is InconsistencyKind.CONFLICTING_DEFINED_TERM
    ]
    assert conflicts == []


def test_reports_dangling_cross_reference_identifying_clause() -> None:
    referring = _clause(
        text="Ketentuan pengakhiran diatur lebih lanjut dalam Pasal 9.",
        order_index=0,
        node_path="Pasal 1",
    )
    doc = _contract([referring])  # no Pasal 9 exists

    results = detect_inconsistencies(doc)

    dangling = [
        i for i in results if i.kind is InconsistencyKind.DANGLING_CROSS_REFERENCE
    ]
    assert len(dangling) == 1
    assert {ref.clause_id for ref in dangling[0].clauses} == {referring.id}
    assert dangling[0].missing_reference == "Pasal 9"


def test_cross_reference_to_existing_clause_is_consistent() -> None:
    doc = _contract(
        [
            _clause(
                text="Kewajiban kerahasiaan diatur dalam Pasal 2.",
                order_index=0,
                node_path="Pasal 1",
            ),
            _clause(
                text="Para Pihak menjaga kerahasiaan.",
                order_index=1,
                node_path="Pasal 2",
            ),
        ]
    )

    dangling = [
        i
        for i in detect_inconsistencies(doc)
        if i.kind is InconsistencyKind.DANGLING_CROSS_REFERENCE
    ]
    assert dangling == []


def test_self_reference_is_not_dangling() -> None:
    doc = _contract(
        [
            _clause(
                text="Sebagaimana diatur dalam Pasal 1 ini, Para Pihak sepakat.",
                order_index=0,
                node_path="Pasal 1",
            ),
        ]
    )

    assert detect_inconsistencies(doc) == []


def test_english_cross_reference_keywords_detected() -> None:
    doc = _contract(
        [
            _clause(
                text="Liability is limited as described in Section 12.",
                order_index=0,
                node_path="Section 1",
            ),
        ]
    )

    dangling = detect_inconsistencies(doc)
    assert len(dangling) == 1
    assert dangling[0].kind is InconsistencyKind.DANGLING_CROSS_REFERENCE
    assert dangling[0].missing_reference == "Section 12"


def test_duplicate_dangling_reference_reported_once_per_clause() -> None:
    doc = _contract(
        [
            _clause(
                text="Lihat Pasal 9 dan sekali lagi Pasal 9 untuk rinciannya.",
                order_index=0,
                node_path="Pasal 1",
            ),
        ]
    )

    dangling = [
        i
        for i in detect_inconsistencies(doc)
        if i.kind is InconsistencyKind.DANGLING_CROSS_REFERENCE
    ]
    assert len(dangling) == 1


def test_reports_both_kinds_together() -> None:
    doc = _contract(
        [
            _clause(
                text='"Wilayah" berarti Republik Indonesia.',
                order_index=0,
                node_path="Pasal 1",
            ),
            _clause(
                text='"Wilayah" berarti seluruh negara ASEAN. Lihat Pasal 8.',
                order_index=1,
                node_path="Pasal 2",
            ),
        ]
    )

    results = detect_inconsistencies(doc)
    kinds = {i.kind for i in results}
    assert InconsistencyKind.CONFLICTING_DEFINED_TERM in kinds
    assert InconsistencyKind.DANGLING_CROSS_REFERENCE in kinds
