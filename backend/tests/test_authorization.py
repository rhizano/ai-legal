"""Unit tests for the pure authorization core (Task 4.1).

Exercises ``authorize(user, action, resource)`` as an allow/deny matrix across
roles and actions, plus the scoped per-resource assignment rules for the
multi-team validation actions (Kebutuhan 6.7, 7.6, 18.1, 18.7, 21.4, 21.5).

These tests require no database and no HTTP — the authorization logic is a pure
function over value objects.
"""

from __future__ import annotations

import pytest

from app.auth.authorization import (
    REASON_AUTH_REQUIRED,
    REASON_INSUFFICIENT_AUTHORIZATION,
    ROLE_ACTION_MATRIX,
    WILDCARD_ASSIGNMENT,
    Action,
    AuthenticatedUser,
    Decision,
    Resource,
    ResourceType,
    authorize,
)
from app.models.enums import UserRole


def _user(*roles: UserRole, assignments=()) -> AuthenticatedUser:
    return AuthenticatedUser(
        auth_identity="u",
        roles=frozenset(roles),
        assignments=frozenset(assignments),
    )


# ---------------------------------------------------------------------------
# Unauthenticated (Kebutuhan 6.7, 7.6, 21.5)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "action",
    [
        Action.SEARCH_REPOSITORY,
        Action.READ_CONTRACT,
        Action.READ_ANALYSIS,
        Action.SEARCH_PRECEDENT,
        Action.VALIDATE_FINDING,
    ],
)
def test_unauthenticated_is_denied_with_auth_required(action):
    decision = authorize(None, action, Resource(type=ResourceType.CONTRACT_DOCUMENT))
    assert decision.allow is False
    assert decision.reason == REASON_AUTH_REQUIRED


# ---------------------------------------------------------------------------
# Global role → action matrix (allow)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("role", "action", "resource_type"),
    [
        (UserRole.LEGAL_OFFICER, Action.UPLOAD_CONTRACT, ResourceType.CONTRACT_DOCUMENT),
        (UserRole.LEGAL_OFFICER, Action.MANAGE_TAXONOMY, ResourceType.TAXONOMY),
        (UserRole.LEGAL_OFFICER, Action.SEARCH_REPOSITORY, ResourceType.REPOSITORY),
        (UserRole.LEGAL_COUNSEL, Action.WRITE_PRECEDENT, ResourceType.PRECEDENT),
        (UserRole.LEGAL_COUNSEL, Action.WRITE_APPROVED_DOCUMENT, ResourceType.APPROVED_DOCUMENT),
        (UserRole.LEGAL_REVIEWER, Action.EXPORT_AUDIT_REPORT, ResourceType.AUDIT_REPORT),
        (UserRole.LEGAL_REVIEWER, Action.COMPARE_CONTRACTS, ResourceType.CONTRACT_DOCUMENT),
        (UserRole.FINANCE_REVIEWER, Action.READ_ANALYSIS, ResourceType.ANALYSIS_RESULT),
        (UserRole.TAX_REVIEWER, Action.SEARCH_PRECEDENT, ResourceType.PRECEDENT),
        (UserRole.BUSINESS_PROCUREMENT, Action.UPLOAD_CONTRACT, ResourceType.CONTRACT_DOCUMENT),
        (UserRole.BUSINESS_PROCUREMENT, Action.READ_CONTRACT, ResourceType.CONTRACT_DOCUMENT),
    ],
)
def test_role_grants_allowed_action(role, action, resource_type):
    decision = authorize(_user(role), action, Resource(type=resource_type))
    assert decision.allow is True


# ---------------------------------------------------------------------------
# Global role → action matrix (deny: insufficient authorization)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("role", "action", "resource_type"),
    [
        # Finance/Tax cannot curate knowledge or upload.
        (UserRole.FINANCE_REVIEWER, Action.WRITE_APPROVED_DOCUMENT, ResourceType.APPROVED_DOCUMENT),
        (UserRole.FINANCE_REVIEWER, Action.UPLOAD_CONTRACT, ResourceType.CONTRACT_DOCUMENT),
        (UserRole.TAX_REVIEWER, Action.MANAGE_TAXONOMY, ResourceType.TAXONOMY),
        # Business/Procurement cannot validate findings, write precedents, or export.
        (UserRole.BUSINESS_PROCUREMENT, Action.VALIDATE_FINDING, ResourceType.FINDING),
        (UserRole.BUSINESS_PROCUREMENT, Action.WRITE_PRECEDENT, ResourceType.PRECEDENT),
        (UserRole.BUSINESS_PROCUREMENT, Action.EXPORT_AUDIT_REPORT, ResourceType.AUDIT_REPORT),
        (UserRole.BUSINESS_PROCUREMENT, Action.READ_PRECEDENT, ResourceType.PRECEDENT),
        # Finance cannot compare contracts (Legal/operational only).
        (UserRole.FINANCE_REVIEWER, Action.COMPARE_CONTRACTS, ResourceType.CONTRACT_DOCUMENT),
    ],
)
def test_role_denies_disallowed_action_with_insufficient_authorization(
    role, action, resource_type
):
    decision = authorize(_user(role), action, Resource(type=resource_type))
    assert decision.allow is False
    assert decision.reason == REASON_INSUFFICIENT_AUTHORIZATION


def test_user_with_no_roles_is_denied_everything():
    user = _user()
    for action in Action:
        decision = authorize(user, action, Resource(type=ResourceType.CONTRACT_DOCUMENT))
        assert decision.allow is False
        assert decision.reason == REASON_INSUFFICIENT_AUTHORIZATION


