"""Tests for the reusable clause library (Task 10.2 — Kebutuhan 6.4).

Covers the service logic (``app.services.standard_clause``) and the HTTP
endpoint (``POST /knowledge/clauses`` in ``app.api.knowledge``) for saving a
standard/template clause as a reusable clause library entry that is retrievable
on subsequent repository searches.

Requirements under test (Task 10.2 → Kebutuhan 6.4, and 6.1/6.7 touchpoints)
----------------------------------------------------------------------------
- **6.4** — an authenticated User's saved standard clause is stored as a
  reusable clause library entry and forwarded to the Indexer with
  ``source_type=STANDARD_CLAUSE`` so it is retrievable on subsequent searches;
  the action is recorded to the Audit_Log.
- **6.1** — a stored clause surfaces on ``GET /knowledge/search`` as a
  ``standard_clause`` result (shown here with a fake searcher so no DB is
  needed).
- **6.7-aligned** — an unauthenticated (401) / unauthorized (403) caller is
  rejected before any write, so no entry is created.

Environment note
----------------
These tests do NOT require a live PostgreSQL or any network. The Knowledge_Base
models use PostgreSQL-specific column types and the Indexer needs a database, so
the service is exercised with a lightweight fake ``Session`` plus an injectable
fake ``DocumentIndexer`` — mirroring the Task 9.1 (Approved_Document) style. The
endpoint is driven with ``TestClient`` using FastAPI dependency overrides for
the DB session and auth backend.
"""

from __future__ import annotations

import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.knowledge import router as knowledge_router
from app.auth import AUTH_REQUIRED_MESSAGE, get_auth_backend
from app.auth.dependencies import (
    StaticTokenAuthBackend,
    build_authenticated_user,
)
from app.db import get_db
from app.models.audit_log import AuditLog
from app.models.enums import IndexSourceType, UserRole
from app.models.standard_clause import StandardClause
from app.services.knowledge_search import SOURCE_STANDARD_CLAUSE
from app.services.standard_clause import (
    EVENT_STANDARD_CLAUSE_STORED,
    StandardClauseInput,
    StandardClauseValidationError,
    store_standard_clause,
)

# ---------------------------------------------------------------------------
# Test doubles
# ---------------------------------------------------------------------------


class _FakeSession:
    """Records add/flush/commit and simulates server-generated UUID ids."""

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

    def rollback(self) -> None:  # pragma: no cover - defensive
        pass

    @property
    def audit_entries(self) -> list[AuditLog]:
        return [o for o in self.added if isinstance(o, AuditLog)]

    @property
    def standard_clauses(self) -> list[StandardClause]:
        return [o for o in self.added if isinstance(o, StandardClause)]


class _FakeIndexer:
    """Records every index() call so a test can assert what was forwarded."""

    def __init__(self) -> None:
        self.calls: list[dict] = []

    def index(self, *, text, source_id, source_type):
        self.calls.append(
            {"text": text, "source_id": source_id, "source_type": source_type}
        )


def _curation_user():
    return build_authenticated_user(
        auth_identity="counsel@corp",
        roles=[UserRole.LEGAL_COUNSEL],
        user_id=str(uuid.uuid4()),
    )


# ===========================================================================
# Service-level tests (Kebutuhan 6.4)
# ===========================================================================


def test_store_success_persists_indexes_and_audits():
    """Complete input → stored + forwarded to Indexer as STANDARD_CLAUSE + audited."""
    session = _FakeSession()
    indexer = _FakeIndexer()
    user = _curation_user()

    result = store_standard_clause(
        session,
        data=StandardClauseInput(
            judul="Klausa Kerahasiaan Standar",
            clause_type="Confidentiality",
            text="Para Pihak wajib menjaga kerahasiaan Informasi Rahasia ...",
            topik="NDA",
        ),
        user=user,
        indexer=indexer,
    )

    assert isinstance(result.record_id, uuid.UUID)
    assert result.indexed is True

    # Exactly one StandardClause persisted with the supplied fields.
    assert len(session.standard_clauses) == 1
    clause = session.standard_clauses[0]
    assert clause.judul == "Klausa Kerahasiaan Standar"
    assert clause.clause_type == "Confidentiality"
    assert clause.text.startswith("Para Pihak wajib")
    assert clause.topik == "NDA"
    # created_by mirrors the acting user's id.
    assert str(clause.created_by) == user.user_id

    # Forwarded to the Indexer so it is retrievable on subsequent searches (6.4).
    assert len(indexer.calls) == 1
    call = indexer.calls[0]
    assert call["source_id"] == clause.id
    assert call["source_type"] is IndexSourceType.STANDARD_CLAUSE
    assert call["text"] == clause.text
    # The indexer source_type discriminator equals the search layer's label.
    assert call["source_type"].value == SOURCE_STANDARD_CLAUSE

    # One storage audit entry recorded (Kebutuhan 6.4), committed atomically.
    stored = [
        e for e in session.audit_entries if e.event_type == EVENT_STANDARD_CLAUSE_STORED
    ]
    assert len(stored) == 1
    assert stored[0].resource_ref == f"standard_clause:{clause.id}"
    assert stored[0].new_value["clause_type"] == "Confidentiality"
    assert stored[0].new_value["indexed"] is True
    assert session.committed == 1


