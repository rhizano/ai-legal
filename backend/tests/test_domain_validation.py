"""Clause-domain validation rights: each team validates only its own domain."""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.auth.authorization import (
    WILDCARD_ASSIGNMENT,
    AuthenticatedUser,
    can_validate_domain,
    validation_domains,
)
from app.models.enums import UserRole
from app.services import validation_workflow as vw


def _user(*roles: UserRole) -> AuthenticatedUser:
    return AuthenticatedUser(
        auth_identity="u", roles=frozenset(roles), assignments=frozenset({WILDCARD_ASSIGNMENT})
    )


@pytest.mark.parametrize(
    ("role", "allowed"),
    [
        (UserRole.LEGAL_REVIEWER, ["Legal"]),
        (UserRole.FINANCE_REVIEWER, ["Finance"]),
        (UserRole.TAX_REVIEWER, ["Tax"]),
        (UserRole.LEGAL_OFFICER, ["Legal", "Finance", "Tax"]),
        (UserRole.LEGAL_COUNSEL, ["Legal", "Finance", "Tax"]),
        (UserRole.BUSINESS_PROCUREMENT, []),
    ],
)
def test_validation_domains_per_role(role: UserRole, allowed: list[str]) -> None:
    user = _user(role)
    assert validation_domains(user) == allowed
    for domain in ("Legal", "Finance", "Tax"):
        assert can_validate_domain(user, domain) is (domain in allowed)


def test_unknown_domain_is_treated_as_legal() -> None:
    assert can_validate_domain(_user(UserRole.LEGAL_REVIEWER), None)
    assert not can_validate_domain(_user(UserRole.FINANCE_REVIEWER), None)


class _Session:
    def __init__(self) -> None:
        self.added: list[object] = []
        self.commits = 0

    def add(self, obj: object) -> None:
        self.added.append(obj)

    def flush(self) -> None:
        pass

    def commit(self) -> None:
        self.commits += 1


class _Fetcher:
    def __init__(self, obj: object) -> None:
        self._obj = obj

    def get(self, _id):  # noqa: ANN001
        return self._obj


def _finding(domain: str) -> SimpleNamespace:
    clause = SimpleNamespace(domain=domain, text="x", clause_type="Rights and Obligations")
    return SimpleNamespace(
        validation_status="none", validation_reason=None, clause=clause
    )


def test_finance_cannot_validate_legal_finding_and_nothing_is_written() -> None:
    session = _Session()
    finding = _finding("Legal")
    with pytest.raises(vw.DomainNotPermittedError):
        vw.validate_finding(
            session, finding_id=uuid.uuid4(), status="accepted",
            user=_user(UserRole.FINANCE_REVIEWER), fetcher=_Fetcher(finding),
        )
    assert finding.validation_status == "none"
    assert session.commits == 0 and session.added == []


def test_team_validates_its_own_domain() -> None:
    session = _Session()
    finding = _finding("Finance")
    vw.validate_finding(
        session, finding_id=uuid.uuid4(), status="accepted",
        user=_user(UserRole.FINANCE_REVIEWER), fetcher=_Fetcher(finding),
    )
    assert finding.validation_status == "accepted"
    assert session.commits == 1


def test_redline_decision_respects_domain() -> None:
    redline = SimpleNamespace(
        decision="none", clause=SimpleNamespace(domain="Tax", text="x", clause_type="x")
    )
    with pytest.raises(vw.DomainNotPermittedError):
        vw.decide_redline(
            _Session(), redline_id=uuid.uuid4(), decision="accepted",
            user=_user(UserRole.LEGAL_REVIEWER), fetcher=_Fetcher(redline),
        )
    vw.decide_redline(
        _Session(), redline_id=uuid.uuid4(), decision="accepted",
        user=_user(UserRole.LEGAL_OFFICER), fetcher=_Fetcher(redline),
    )
    assert redline.decision == "accepted"


def test_dev_roles_endpoint_only_in_development(monkeypatch) -> None:
    from app.api import auth as auth_api
    from app.config import Environment, Settings

    app = FastAPI()
    app.include_router(auth_api.router)
    client = TestClient(app)

    monkeypatch.setattr(auth_api, "get_settings", lambda: Settings(environment=Environment.DEVELOPMENT))
    rows = client.get("/auth/dev-roles").json()
    # Business/Procurement is hidden from the picker (covered by Legal Officer).
    assert {r["role"] for r in rows} == {r.value for r in UserRole} - {"Business/Procurement"}

    monkeypatch.setattr(auth_api, "get_settings", lambda: Settings(environment=Environment.PRODUCTION))
    assert client.get("/auth/dev-roles").status_code == 404