def test_multiple_roles_union_permissions():
    # A User holding Finance + Legal gains Legal's upload/export on top of the
    # shared review actions.
    user = _user(UserRole.FINANCE_REVIEWER, UserRole.LEGAL_REVIEWER)
    assert authorize(
        user, Action.EXPORT_AUDIT_REPORT, Resource(type=ResourceType.AUDIT_REPORT)
    ).allow
    assert authorize(
        user, Action.READ_ANALYSIS, Resource(type=ResourceType.ANALYSIS_RESULT)
    ).allow


# ---------------------------------------------------------------------------
# Scoped validation actions (Kebutuhan 18.1, 18.7)
# ---------------------------------------------------------------------------


def test_scoped_validate_finding_requires_assignment():
    ref = "finding:abc-123"
    assigned = _user(UserRole.LEGAL_REVIEWER, assignments=[ref])
    unassigned = _user(UserRole.LEGAL_REVIEWER)

    resource = Resource(type=ResourceType.FINDING, ref=ref)

    assert authorize(assigned, Action.VALIDATE_FINDING, resource).allow is True

    denied = authorize(unassigned, Action.VALIDATE_FINDING, resource)
    assert denied.allow is False
    assert denied.reason == REASON_INSUFFICIENT_AUTHORIZATION


def test_scoped_action_denied_without_concrete_resource_ref():
    # No concrete ref → cannot scope → denied for a scoped action.
    assigned = _user(UserRole.LEGAL_REVIEWER, assignments=["finding:abc-123"])
    decision = authorize(
        assigned, Action.VALIDATE_FINDING, Resource(type=ResourceType.FINDING)
    )
    assert decision.allow is False
    assert decision.reason == REASON_INSUFFICIENT_AUTHORIZATION


def test_scoped_decide_redline_requires_assignment():
    ref = "redline:r1"
    resource = Resource(type=ResourceType.REDLINE, ref=ref)
    assert authorize(
        _user(UserRole.FINANCE_REVIEWER, assignments=[ref]), Action.DECIDE_REDLINE, resource
    ).allow
    assert not authorize(
        _user(UserRole.FINANCE_REVIEWER), Action.DECIDE_REDLINE, resource
    ).allow


def test_global_wildcard_assignment_satisfies_scoped_action():
    # A review-team User assigned to the global wildcard "*" may validate any
    # Finding without a per-resource assignment (admin / dev convenience).
    user = _user(UserRole.LEGAL_REVIEWER, assignments=[WILDCARD_ASSIGNMENT])
    for ref in ("finding:a", "finding:b"):
        resource = Resource(type=ResourceType.FINDING, ref=ref)
        assert authorize(user, Action.VALIDATE_FINDING, resource).allow is True


def test_type_scoped_wildcard_only_covers_its_type():
    # "finding:*" covers findings but not redlines.
    user = _user(UserRole.LEGAL_REVIEWER, assignments=["finding:*"])
    assert authorize(
        user, Action.VALIDATE_FINDING, Resource(type=ResourceType.FINDING, ref="finding:a")
    ).allow is True
    assert authorize(
        user, Action.DECIDE_REDLINE, Resource(type=ResourceType.REDLINE, ref="redline:a")
    ).allow is False


def test_wildcard_still_requires_review_team_role():
    # The wildcard does not bypass the review-team-role requirement.
    user = AuthenticatedUser(
        auth_identity="co",
        roles=frozenset({UserRole.BUSINESS_PROCUREMENT}),
        assignments=frozenset({WILDCARD_ASSIGNMENT}),
    )
    assert authorize(
        user, Action.VALIDATE_FINDING, Resource(type=ResourceType.FINDING, ref="finding:a")
    ).allow is False


def test_scoped_assignment_requires_validator_role():
    # Legal Officer validates every domain, so an assignment suffices; a
    # Business/Procurement user never validates, even with an assignment.
    ref = "finding:xyz"
    resource = Resource(type=ResourceType.FINDING, ref=ref)
    officer = AuthenticatedUser(
        auth_identity="co",
        roles=frozenset({UserRole.LEGAL_OFFICER}),
        assignments=frozenset({ref}),
    )
    assert authorize(officer, Action.VALIDATE_FINDING, resource).allow is True
    buyer = AuthenticatedUser(
        auth_identity="bp",
        roles=frozenset({UserRole.BUSINESS_PROCUREMENT}),
        assignments=frozenset({ref}),
    )
    assert authorize(buyer, Action.VALIDATE_FINDING, resource).allow is False


# ---------------------------------------------------------------------------
# Decision value object & matrix sanity
# ---------------------------------------------------------------------------


def test_decision_is_truthy_by_allow():
    assert bool(Decision(allow=True, reason="x")) is True
    assert bool(Decision(allow=False, reason="x")) is False


def test_reason_never_contains_resource_ref():
    # Deny reasons must be the fixed content-free strings (Kebutuhan 6.7/7.6/18.7/21.5).
    secret_ref = "contract_document:super-secret-id"
    decision = authorize(
        _user(UserRole.FINANCE_REVIEWER),
        Action.WRITE_APPROVED_DOCUMENT,
        Resource(type=ResourceType.APPROVED_DOCUMENT, ref=secret_ref),
    )
    assert secret_ref not in decision.reason
    assert decision.reason == REASON_INSUFFICIENT_AUTHORIZATION


def test_every_role_has_matrix_entry():
    # Every UserRole (review + operational) is represented in the matrix.
    for role in UserRole:
        assert role in ROLE_ACTION_MATRIX