def test_store_without_topik_keeps_optional_null():
    """Topik is optional → absent topic leaves the column null; still indexed."""
    session = _FakeSession()
    indexer = _FakeIndexer()

    result = store_standard_clause(
        session,
        data=StandardClauseInput(
            judul="Klausa Terminasi",
            clause_type="Termination",
            text="Perjanjian dapat diakhiri dengan pemberitahuan 30 hari ...",
        ),
        indexer=indexer,
    )

    assert result.indexed is True
    clause = session.standard_clauses[0]
    assert clause.topik is None
    assert indexer.calls[0]["source_type"] is IndexSourceType.STANDARD_CLAUSE


def test_store_strips_whitespace():
    """Surrounding whitespace is trimmed on stored fields."""
    session = _FakeSession()
    store_standard_clause(
        session,
        data=StandardClauseInput(
            judul="  Judul  ",
            clause_type="  Dispute Resolution  ",
            text="  isi klausa  ",
            topik="  arbitrase  ",
        ),
        indexer=_FakeIndexer(),
    )
    clause = session.standard_clauses[0]
    assert clause.judul == "Judul"
    assert clause.clause_type == "Dispute Resolution"
    assert clause.text == "isi klausa"
    assert clause.topik == "arbitrase"


@pytest.mark.parametrize(
    "data",
    [
        StandardClauseInput(clause_type="Confidentiality", text="isi"),
        StandardClauseInput(judul="Judul", text="isi"),
        StandardClauseInput(judul="Judul", clause_type="Confidentiality"),
        StandardClauseInput(judul="   ", clause_type="Confidentiality", text="isi"),
    ],
)
def test_store_missing_required_field_raises_and_persists_nothing(data):
    """A blank judul/clause_type/text → validation error; nothing stored/indexed."""
    session = _FakeSession()
    indexer = _FakeIndexer()

    with pytest.raises(StandardClauseValidationError):
        store_standard_clause(session, data=data, indexer=indexer)

    # No empty, useless entry created; nothing indexed; nothing committed.
    assert session.standard_clauses == []
    assert indexer.calls == []
    assert session.committed == 0


def test_store_without_user_uses_component_actor():
    """A None user falls back to a component actor and created_by is null."""
    session = _FakeSession()
    store_standard_clause(
        session,
        data=StandardClauseInput(
            judul="J", clause_type="Confidentiality", text="isi"
        ),
        indexer=_FakeIndexer(),
    )
    clause = session.standard_clauses[0]
    assert clause.created_by is None
    stored = session.audit_entries[0]
    assert stored.actor_component == "Standard_Clause"
    assert stored.actor_user_id is None


# ===========================================================================
# Endpoint tests (TestClient + dependency overrides)
# ===========================================================================


