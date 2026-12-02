"""Tests for applying a User's category choice + configuring the taxonomy (Task 13.2).

Covers the service logic (``app.services.document_category_service``) and the
HTTP endpoints (``app.api.contracts`` PATCH category, ``app.api.taxonomy``
POST/PATCH/DELETE) for Kebutuhan 10.5, 10.6, 10.7.

Requirements under test
-----------------------
- **10.5** — a User accepts/corrects the recommended Document_Category / storage
  location → the chosen values are set on the Contract_Document.
- **10.6** — a correction records the acting User, previous value, new value,
  and timestamp to the Audit_Log.
- **10.7** — an authorised User may add / modify / remove a Document_Category in
  the taxonomy; each change is audited; ``name`` is unique and protected
  (``editable=False``) categories cannot be modified/removed.

Environment note
----------------
These tests require neither a live PostgreSQL nor any network. The ORM models
use PostgreSQL-specific column types, so the services are exercised with a
lightweight fake ``Session`` plus injectable fake lookup seams (the Task 9.1 /
10.2 style), and the shared :func:`app.services.audit_log.append` write path.
The endpoints are driven with ``TestClient`` using FastAPI dependency overrides
for the DB session and auth backend.
"""

from __future__ import annotations

import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.contracts import router as contracts_router
from app.api.taxonomy import router as taxonomy_router
from app.auth import AUTH_REQUIRED_MESSAGE, get_auth_backend
from app.auth.dependencies import StaticTokenAuthBackend, build_authenticated_user
from app.db import get_db
from app.models.audit_log import AuditLog
from app.models.document_category import DocumentCategory
from app.models.enums import UserRole
from app.services.document_category_service import (
    EVENT_CATEGORY_APPLIED,
    EVENT_TAXONOMY_CATEGORY_CREATED,
    EVENT_TAXONOMY_CATEGORY_DELETED,
    EVENT_TAXONOMY_CATEGORY_UPDATED,
    CategoryNameConflictError,
    CategoryNotEditableError,
    CategoryNotFoundError,
    ContractNotFoundError,
    apply_category_choice,
    create_category,
    delete_category,
    update_category,
)

# ---------------------------------------------------------------------------
# Test doubles
# ---------------------------------------------------------------------------


class _FakeSession:
    """Records add/flush/commit/delete and simulates server-generated ids."""

    def __init__(self) -> None:
        self.added: list[object] = []
        self.deleted: list[object] = []
        self.flushed = 0
        self.committed = 0

    def add(self, obj: object) -> None:
        if obj not in self.added:
            self.added.append(obj)

    def delete(self, obj: object) -> None:
        self.deleted.append(obj)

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
    def categories(self) -> list[DocumentCategory]:
        return [o for o in self.added if isinstance(o, DocumentCategory)]


class _FakeContract:
    """Minimal stand-in for a ContractDocument row (the service only touches these)."""

    def __init__(
        self,
        *,
        contract_id: uuid.UUID | None = None,
        document_category: str | None = None,
        storage_location: str | None = None,
        needs_manual_review: bool = True,
    ) -> None:
        self.id = contract_id or uuid.uuid4()
        self.document_category = document_category
        self.storage_location = storage_location
        self.needs_manual_review = needs_manual_review


class _FakeContractFetcher:
    def __init__(self, contract: _FakeContract | None) -> None:
        self._contract = contract

    def get(self, contract_id: uuid.UUID):
        if self._contract is None:
            return None
        return self._contract if self._contract.id == contract_id else None


class _FakeCategoryFetcher:
    """In-memory DocumentCategory store keyed by id, with name lookup."""

    def __init__(self, rows: list[DocumentCategory] | None = None) -> None:
        self.rows: list[DocumentCategory] = list(rows or [])

    def get(self, category_id: uuid.UUID):
        for row in self.rows:
            if getattr(row, "id", None) == category_id:
                return row
        return None

    def get_by_name(self, name: str):
        for row in self.rows:
            if row.name == name:
                return row
        return None

    def list_all(self):
        return sorted(self.rows, key=lambda r: r.name)


def _make_category(
    *, name: str, storage: str = "library/x", editable: bool = True
) -> DocumentCategory:
    cat = DocumentCategory(
        name=name, storage_location_mapping=storage, editable=editable
    )
    cat.id = uuid.uuid4()
    return cat


# ===========================================================================
# Service tests — apply_category_choice (Kebutuhan 10.5, 10.6)
# ===========================================================================


