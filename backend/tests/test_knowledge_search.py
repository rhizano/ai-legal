"""Tests for Legal Knowledge Management & Repository Search (Task 10.1).

Covers the service logic (``app.services.knowledge_search``) and the HTTP
endpoint (``app.api.knowledge``) for searching the repository of
Regulation_Document, Legal_Article, standard clauses, and Precedent via the
Hybrid_Search_Index.

Requirements under test (Task 10.1 → Kebutuhan 6.1, 6.2, 6.3, 6.5, 6.6, 6.7, 6.8)
---------------------------------------------------------------------------------
- **6.1** — ≤20 results per page via the Hybrid_Search_Index (keyword +
  semantic), ordered by relevance descending.
- **6.2** — metadata filters (Jenis/Tahun/Status/kategori/topik) keep only
  results matching every applied filter.
- **6.3** — each result carries a snippet of the query-matching text plus its
  source identification.
- **6.5** — pagination into pages of ≤20 preserves relevance order across pages.
- **6.6** — no match after filters → explicit "no results" indication, no entry.
- **6.7** — an unauthenticated (401) / unauthorized (403) caller is rejected
  without revealing any entry or snippet.
- **6.8** — the query is recorded to the Audit_Log (User, query, filters, result
  count, timestamp).

Environment note
----------------
These tests do NOT require a live PostgreSQL or any network. The Hybrid_Search_Index
needs a database, so the service is exercised with a lightweight fake ``Session``
plus an injectable fake ``KnowledgeSearcher`` — mirroring the Task 9.2 test
style. The endpoint is driven with ``TestClient`` using FastAPI dependency
overrides for the DB session and auth backend, with the search seam injected via
a module-level override.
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
from app.models.enums import UserRole
from app.services.knowledge_search import (
    DEFAULT_PAGE_SIZE,
    EVENT_KNOWLEDGE_SEARCHED,
    SOURCE_LEGAL_ARTICLE,
    SOURCE_PRECEDENT,
    SOURCE_REGULATION_DOCUMENT,
    SOURCE_STANDARD_CLAUSE,
    KnowledgeResult,
    SearchFilters,
    apply_filters,
    paginate,
    search_knowledge,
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


class _FakeSearcher:
    """Returns a controlled, ordered list of KnowledgeResult and records calls."""

    def __init__(self, results: list[KnowledgeResult]) -> None:
        self._results = results
        self.calls: list[str] = []

    def search(self, query: str) -> list[KnowledgeResult]:
        self.calls.append(query)
        return list(self._results)


def _result(
    *,
    title: str,
    score: float,
    source_type: str = SOURCE_REGULATION_DOCUMENT,
    snippet: str = "…matching text…",
    jenis: str | None = None,
    tahun: int | None = None,
    status: str | None = None,
    kategori: str | None = None,
    topik: str | None = None,
    source_id: uuid.UUID | None = None,
) -> KnowledgeResult:
    return KnowledgeResult(
        source_type=source_type,
        source_id=source_id or uuid.uuid4(),
        title=title,
        snippet=snippet,
        relevance_score=score,
        jenis_peraturan=jenis,
        tahun=tahun,
        status=status,
        kategori_klausa=kategori,
        topik=topik,
    )


def _legal_user():
    return build_authenticated_user(
        auth_identity="legal@corp",
        roles=[UserRole.LEGAL_REVIEWER],
        user_id=str(uuid.uuid4()),
    )


# ===========================================================================
# Pure-Python filter tests (Kebutuhan 6.2)
# ===========================================================================


def test_apply_filters_empty_returns_all():
    results = [_result(title="A", score=0.9), _result(title="B", score=0.4)]
    assert apply_filters(results, SearchFilters()) == results


def test_apply_filters_single_filter_narrows():
    """Only results matching the applied filter are kept (Kebutuhan 6.2)."""
    results = [
        _result(title="UU 1", score=0.9, jenis="UU"),
        _result(title="PP 2", score=0.8, jenis="PP"),
        _result(title="UU 3", score=0.7, jenis="UU"),
    ]
    out = apply_filters(results, SearchFilters(jenis_peraturan="UU"))
    assert [r.title for r in out] == ["UU 1", "UU 3"]
    # Relevance order preserved after filtering.
    assert [r.relevance_score for r in out] == [0.9, 0.7]


def test_apply_filters_all_must_match():
    """A result must satisfy every applied filter (logical AND; Kebutuhan 6.2)."""
    results = [
        _result(title="match", score=0.9, jenis="UU", tahun=2008, status="Aktif"),
        _result(title="wrong year", score=0.8, jenis="UU", tahun=2010, status="Aktif"),
        _result(title="wrong status", score=0.7, jenis="UU", tahun=2008, status="Dicabut"),
    ]
    out = apply_filters(
        results,
        SearchFilters(jenis_peraturan="UU", tahun=2008, status="Aktif"),
    )
    assert [r.title for r in out] == ["match"]


def test_apply_filters_missing_field_excluded():
    """A result lacking the filtered field cannot match it (Kebutuhan 6.2)."""
    results = [
        _result(title="reg", score=0.9, jenis="UU"),
        # A Precedent carries no jenis_peraturan → excluded by a jenis filter.
        _result(title="prec", score=0.8, source_type=SOURCE_PRECEDENT),
    ]
    out = apply_filters(results, SearchFilters(jenis_peraturan="UU"))
    assert [r.title for r in out] == ["reg"]


def test_apply_filters_clause_category_and_topic():
    results = [
        _result(
            title="clause A",
            score=0.9,
            source_type=SOURCE_STANDARD_CLAUSE,
            kategori="Confidentiality",
            topik="NDA",
        ),
        _result(
            title="clause B",
            score=0.8,
            source_type=SOURCE_STANDARD_CLAUSE,
            kategori="Termination",
            topik="NDA",
        ),
    ]
    out = apply_filters(results, SearchFilters(kategori_klausa="Confidentiality"))
    assert [r.title for r in out] == ["clause A"]
    out2 = apply_filters(results, SearchFilters(topik="NDA"))
    assert [r.title for r in out2] == ["clause A", "clause B"]


# ===========================================================================
# Pure-Python pagination tests (Kebutuhan 6.1, 6.5, 6.6)
# ===========================================================================


def test_paginate_caps_at_twenty_per_page():
    """A page never exceeds 20 results (Kebutuhan 6.1)."""
    results = [_result(title=f"R{i}", score=1.0 - i / 100.0) for i in range(50)]
    page = paginate(results, page=1)
    assert len(page.results) == DEFAULT_PAGE_SIZE == 20
    assert page.total_results == 50
    assert page.total_pages == 3
    assert page.no_results is False


def test_paginate_preserves_relevance_order_across_pages():
    """Page 2 continues the descending order from page 1 (Kebutuhan 6.5)."""
    results = [_result(title=f"R{i}", score=1.0 - i / 100.0) for i in range(45)]
    page1 = paginate(results, page=1)
    page2 = paginate(results, page=2)
    page3 = paginate(results, page=3)

    titles = (
        [r.title for r in page1.results]
        + [r.title for r in page2.results]
        + [r.title for r in page3.results]
    )
    # The concatenation of pages reproduces the full ordered list with no gaps
    # or overlaps — relevance order is preserved across pages.
    assert titles == [r.title for r in results]
    assert len(page1.results) == 20
    assert len(page2.results) == 20
    assert len(page3.results) == 5
    # Scores are monotonically non-increasing across the page boundary.
    assert page1.results[-1].relevance_score >= page2.results[0].relevance_score


def test_paginate_clamps_page_size_to_twenty():
    results = [_result(title=f"R{i}", score=1.0 - i / 100.0) for i in range(30)]
    page = paginate(results, page=1, page_size=1000)
    assert page.page_size == 20
    assert len(page.results) == 20


def test_paginate_empty_is_explicit_no_results():
    """No matches → explicit no_results, empty page (Kebutuhan 6.6)."""
    page = paginate([], page=1)
    assert page.no_results is True
    assert page.results == []
    assert page.total_results == 0
    assert page.total_pages == 0


def test_paginate_beyond_last_page_is_empty_but_not_no_results():
    """A page past the end is empty though matches exist (not a no-results case)."""
    results = [_result(title=f"R{i}", score=1.0 - i / 100.0) for i in range(5)]
    page = paginate(results, page=9)
    assert page.results == []
    assert page.no_results is False
    assert page.total_results == 5


# ===========================================================================
# Service-level tests (Kebutuhan 6.1, 6.2, 6.3, 6.6, 6.8)
# ===========================================================================


def test_search_returns_ordered_page_with_snippet_and_source():
    """Results carry snippet + source id, ordered by relevance (6.1, 6.3)."""
    session = _FakeSession()
    id_a, id_b = uuid.uuid4(), uuid.uuid4()
    searcher = _FakeSearcher(
        [
            _result(
                title="UU 11/2008 Pasal 18",
                score=0.9,
                snippet="…data pribadi…",
                source_id=id_a,
            ),
            _result(
                title="Artikel A",
                score=0.4,
                source_type=SOURCE_LEGAL_ARTICLE,
                snippet="…perlindungan data…",
                source_id=id_b,
            ),
        ]
    )

    page = search_knowledge(
        session,
        query="data pribadi",
        user=_legal_user(),
        searcher=searcher,
    )

    assert [r.source_id for r in page.results] == [id_a, id_b]
    scores = [r.relevance_score for r in page.results]
    assert scores == sorted(scores, reverse=True)
    # Each result carries a snippet and identifiable source (Kebutuhan 6.3).
    for r in page.results:
        assert r.snippet
        assert r.title
        assert r.source_type
    assert page.no_results is False
    assert session.committed == 1


def test_search_records_query_to_audit_log():
    """Query, filters, and result count recorded to Audit_Log (Kebutuhan 6.8)."""
    session = _FakeSession()
    searcher = _FakeSearcher(
        [
            _result(title="UU 1", score=0.9, jenis="UU", tahun=2008),
            _result(title="PP 2", score=0.5, jenis="PP", tahun=2008),
        ]
    )

    search_knowledge(
        session,
        query="kontrak",
        filters=SearchFilters(jenis_peraturan="UU", tahun=2008),
        user=_legal_user(),
        searcher=searcher,
    )

    searched = [
        e for e in session.audit_entries if e.event_type == EVENT_KNOWLEDGE_SEARCHED
    ]
    assert len(searched) == 1
    entry = searched[0]
    assert entry.resource_ref == "knowledge:search"
    assert entry.new_value["query"] == "kontrak"
    assert entry.new_value["filters"] == {"jenis_peraturan": "UU", "tahun": 2008}
    # One of two results matched the UU filter → result_count == 1.
    assert entry.new_value["result_count"] == 1
    assert entry.new_value["total_results"] == 1


def test_search_filters_applied_before_pagination():
    """Filters narrow the set before it is paged (Kebutuhan 6.2, 6.5)."""
    session = _FakeSession()
    results = [
        _result(title=f"UU {i}", score=1.0 - i / 100.0, jenis="UU")
        for i in range(25)
    ] + [
        _result(title=f"PP {i}", score=0.5 - i / 100.0, jenis="PP")
        for i in range(25)
    ]
    searcher = _FakeSearcher(results)

    page = search_knowledge(
        session,
        query="q",
        filters=SearchFilters(jenis_peraturan="UU"),
        page=1,
        user=_legal_user(),
        searcher=searcher,
    )
    # Only the 25 UU results survive the filter; the page caps at 20.
    assert page.total_results == 25
    assert len(page.results) == 20
    assert all(r.jenis_peraturan == "UU" for r in page.results)


def test_search_no_match_after_filters_is_explicit_no_results():
    """No match after filters → explicit no_results, nothing returned (6.6)."""
    session = _FakeSession()
    searcher = _FakeSearcher([_result(title="UU 1", score=0.9, jenis="UU")])

    page = search_knowledge(
        session,
        query="q",
        filters=SearchFilters(jenis_peraturan="PP"),
        user=_legal_user(),
        searcher=searcher,
    )

    assert page.no_results is True
    assert page.results == []
    # Still audited (Kebutuhan 6.8).
    searched = [
        e for e in session.audit_entries if e.event_type == EVENT_KNOWLEDGE_SEARCHED
    ]
    assert searched[0].new_value["result_count"] == 0
    assert searched[0].new_value["no_results"] is True


def test_search_empty_index_is_explicit_no_results():
    session = _FakeSession()
    searcher = _FakeSearcher([])
    page = search_knowledge(
        session, query="apa pun", user=_legal_user(), searcher=searcher
    )
    assert page.no_results is True
    assert page.results == []


def test_search_second_page_preserves_order():
    """Requesting page 2 continues relevance order from page 1 (Kebutuhan 6.5)."""
    session = _FakeSession()
    results = [_result(title=f"R{i}", score=1.0 - i / 100.0) for i in range(30)]
    searcher = _FakeSearcher(results)

    page1 = search_knowledge(
        session, query="q", page=1, user=_legal_user(), searcher=searcher
    )
    page2 = search_knowledge(
        session, query="q", page=2, user=_legal_user(), searcher=searcher
    )

    combined = [r.title for r in page1.results] + [r.title for r in page2.results]
    assert combined == [r.title for r in results]
    assert page2.page == 2


# ===========================================================================
# HybridKnowledgeSearcher snippet helper (Kebutuhan 6.3)
# ===========================================================================


def test_build_snippet_centers_on_query_match():
    """A snippet windows around the first query-term match (Kebutuhan 6.3)."""
    from app.services.knowledge_search import _build_snippet

    text = (
        "Bagian awal yang panjang sekali. " * 10
        + "Setiap orang berhak atas perlindungan data pribadi. "
        + "Bagian akhir yang juga panjang. " * 10
    )
    snippet = _build_snippet(text, "data pribadi")
    assert "data pribadi" in snippet.lower()
    # The snippet is a bounded window, not the whole (long) text.
    assert len(snippet) < len(text)
    assert snippet.startswith("…")
    assert snippet.endswith("…")


def test_build_snippet_falls_back_to_head_when_no_term_match():
    """A purely-semantic match (no keyword) still yields a representative snippet."""
    from app.services.knowledge_search import _build_snippet

    text = "Teks relevan secara semantik tanpa kata kunci yang persis."
    snippet = _build_snippet(text, "istilah-tak-muncul")
    assert snippet  # non-empty
    assert snippet.startswith("Teks relevan")


# ===========================================================================
# Endpoint tests (TestClient + dependency overrides)
# ===========================================================================


@pytest.fixture
def api():
    """App mounting only the knowledge router with deps overridden (DB/network-free).

    The real search path needs a database, so the endpoint's ``search_knowledge``
    is wrapped to inject a recording fake searcher. The DB session and auth
    backend are overridden with FastAPI dependency overrides.
    """
    import app.api.knowledge as endpoint_mod

    session = _FakeSession()
    results = [
        _result(
            title="UU 11/2008 Pasal 18",
            score=0.9,
            jenis="UU",
            tahun=2008,
            status="Aktif",
            snippet="…data pribadi…",
        ),
        _result(
            title="Artikel A",
            score=0.5,
            source_type=SOURCE_LEGAL_ARTICLE,
            tahun=2020,
            snippet="…perlindungan data…",
        ),
    ]
    searcher = _FakeSearcher(results)

    real_search = endpoint_mod.search_knowledge

    def _search_with_fake(db, *, query, filters=None, page=1, page_size=20, user=None):
        return real_search(
            db,
            query=query,
            filters=filters,
            page=page,
            page_size=page_size,
            user=user,
            searcher=searcher,
        )

    endpoint_mod.search_knowledge = _search_with_fake

    backend = StaticTokenAuthBackend()
    backend.register(
        "legal-token",
        build_authenticated_user(
            auth_identity="legal@corp",
            roles=[UserRole.LEGAL_REVIEWER],
            user_id=str(uuid.uuid4()),
        ),
    )
    # No role in the matrix denies SEARCH_REPOSITORY for every seeded role, so an
    # "unauthorized" principal is built with an empty role set.
    backend.register(
        "unauthorized-token",
        build_authenticated_user(auth_identity="nobody@corp", roles=[]),
    )

    app = FastAPI()
    app.include_router(knowledge_router)
    app.dependency_overrides[get_db] = lambda: session
    app.dependency_overrides[get_auth_backend] = lambda: backend

    client = TestClient(app)
    try:
        yield client, session, searcher
    finally:
        endpoint_mod.search_knowledge = real_search


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_endpoint_search_returns_ordered_results_with_snippet(api):
    client, _, _ = api
    resp = client.get(
        "/knowledge/search",
        headers=_auth("legal-token"),
        params={"q": "data pribadi"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["no_results"] is False
    titles = [r["title"] for r in body["results"]]
    assert titles == ["UU 11/2008 Pasal 18", "Artikel A"]
    scores = [r["relevance_score"] for r in body["results"]]
    assert scores == sorted(scores, reverse=True)
    for r in body["results"]:
        assert r["snippet"]
        uuid.UUID(r["source_id"])  # source identification present (Kebutuhan 6.3)
        assert r["source_type"]


def test_endpoint_search_applies_metadata_filter(api):
    """A jenis filter returns only matching entries (Kebutuhan 6.2)."""
    client, _, _ = api
    resp = client.get(
        "/knowledge/search",
        headers=_auth("legal-token"),
        params={"q": "data", "jenis": "UU"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert [r["title"] for r in body["results"]] == ["UU 11/2008 Pasal 18"]
    assert body["total_results"] == 1


def test_endpoint_search_no_results_indication(api):
    """A filter matching nothing → no_results True, empty results (Kebutuhan 6.6)."""
    client, _, _ = api
    resp = client.get(
        "/knowledge/search",
        headers=_auth("legal-token"),
        params={"q": "data", "jenis": "Perda"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["no_results"] is True
    assert body["results"] == []


def test_endpoint_search_page_size_capped_at_twenty(api):
    """page_size above 20 is rejected by validation (≤20 ceiling; Kebutuhan 6.1)."""
    client, _, _ = api
    resp = client.get(
        "/knowledge/search",
        headers=_auth("legal-token"),
        params={"q": "data", "page_size": 100},
    )
    assert resp.status_code == 422


def test_endpoint_search_requires_authentication_reveals_nothing(api):
    """Unauthenticated → 401; no entry/snippet in the body (Kebutuhan 6.7)."""
    client, session, searcher = api
    resp = client.get("/knowledge/search", params={"q": "rahasia"})
    assert resp.status_code == 401
    body = resp.json()
    assert body["detail"] == AUTH_REQUIRED_MESSAGE
    assert "results" not in body
    # The searcher was never invoked, so nothing was revealed.
    assert searcher.calls == []
    assert session.committed == 0


def test_endpoint_search_rejects_unauthorized_reveals_nothing(api):
    """Authenticated but unauthorized → 403; no content revealed (Kebutuhan 6.7)."""
    client, session, searcher = api
    resp = client.get(
        "/knowledge/search",
        headers=_auth("unauthorized-token"),
        params={"q": "rahasia"},
    )
    assert resp.status_code == 403
    body = resp.json()
    assert "results" not in body
    assert searcher.calls == []
    assert session.committed == 0
