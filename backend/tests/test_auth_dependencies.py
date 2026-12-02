"""Tests for the FastAPI auth dependencies (Task 4.1).

Mounts dummy protected endpoints inside the test (no real domain endpoints are
built here — that is later tasks) and drives them with ``TestClient`` to verify:

- missing/invalid bearer token → **401 "autentikasi diperlukan"** (Kebutuhan
  21.5, 6.7, 7.6);
- authenticated but unauthorized → **403 "otorisasi tidak mencukupi"**
  (Kebutuhan 4.3, 18.7, 21.4);
- authorized → the handler runs and returns content;
- rejections never leak the protected resource content (Property 22,
  Kebutuhan 6.7, 7.6, 18.7, 21.5).
"""

from __future__ import annotations

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from app.auth import (
    AUTH_REQUIRED_MESSAGE,
    INSUFFICIENT_AUTHORIZATION_MESSAGE,
    Action,
    AuthenticatedUser,
    ResourceType,
    get_auth_backend,
    get_current_user,
    require_authorization,
    require_roles,
)
from app.auth.dependencies import StaticTokenAuthBackend, build_authenticated_user
from app.models.enums import UserRole

SECRET_CONTENT = "ISI-RAHASIA-KONTRAK-12345"

# Build the dependency callables once at module scope (the idiomatic pattern:
# the factory result is a reusable dependency referenced from the signature).
_read_contract_dep = require_authorization(
    Action.READ_CONTRACT, ResourceType.CONTRACT_DOCUMENT
)
_write_approved_dep = require_authorization(
    Action.WRITE_APPROVED_DOCUMENT, ResourceType.APPROVED_DOCUMENT
)
_validate_finding_dep = require_authorization(
    Action.VALIDATE_FINDING, ResourceType.FINDING
)
_manage_taxonomy_dep = require_roles(UserRole.LEGAL_OFFICER)


@pytest.fixture
def app_and_backend():
    """Build a tiny app with dummy protected endpoints and a static backend."""
    backend = StaticTokenAuthBackend()

    legal_user = build_authenticated_user(
        auth_identity="legal@corp",
        roles=[UserRole.LEGAL_REVIEWER],
        assignments=["finding:f-assigned"],
    )
    finance_user = build_authenticated_user(
        auth_identity="finance@corp",
        roles=[UserRole.FINANCE_REVIEWER],
    )
    backend.register("legal-token", legal_user)
    backend.register("finance-token", finance_user)

    app = FastAPI()

    @app.get("/dummy/contract")
    def read_contract(user: AuthenticatedUser = Depends(_read_contract_dep)):
        # Content is only ever reached past authorization.
        return {"content": SECRET_CONTENT, "user": user.auth_identity}

    @app.post("/dummy/approved-documents")
    def write_approved(user: AuthenticatedUser = Depends(_write_approved_dep)):
        return {"content": SECRET_CONTENT}

    @app.post("/dummy/findings/{finding_id}/validation")
    def validate_finding(
        finding_id: str,
        user: AuthenticatedUser = Depends(_validate_finding_dep),
    ):
        return {"content": SECRET_CONTENT, "finding_id": finding_id}

    @app.get("/dummy/taxonomy")
    def manage_taxonomy(user: AuthenticatedUser = Depends(_manage_taxonomy_dep)):
        return {"content": SECRET_CONTENT}

    @app.get("/dummy/me")
    def me(user: AuthenticatedUser = Depends(get_current_user)):
        return {"auth_identity": user.auth_identity}

    # Point the dependency at this test's backend.
    app.dependency_overrides[get_auth_backend] = lambda: backend

    return app, backend


@pytest.fixture
def client(app_and_backend):
    app, _ = app_and_backend
    return TestClient(app)


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


# ---------------------------------------------------------------------------
# get_current_user — 401 on missing/invalid credential (Kebutuhan 21.5)
# ---------------------------------------------------------------------------


def test_missing_token_returns_401(client):
    resp = client.get("/dummy/me")
    assert resp.status_code == 401
    assert resp.json()["detail"] == AUTH_REQUIRED_MESSAGE


def test_invalid_token_returns_401(client):
    resp = client.get("/dummy/me", headers=_auth("not-a-real-token"))
    assert resp.status_code == 401
    assert resp.json()["detail"] == AUTH_REQUIRED_MESSAGE


def test_valid_token_resolves_user(client):
    resp = client.get("/dummy/me", headers=_auth("legal-token"))
    assert resp.status_code == 200
    assert resp.json()["auth_identity"] == "legal@corp"


# ---------------------------------------------------------------------------
# require_authorization — 401 vs 403 vs allow, no content leak
# ---------------------------------------------------------------------------


def test_protected_contract_unauthenticated_401_no_leak(client):
    resp = client.get("/dummy/contract")
    assert resp.status_code == 401
    assert resp.json()["detail"] == AUTH_REQUIRED_MESSAGE
    assert SECRET_CONTENT not in resp.text


def test_protected_contract_authorized_returns_content(client):
    resp = client.get("/dummy/contract", headers=_auth("finance-token"))
    assert resp.status_code == 200
    assert resp.json()["content"] == SECRET_CONTENT


def test_write_approved_unauthorized_403_no_leak(client):
    # Finance lacks WRITE_APPROVED_DOCUMENT → 403, and content is not revealed.
    resp = client.post("/dummy/approved-documents", headers=_auth("finance-token"))
    assert resp.status_code == 403
    assert resp.json()["detail"] == INSUFFICIENT_AUTHORIZATION_MESSAGE
    assert SECRET_CONTENT not in resp.text


def test_write_approved_unauthenticated_401(client):
    resp = client.post("/dummy/approved-documents")
    assert resp.status_code == 401
    assert resp.json()["detail"] == AUTH_REQUIRED_MESSAGE


# ---------------------------------------------------------------------------
# Scoped validation action via path param (Kebutuhan 18.1, 18.7)
# ---------------------------------------------------------------------------


def test_validate_finding_assigned_allows(client):
    resp = client.post(
        "/dummy/findings/f-assigned/validation", headers=_auth("legal-token")
    )
    assert resp.status_code == 200
    assert resp.json()["finding_id"] == "f-assigned"


def test_validate_finding_unassigned_403_no_leak(client):
    # Legal user, but not assigned to this finding → 403 without content leak.
    resp = client.post(
        "/dummy/findings/f-other/validation", headers=_auth("legal-token")
    )
    assert resp.status_code == 403
    assert resp.json()["detail"] == INSUFFICIENT_AUTHORIZATION_MESSAGE
    assert SECRET_CONTENT not in resp.text


# ---------------------------------------------------------------------------
# require_roles factory
# ---------------------------------------------------------------------------


def test_require_roles_rejects_wrong_role_403(client):
    resp = client.get("/dummy/taxonomy", headers=_auth("legal-token"))
    assert resp.status_code == 403
    assert resp.json()["detail"] == INSUFFICIENT_AUTHORIZATION_MESSAGE


def test_require_roles_unauthenticated_401(client):
    resp = client.get("/dummy/taxonomy")
    assert resp.status_code == 401
    assert resp.json()["detail"] == AUTH_REQUIRED_MESSAGE


def test_require_roles_allows_matching_role(app_and_backend):
    app, backend = app_and_backend
    backend.register(
        "co-token",
        build_authenticated_user(
            auth_identity="co@corp", roles=[UserRole.LEGAL_OFFICER]
        ),
    )
    client = TestClient(app)
    resp = client.get("/dummy/taxonomy", headers=_auth("co-token"))
    assert resp.status_code == 200
    assert resp.json()["content"] == SECRET_CONTENT