def test_apply_choice_sets_values_clears_review_and_audits():
    """User sets a category → values applied, needs_manual_review cleared, audited."""
    session = _FakeSession()
    contract = _FakeContract(
        document_category=None,
        storage_location=None,
        needs_manual_review=True,
    )
    user = build_authenticated_user(
        auth_identity="legal@corp",
        roles=[UserRole.LEGAL_REVIEWER],
        user_id=str(uuid.uuid4()),
    )

    result = apply_category_choice(
        session,
        contract_id=contract.id,
        document_category="NDA",
        storage_location="library/nda",
        user=user,
        fetcher=_FakeContractFetcher(contract),
    )

    assert result.document_category == "NDA"
    assert result.storage_location == "library/nda"
    assert result.needs_manual_review is False
    assert contract.document_category == "NDA"
    assert contract.storage_location == "library/nda"
    assert contract.needs_manual_review is False

    # One audit entry with previous/new snapshots (Kebutuhan 10.6).
    entries = [
        e for e in session.audit_entries if e.event_type == EVENT_CATEGORY_APPLIED
    ]
    assert len(entries) == 1
    entry = entries[0]
    assert entry.resource_ref == f"contract_document:{contract.id}"
    assert entry.previous_value == {
        "document_category": None,
        "storage_location": None,
    }
    assert entry.new_value["document_category"] == "NDA"
    assert entry.new_value["storage_location"] == "library/nda"
    assert entry.new_value["needs_manual_review"] is False
    assert entry.actor_role == UserRole.LEGAL_REVIEWER.value
    assert session.committed == 1


def test_apply_choice_correction_records_previous_value():
    """Correcting an existing category records the old value in the audit (10.6)."""
    session = _FakeSession()
    contract = _FakeContract(
        document_category="NDA",
        storage_location="library/nda",
        needs_manual_review=False,
    )

    result = apply_category_choice(
        session,
        contract_id=contract.id,
        document_category="Perjanjian Sewa",
        storage_location="library/sewa",
        fetcher=_FakeContractFetcher(contract),
    )

    assert result.previous_category == "NDA"
    assert result.previous_storage_location == "library/nda"
    assert result.document_category == "Perjanjian Sewa"
    entry = session.audit_entries[0]
    assert entry.previous_value == {
        "document_category": "NDA",
        "storage_location": "library/nda",
    }
    assert entry.new_value["document_category"] == "Perjanjian Sewa"


def test_apply_choice_unknown_contract_raises_and_writes_nothing():
    """Unknown Contract_Document → ContractNotFoundError, no mutation/audit."""
    session = _FakeSession()
    with pytest.raises(ContractNotFoundError):
        apply_category_choice(
            session,
            contract_id=uuid.uuid4(),
            document_category="NDA",
            storage_location="library/nda",
            fetcher=_FakeContractFetcher(None),
        )
    assert session.audit_entries == []
    assert session.committed == 0


def test_apply_choice_blank_category_does_not_clear_review():
    """A blank/absent category is treated as a clear and leaves review flag as-is."""
    session = _FakeSession()
    contract = _FakeContract(needs_manual_review=True)

    result = apply_category_choice(
        session,
        contract_id=contract.id,
        document_category="   ",
        storage_location=None,
        fetcher=_FakeContractFetcher(contract),
    )

    assert result.document_category is None
    assert result.needs_manual_review is True
    assert contract.needs_manual_review is True


# ===========================================================================
# Service tests — taxonomy create/update/delete (Kebutuhan 10.7)
# ===========================================================================


def test_create_category_persists_and_audits():
    session = _FakeSession()
    fetcher = _FakeCategoryFetcher()

    result = create_category(
        session,
        name="NDA",
        storage_location_mapping="library/nda",
        user=build_authenticated_user(
            auth_identity="co@corp", roles=[UserRole.LEGAL_OFFICER]
        ),
        fetcher=fetcher,
    )

    assert result.name == "NDA"
    assert result.storage_location_mapping == "library/nda"
    assert result.editable is True
    assert len(session.categories) == 1

    entries = [
        e
        for e in session.audit_entries
        if e.event_type == EVENT_TAXONOMY_CATEGORY_CREATED
    ]
    assert len(entries) == 1
    assert entries[0].new_value["name"] == "NDA"
    assert session.committed == 1