@pytest.fixture
def api():
    """App mounting only the knowledge router with deps overridden (DB/network-free).

    The real service's Indexer path needs a database, so the endpoint's
    ``store_standard_clause`` is wrapped to inject a recording fake indexer. The
    DB session and auth backend are overridden via FastAPI dependency overrides.
    """
    import app.api.knowledge as endpoint_mod

    session = _FakeSession()
    indexer = _FakeIndexer()

    real_store = endpoint_mod.store_standard_clause

    def _store_with_fake_indexer(db, *, data, user=None):
        return real_store(db, data=data, user=user, indexer=indexer)

    endpoint_mod.store_standard_clause = _store_with_fake_indexer

    backend = StaticTokenAuthBackend()
    backend.register(
        "counsel-token",
        build_authenticated_user(
            auth_identity="counsel@corp",
            roles=[UserRole.LEGAL_COUNSEL],
            user_id=str(uuid.uuid4()),
        ),
    )
    backend.register(
        "unauthorized-token",
        build_authenticated_user(
            auth_identity="biz@corp",
            roles=[UserRole.BUSINESS_PROCUREMENT],
        ),
    )

    app = FastAPI()
    app.include_router(knowledge_router)
    app.dependency_overrides[get_db] = lambda: session
    app.dependency_overrides[get_auth_backend] = lambda: backend

    client = TestClient(app)
    try:
        yield client, session, indexer
    finally:
        endpoint_mod.store_standard_clause = real_store


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_endpoint_store_success_returns_id(api):
    client, session, indexer = api
    resp = client.post(
        "/knowledge/clauses",
        headers=_auth("counsel-token"),
        json={
            "judul": "Klausa Kerahasiaan Standar",
            "clause_type": "Confidentiality",
            "text": "Para Pihak wajib menjaga kerahasiaan ...",
            "topik": "NDA",
        },
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["status"] == "stored"
    assert body["indexed"] is True
    uuid.UUID(body["standard_clause_id"])

    assert len(session.standard_clauses) == 1
    assert indexer.calls[0]["source_type"] is IndexSourceType.STANDARD_CLAUSE


def test_endpoint_rejects_blank_required_field_with_422(api):
    """Missing/blank required field → 422 (Pydantic) and no entry created."""
    client, session, indexer = api
    resp = client.post(
        "/knowledge/clauses",
        headers=_auth("counsel-token"),
        json={"judul": "Judul", "clause_type": "Confidentiality"},  # no text
    )
    assert resp.status_code == 422
    assert session.standard_clauses == []
    assert indexer.calls == []


def test_endpoint_requires_authentication_creates_nothing(api):
    """Unauthenticated → 401; no entry created (Kebutuhan 6.7-aligned)."""
    client, session, indexer = api
    resp = client.post(
        "/knowledge/clauses",
        json={
            "judul": "Klausa",
            "clause_type": "Confidentiality",
            "text": "isi",
        },
    )
    assert resp.status_code == 401
    assert resp.json()["detail"] == AUTH_REQUIRED_MESSAGE
    assert session.standard_clauses == []
    assert indexer.calls == []
    assert session.committed == 0


def test_endpoint_rejects_unauthorized_role_creates_nothing(api):
    """Authenticated but non-curation role → 403; no entry created."""
    client, session, indexer = api
    resp = client.post(
        "/knowledge/clauses",
        headers=_auth("unauthorized-token"),
        json={
            "judul": "Klausa",
            "clause_type": "Confidentiality",
            "text": "isi",
        },
    )
    assert resp.status_code == 403
    assert session.standard_clauses == []
    assert indexer.calls == []
    assert session.committed == 0


# ===========================================================================
# Retrievability connection (Kebutuhan 6.4 → 6.1)
# ===========================================================================


def test_stored_clause_surfaces_as_standard_clause_search_result():
    """A stored clause, once indexed, is retrievable on search as a standard_clause.

    The real retrieval needs a live PostgreSQL; here a fake searcher stands in
    for the Hybrid_Search_Index read path to demonstrate the connection: the
    clause is stored and forwarded to the Indexer under the ``standard_clause``
    discriminator (Kebutuhan 6.4), and a subsequent search over the repository
    returns it as a ``standard_clause`` result keyed by the stored id
    (Kebutuhan 6.1).
    """
    from app.services.knowledge_search import (
        EVENT_KNOWLEDGE_SEARCHED,
        KnowledgeResult,
        search_knowledge,
    )

    session = _FakeSession()
    indexer = _FakeIndexer()

    stored = store_standard_clause(
        session,
        data=StandardClauseInput(
            judul="Klausa Kerahasiaan Standar",
            clause_type="Confidentiality",
            text="Para Pihak wajib menjaga kerahasiaan Informasi Rahasia ...",
            topik="NDA",
        ),
        user=_curation_user(),
        indexer=indexer,
    )

    # The clause was indexed under the standard_clause discriminator (6.4).
    indexed_call = indexer.calls[0]
    assert indexed_call["source_type"].value == SOURCE_STANDARD_CLAUSE

    # Fake searcher simulates the Hybrid_Search_Index surfacing the indexed
    # clause on a subsequent repository search (Kebutuhan 6.1).
    class _Searcher:
        def search(self, query: str) -> list[KnowledgeResult]:
            return [
                KnowledgeResult(
                    source_type=indexed_call["source_type"].value,
                    source_id=indexed_call["source_id"],
                    title="Klausa Kerahasiaan Standar",
                    snippet="…Informasi Rahasia…",
                    relevance_score=0.95,
                    kategori_klausa="Confidentiality",
                    topik="NDA",
                )
            ]

    page = search_knowledge(
        session,
        query="kerahasiaan",
        user=_curation_user(),
        searcher=_Searcher(),
    )

    assert page.no_results is False
    assert len(page.results) == 1
    hit = page.results[0]
    assert hit.source_type == SOURCE_STANDARD_CLAUSE
    assert hit.source_id == stored.record_id
    assert hit.kategori_klausa == "Confidentiality"

    # Both the store and the search were recorded to the Audit_Log.
    event_types = {e.event_type for e in session.audit_entries}
    assert EVENT_STANDARD_CLAUSE_STORED in event_types
    assert EVENT_KNOWLEDGE_SEARCHED in event_types
