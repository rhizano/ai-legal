"""Tests for Precedent storage & search (Task 9.2).

Covers the service logic (``app.services.precedent``) and the HTTP endpoints
(``app.api.precedents``) for storing a Precedent and searching Precedents via
the Hybrid_Search_Index.

Requirements under test (Task 9.2 → Kebutuhan 7.1, 7.2, 7.3, 7.6, 7.7)
----------------------------------------------------------------------
- **7.1** — storing a Precedent records its metadata (Judul, Tanggal, Pihak,
  Kategori); a missing required field flags the record ``metadata_incomplete``
  and lists the missing fields by name.
- **7.2** — a search returns at most 50 Precedents via the Hybrid_Search_Index
  ordered by relevance descending.
- **7.3** — each returned result carries its Judul and unique id.
- **7.6** — an unauthenticated (401) or unauthorized (403) caller is rejected
  without any Precedent content being revealed.
- **7.7** — storing and searching are recorded to the Audit_Log.

Environment note
----------------
These tests do NOT require a live PostgreSQL or any network. The Knowledge_Base
models use PostgreSQL-specific column types and the Hybrid_Search_Index needs a
database, so the service is exercised with a lightweight fake ``Session`` plus
an injectable fake ``PrecedentSearcher`` — mirroring the Task 9.1 test style.
The endpoints are driven with ``TestClient`` using FastAPI dependency overrides
for the DB session and auth backend, with the search seam injected via a
module-level override.
"""

from __future__ import annotations