def test_create_category_duplicate_name_conflicts():
    session = _FakeSession()
    fetcher = _FakeCategoryFetcher([_make_category(name="NDA")])

    with pytest.raises(CategoryNameConflictError):
        create_category(
            session,
            name="NDA",
            storage_location_mapping="library/nda-2",
            fetcher=fetcher,
        )
    assert session.categories == []
    assert session.committed == 0


def test_update_category_changes_fields_and_audits():
    session = _FakeSession()
    cat = _make_category(name="NDA", storage="library/nda")
    fetcher = _FakeCategoryFetcher([cat])

    result = update_category(
        session,
        category_id=cat.id,
        name="NDA v2",
        storage_location_mapping="library/nda-v2",
        fetcher=fetcher,
    )

    assert result.name == "NDA v2"
    assert result.storage_location_mapping == "library/nda-v2"
    assert cat.name == "NDA v2"

    entries = [
        e
        for e in session.audit_entries
        if e.event_type == EVENT_TAXONOMY_CATEGORY_UPDATED
    ]
    assert len(entries) == 1
    assert entries[0].previous_value["name"] == "NDA"
    assert entries[0].new_value["name"] == "NDA v2"


def test_update_category_unknown_raises():
    session = _FakeSession()
    with pytest.raises(CategoryNotFoundError):
        update_category(
            session,
            category_id=uuid.uuid4(),
            name="X",
            fetcher=_FakeCategoryFetcher([]),
        )
    assert session.committed == 0


def test_update_category_name_conflict_with_other_row():
    session = _FakeSession()
    a = _make_category(name="NDA")
    b = _make_category(name="Sewa")
    fetcher = _FakeCategoryFetcher([a, b])

    with pytest.raises(CategoryNameConflictError):
        update_category(session, category_id=b.id, name="NDA", fetcher=fetcher)
    assert session.committed == 0


def test_update_non_editable_category_rejected():
    session = _FakeSession()
    cat = _make_category(name="System", editable=False)
    fetcher = _FakeCategoryFetcher([cat])

    with pytest.raises(CategoryNotEditableError):
        update_category(
            session, category_id=cat.id, name="New", fetcher=fetcher
        )
    assert session.committed == 0


def test_delete_category_removes_and_audits():
    session = _FakeSession()
    cat = _make_category(name="NDA")
    fetcher = _FakeCategoryFetcher([cat])

    result = delete_category(session, category_id=cat.id, fetcher=fetcher)

    assert result.name == "NDA"
    assert cat in session.deleted
    entries = [
        e
        for e in session.audit_entries
        if e.event_type == EVENT_TAXONOMY_CATEGORY_DELETED
    ]
    assert len(entries) == 1
    assert entries[0].previous_value["name"] == "NDA"
    assert session.committed == 1


def test_delete_non_editable_category_rejected():
    session = _FakeSession()
    cat = _make_category(name="System", editable=False)
    fetcher = _FakeCategoryFetcher([cat])

    with pytest.raises(CategoryNotEditableError):
        delete_category(session, category_id=cat.id, fetcher=fetcher)
    assert session.deleted == []
    assert session.committed == 0


def test_delete_unknown_category_raises():
    session = _FakeSession()
    with pytest.raises(CategoryNotFoundError):
        delete_category(
            session, category_id=uuid.uuid4(), fetcher=_FakeCategoryFetcher([])
        )
    assert session.committed == 0


# ===========================================================================
# Endpoint tests — PATCH /contracts/{id}/category (Kebutuhan 10.5, 10.6)
# ===========================================================================


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def contract_api():
    """Mount the contracts router with a fake session + fetched contract injected."""
    import app.api.contracts as endpoint_mod

    session = _FakeSession()
    contract = _FakeContract(
        document_category=None,
        storage_location=None,
        needs_manual_review=True,
    )

    real_apply = endpoint_mod.apply_category_choice

    def _apply_with_fake_fetcher(db, *, contract_id, document_category,
                                 storage_location, user=None):
        # Route the handler through the fake contract fetcher so no DB is hit;
        # the service still runs its real mutation + audit path on the fake
        # session passed via the get_db override.
        fetcher = _FakeContractFetcher(
            contract if contract_id == contract.id else None
        )
        return real_apply(
            db,
            contract_id=contract_id,
            document_category=document_category,
            storage_location=storage_location,
            user=user,
            fetcher=fetcher,
        )

    endpoint_mod.apply_category_choice = _apply_with_fake_fetcher

    backend = StaticTokenAuthBackend()
    backend.register(
        "legal-token",
        build_authenticated_user(
            auth_identity="legal@corp",
            roles=[UserRole.LEGAL_REVIEWER],
            user_id=str(uuid.uuid4()),
        ),
    )
    backend.register(
        "biz-token",
        build_authenticated_user(
            auth_identity="biz@corp", roles=[UserRole.BUSINESS_PROCUREMENT]
        ),
    )

    app = FastAPI()
    app.include_router(contracts_router)
    app.dependency_overrides[get_db] = lambda: session
    app.dependency_overrides[get_auth_backend] = lambda: backend

    client = TestClient(app)
    try:
        yield client, session, contract
    finally:
        endpoint_mod.apply_category_choice = real_apply