import datetime
import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.precedents import router as precedents_router
from app.auth import AUTH_REQUIRED_MESSAGE, get_auth_backend
from app.auth.dependencies import (
    StaticTokenAuthBackend,
    build_authenticated_user,
)
from app.db import get_db
from app.models.audit_log import AuditLog
from app.models.enums import UserRole
from app.models.precedent import Precedent
from app.services.precedent import (
    EVENT_PRECEDENT_SEARCHED,
    EVENT_PRECEDENT_STORED,
    PrecedentHit,
    PrecedentInput,
    search_precedents,
    store_precedent,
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

    @property
    def audit_entries(self) -> list[AuditLog]:
        return [o for o in self.added if isinstance(o, AuditLog)]

    @property
    def precedents(self) -> list[Precedent]:
        return [o for o in self.added if isinstance(o, Precedent)]


class _FakeSearcher:
    """Returns a controlled, ordered list of PrecedentHit and records the call."""

    def __init__(self, hits: list[PrecedentHit]) -> None:
        self._hits = hits
        self.calls: list[dict] = []

    def search(self, query: str, k: int) -> list[PrecedentHit]:
        self.calls.append({"query": query, "k": k})
        # Honour the k ceiling the service passes through.
        return list(self._hits[:k])


def _counsel_user():
    return build_authenticated_user(
        auth_identity="counsel@corp",
        roles=[UserRole.LEGAL_COUNSEL],
        user_id=str(uuid.uuid4()),
    )


# ===========================================================================
# Service-level tests — store (Kebutuhan 7.1, 7.7)
# ===========================================================================


def test_store_success_persists_and_audits():
    """Complete metadata → stored + one audit entry, committed atomically."""
    session = _FakeSession()
    result = store_precedent(
        session,
        data=PrecedentInput(
            judul="Putusan MA 123/2020",
            tanggal="2020-05-10",
            pihak=["PT A", "PT B"],
            kategori="Sengketa Kontrak",
        ),
        user=_counsel_user(),
    )

    assert isinstance(result.record_id, uuid.UUID)
    assert result.metadata_incomplete is False
    assert result.missing_fields == []

    assert len(session.precedents) == 1
    rec = session.precedents[0]
    assert rec.judul == "Putusan MA 123/2020"
    assert rec.tanggal == datetime.date(2020, 5, 10)
    assert rec.pihak == ["PT A", "PT B"]
    assert rec.kategori == "Sengketa Kontrak"
    assert rec.metadata_incomplete is False
    assert rec.missing_fields == []

    stored = [
        e for e in session.audit_entries if e.event_type == EVENT_PRECEDENT_STORED
    ]
    assert len(stored) == 1
    assert stored[0].resource_ref == f"precedent:{rec.id}"
    assert session.committed == 1


def test_store_missing_required_metadata_flags_incomplete():
    """Missing Judul/Tanggal/Pihak/Kategori → incomplete + all listed (7.1)."""
    session = _FakeSession()
    result = store_precedent(
        session,
        data=PrecedentInput(),
        user=_counsel_user(),
    )

    assert result.metadata_incomplete is True
    assert set(result.missing_fields) == {"judul", "tanggal", "pihak", "kategori"}

    rec = session.precedents[0]
    assert rec.metadata_incomplete is True
    assert set(rec.missing_fields) == set(result.missing_fields)
    # The record is still stored so it can be completed later.
    assert session.committed == 1


def test_store_partial_metadata_lists_only_missing():
    """Only the undeterminable required fields are reported (Kebutuhan 7.1)."""
    session = _FakeSession()
    result = store_precedent(
        session,
        # Judul + Kategori supplied; Tanggal unparseable; Pihak all-blank.
        data=PrecedentInput(
            judul="Kasus X",
            tanggal="not-a-date",
            pihak=["   ", ""],
            kategori="Ketenagakerjaan",
        ),
        user=_counsel_user(),
    )

    assert result.metadata_incomplete is True
    assert set(result.missing_fields) == {"tanggal", "pihak"}


def test_store_accepts_date_object_for_tanggal():
    """A ``date`` value for Tanggal is accepted as complete."""
    session = _FakeSession()
    result = store_precedent(
        session,
        data=PrecedentInput(
            judul="Kasus",
            tanggal=datetime.date(2019, 1, 2),
            pihak=["PT A"],
            kategori="NDA",
        ),
        user=_counsel_user(),
    )
    assert result.metadata_incomplete is False
    assert session.precedents[0].tanggal == datetime.date(2019, 1, 2)


# ===========================================================================
# Service-level tests — search (Kebutuhan 7.2, 7.3, 7.7)
# ===========================================================================


def test_search_returns_ordered_hits_with_judul_and_id():
    """Search returns hits (Judul + id) in the searcher's relevance order (7.2, 7.3)."""
    session = _FakeSession()
    id_a, id_b = uuid.uuid4(), uuid.uuid4()
    searcher = _FakeSearcher(
        [
            PrecedentHit(precedent_id=id_a, judul="Prec A", relevance_score=0.9),
            PrecedentHit(precedent_id=id_b, judul="Prec B", relevance_score=0.4),
        ]
    )

    result = search_precedents(
        session,
        query="kerahasiaan",
        user=_counsel_user(),
        searcher=searcher,
    )

    assert [h.precedent_id for h in result.hits] == [id_a, id_b]
    assert [h.judul for h in result.hits] == ["Prec A", "Prec B"]
    # Descending relevance order preserved.
    scores = [h.relevance_score for h in result.hits]
    assert scores == sorted(scores, reverse=True)
    # Query recorded with correct result count (Kebutuhan 7.7).
    searched = [
        e for e in session.audit_entries if e.event_type == EVENT_PRECEDENT_SEARCHED
    ]
    assert len(searched) == 1
    assert searched[0].new_value["result_count"] == 2
    assert searched[0].new_value["query"] == "kerahasiaan"
    assert session.committed == 1


def test_search_caps_results_at_fifty():
    """A search never returns more than 50 Precedents (Kebutuhan 7.2)."""
    session = _FakeSession()
    many = [
        PrecedentHit(
            precedent_id=uuid.uuid4(),
            judul=f"Prec {i}",
            relevance_score=1.0 - i / 100.0,
        )
        for i in range(80)
    ]
    searcher = _FakeSearcher(many)

    # Even asking for more than 50 is clamped to the 50-result ceiling.
    result = search_precedents(
        session,
        query="q",
        k=1000,
        user=_counsel_user(),
        searcher=searcher,
    )

    assert len(result.hits) == 50
    # The service clamped k to 50 before calling the searcher.
    assert searcher.calls[0]["k"] == 50


def test_search_no_match_returns_empty_without_fabrication():
    """No match → empty hits (Kebutuhan 7.5), still audited (Kebutuhan 7.7)."""
    session = _FakeSession()
    searcher = _FakeSearcher([])

    result = search_precedents(
        session,
        query="tidak ada",
        user=_counsel_user(),
        searcher=searcher,
    )

    assert result.hits == []
    searched = [
        e for e in session.audit_entries if e.event_type == EVENT_PRECEDENT_SEARCHED
    ]
    assert len(searched) == 1
    assert searched[0].new_value["result_count"] == 0


# ===========================================================================
# Endpoint tests (TestClient + dependency overrides)
# ===========================================================================


@pytest.fixture
def api():
    """App mounting only the precedents router with deps overridden (DB/network-free).

    The real search path needs a database, so the endpoint's ``search_precedents``
    is wrapped to inject a recording fake searcher. The DB session and auth
    backend are overridden with FastAPI dependency overrides.
    """
    import app.api.precedents as endpoint_mod

    session = _FakeSession()
    hits = [
        PrecedentHit(
            precedent_id=uuid.uuid4(), judul="Prec A", relevance_score=0.9
        ),
        PrecedentHit(
            precedent_id=uuid.uuid4(), judul="Prec B", relevance_score=0.5
        ),
    ]
    searcher = _FakeSearcher(hits)

    real_search = endpoint_mod.search_precedents

    def _search_with_fake(db, *, query, k, user=None):
        return real_search(db, query=query, k=k, user=user, searcher=searcher)

    endpoint_mod.search_precedents = _search_with_fake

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
    app.include_router(precedents_router)
    app.dependency_overrides[get_db] = lambda: session
    app.dependency_overrides[get_auth_backend] = lambda: backend

    client = TestClient(app)
    try:
        yield client, session, searcher
    finally:
        endpoint_mod.search_precedents = real_search


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_endpoint_store_success_returns_id(api):
    client, session, _ = api
    resp = client.post(
        "/precedents",
        headers=_auth("counsel-token"),
        json={
            "judul": "Putusan 1/2021",
            "tanggal": "2021-02-03",
            "pihak": ["PT A", "PT B"],
            "kategori": "Sengketa",
        },
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["status"] == "stored"
    assert body["metadata_incomplete"] is False
    assert body["missing_fields"] == []
    uuid.UUID(body["precedent_id"])
    assert len(session.precedents) == 1


def test_endpoint_store_incomplete_metadata(api):
    client, _, _ = api
    resp = client.post(
        "/precedents",
        headers=_auth("counsel-token"),
        json={"judul": "Hanya Judul"},
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["status"] == "stored_incomplete"
    assert body["metadata_incomplete"] is True
    assert set(body["missing_fields"]) == {"tanggal", "pihak", "kategori"}


def test_endpoint_search_returns_ordered_results(api):
    client, _, searcher = api
    resp = client.get(
        "/precedents/search",
        headers=_auth("counsel-token"),
        params={"q": "kerahasiaan"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["result_count"] == 2
    juduls = [r["judul"] for r in body["results"]]
    assert juduls == ["Prec A", "Prec B"]
    scores = [r["relevance_score"] for r in body["results"]]
    assert scores == sorted(scores, reverse=True)
    for r in body["results"]:
        uuid.UUID(r["precedent_id"])  # unique id present (Kebutuhan 7.3)


def test_endpoint_store_requires_authentication(api):
    """Unauthenticated store → 401; no record created, no content (Kebutuhan 7.6)."""
    client, session, _ = api
    resp = client.post(
        "/precedents",
        json={
            "judul": "X",
            "tanggal": "2021-01-01",
            "pihak": ["A"],
            "kategori": "K",
        },
    )
    assert resp.status_code == 401
    assert resp.json()["detail"] == AUTH_REQUIRED_MESSAGE
    assert session.precedents == []
    assert session.committed == 0


def test_endpoint_store_rejects_unauthorized_role(api):
    """Authenticated but unauthorized store → 403; no record created (Kebutuhan 7.6)."""
    client, session, _ = api
    resp = client.post(
        "/precedents",
        headers=_auth("unauthorized-token"),
        json={
            "judul": "X",
            "tanggal": "2021-01-01",
            "pihak": ["A"],
            "kategori": "K",
        },
    )
    assert resp.status_code == 403
    assert session.precedents == []
    assert session.committed == 0


def test_endpoint_search_requires_authentication_reveals_nothing(api):
    """Unauthenticated search → 401; no Precedent content in the body (Kebutuhan 7.6)."""
    client, session, searcher = api
    resp = client.get("/precedents/search", params={"q": "rahasia"})
    assert resp.status_code == 401
    body = resp.json()
    assert body["detail"] == AUTH_REQUIRED_MESSAGE
    # No results key / Precedent content leaked; the searcher was never invoked.
    assert "results" not in body
    assert searcher.calls == []
    assert session.committed == 0


def test_endpoint_search_rejects_unauthorized_role_reveals_nothing(api):
    """Authenticated but unauthorized search → 403; no content revealed (Kebutuhan 7.6)."""
    client, session, searcher = api
    resp = client.get(
        "/precedents/search",
        headers=_auth("unauthorized-token"),
        params={"q": "rahasia"},
    )
    assert resp.status_code == 403
    body = resp.json()
    assert "results" not in body
    assert searcher.calls == []
    assert session.committed == 0