def test_endpoint_patch_category_success(contract_api):
    client, session, contract = contract_api
    resp = client.patch(
        f"/contracts/{contract.id}/category",
        headers=_auth("legal-token"),
        json={"document_category": "NDA", "storage_location": "library/nda"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["document_category"] == "NDA"
    assert body["storage_location"] == "library/nda"
    assert body["needs_manual_review"] is False
    assert contract.document_category == "NDA"
    # Audit recorded (Kebutuhan 10.6).
    assert any(
        e.event_type == EVENT_CATEGORY_APPLIED for e in session.audit_entries
    )


def test_endpoint_patch_category_not_found(contract_api):
    client, session, _ = contract_api
    resp = client.patch(
        f"/contracts/{uuid.uuid4()}/category",
        headers=_auth("legal-token"),
        json={"document_category": "NDA"},
    )
    assert resp.status_code == 404
    assert session.committed == 0


def test_endpoint_patch_category_requires_authentication(contract_api):
    client, session, contract = contract_api
    resp = client.patch(
        f"/contracts/{contract.id}/category",
        json={"document_category": "NDA"},
    )
    assert resp.status_code == 401
    assert resp.json()["detail"] == AUTH_REQUIRED_MESSAGE
    assert session.committed == 0


def test_endpoint_patch_category_rejects_unauthorized_role(contract_api):
    client, session, contract = contract_api
    resp = client.patch(
        f"/contracts/{contract.id}/category",
        headers=_auth("biz-token"),
        json={"document_category": "NDA"},
    )
    assert resp.status_code == 403
    assert session.committed == 0


# ===========================================================================
# Endpoint tests — /taxonomy/categories (Kebutuhan 10.7)
# ===========================================================================


@pytest.fixture
def taxonomy_api():
    """Mount the taxonomy router with a fake session + in-memory category store."""
    import app.api.taxonomy as endpoint_mod

    session = _FakeSession()
    store = _FakeCategoryFetcher()

    real_create = endpoint_mod.create_category
    real_update = endpoint_mod.update_category
    real_delete = endpoint_mod.delete_category
    real_list = endpoint_mod.list_categories

    def _create(db, *, name, storage_location_mapping, editable=True, user=None):
        result = real_create(
            db,
            name=name,
            storage_location_mapping=storage_location_mapping,
            editable=editable,
            user=user,
            fetcher=store,
        )
        # Reflect the new row into the shared store so later update/delete see it.
        for cat in session.categories:
            if cat not in store.rows:
                store.rows.append(cat)
        return result

    def _update(db, *, category_id, name=None, storage_location_mapping=None,
                editable=None, user=None):
        return real_update(
            db,
            category_id=category_id,
            name=name,
            storage_location_mapping=storage_location_mapping,
            editable=editable,
            user=user,
            fetcher=store,
        )

    def _delete(db, *, category_id, user=None):
        result = real_delete(db, category_id=category_id, user=user, fetcher=store)
        store.rows = [r for r in store.rows if getattr(r, "id", None) != category_id]
        return result

    def _list(db):
        return real_list(db, fetcher=store)

    endpoint_mod.create_category = _create
    endpoint_mod.update_category = _update
    endpoint_mod.delete_category = _delete
    endpoint_mod.list_categories = _list

    backend = StaticTokenAuthBackend()
    backend.register(
        "co-token",
        build_authenticated_user(
            auth_identity="co@corp",
            roles=[UserRole.LEGAL_OFFICER],
            user_id=str(uuid.uuid4()),
        ),
    )
    backend.register(
        "biz-token",
        build_authenticated_user(
            auth_identity="biz@corp", roles=[UserRole.BUSINESS_PROCUREMENT]
        ),
    )

    app = FastAPI()
    app.include_router(taxonomy_router)
    app.dependency_overrides[get_db] = lambda: session
    app.dependency_overrides[get_auth_backend] = lambda: backend

    client = TestClient(app)
    try:
        yield client, session, store
    finally:
        endpoint_mod.create_category = real_create
        endpoint_mod.update_category = real_update
        endpoint_mod.delete_category = real_delete
        endpoint_mod.list_categories = real_list


def test_endpoint_taxonomy_create_success(taxonomy_api):
    client, session, _ = taxonomy_api
    resp = client.post(
        "/taxonomy/categories",
        headers=_auth("co-token"),
        json={"name": "NDA", "storage_location_mapping": "library/nda"},
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["name"] == "NDA"
    assert body["editable"] is True
    uuid.UUID(body["category_id"])
    assert any(
        e.event_type == EVENT_TAXONOMY_CATEGORY_CREATED
        for e in session.audit_entries
    )


def test_endpoint_taxonomy_list_returns_categories(taxonomy_api):
    client, _session, store = taxonomy_api
    store.rows.append(_make_category(name="NDA"))
    store.rows.append(_make_category(name="Sewa"))
    resp = client.get("/taxonomy/categories", headers=_auth("co-token"))
    assert resp.status_code == 200, resp.text
    names = [c["name"] for c in resp.json()]
    assert names == ["NDA", "Sewa"]  # ordered by name


def test_endpoint_taxonomy_list_requires_auth(taxonomy_api):
    client, _session, _store = taxonomy_api
    resp = client.get("/taxonomy/categories")
    assert resp.status_code == 401


def test_endpoint_taxonomy_list_forbidden_for_unauthorized(taxonomy_api):
    client, _session, _store = taxonomy_api
    resp = client.get("/taxonomy/categories", headers=_auth("biz-token"))
    assert resp.status_code == 403


def test_endpoint_taxonomy_create_duplicate_name_conflict(taxonomy_api):
    client, _, store = taxonomy_api
    store.rows.append(_make_category(name="NDA"))
    resp = client.post(
        "/taxonomy/categories",
        headers=_auth("co-token"),
        json={"name": "NDA", "storage_location_mapping": "library/nda"},
    )
    assert resp.status_code == 409


def test_endpoint_taxonomy_update_success(taxonomy_api):
    client, session, store = taxonomy_api
    cat = _make_category(name="NDA", storage="library/nda")
    store.rows.append(cat)

    resp = client.patch(
        f"/taxonomy/categories/{cat.id}",
        headers=_auth("co-token"),
        json={"storage_location_mapping": "library/nda-new"},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["storage_location_mapping"] == "library/nda-new"
    assert any(
        e.event_type == EVENT_TAXONOMY_CATEGORY_UPDATED
        for e in session.audit_entries
    )


def test_endpoint_taxonomy_update_non_editable_conflict(taxonomy_api):
    client, _, store = taxonomy_api
    cat = _make_category(name="System", editable=False)
    store.rows.append(cat)
    resp = client.patch(
        f"/taxonomy/categories/{cat.id}",
        headers=_auth("co-token"),
        json={"name": "New"},
    )
    assert resp.status_code == 409


def test_endpoint_taxonomy_delete_success(taxonomy_api):
    client, session, store = taxonomy_api
    cat = _make_category(name="NDA")
    store.rows.append(cat)

    resp = client.delete(
        f"/taxonomy/categories/{cat.id}",
        headers=_auth("co-token"),
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["name"] == "NDA"
    assert any(
        e.event_type == EVENT_TAXONOMY_CATEGORY_DELETED
        for e in session.audit_entries
    )


def test_endpoint_taxonomy_delete_not_found(taxonomy_api):
    client, _, _ = taxonomy_api
    resp = client.delete(
        f"/taxonomy/categories/{uuid.uuid4()}",
        headers=_auth("co-token"),
    )
    assert resp.status_code == 404


def test_endpoint_taxonomy_requires_authentication(taxonomy_api):
    client, session, _ = taxonomy_api
    resp = client.post(
        "/taxonomy/categories",
        json={"name": "NDA", "storage_location_mapping": "library/nda"},
    )
    assert resp.status_code == 401
    assert resp.json()["detail"] == AUTH_REQUIRED_MESSAGE
    assert session.committed == 0


def test_endpoint_taxonomy_rejects_unauthorized_role(taxonomy_api):
    client, session, _ = taxonomy_api
    resp = client.post(
        "/taxonomy/categories",
        headers=_auth("biz-token"),
        json={"name": "NDA", "storage_location_mapping": "library/nda"},
    )
    assert resp.status_code == 403
    assert session.committed == 0
