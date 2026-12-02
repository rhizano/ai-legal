"""Pure authorization logic — ``authorize(user, action, resource)``.

This module is the testable core of the Auth & RBAC component (design §1). It is
deliberately free of FastAPI / HTTP / database concerns so the authorization
matrix can be unit-tested exhaustively (Kebutuhan 6.7, 7.6, 18.1, 18.7, 21.4,
21.5). The HTTP wiring lives in :mod:`app.auth.dependencies`.

Model
-----
- :class:`AuthenticatedUser` — the authenticated principal: a stable
  ``auth_identity`` plus the set of :class:`~app.models.enums.UserRole` the User
  holds and the set of resource references the User is *scoped-assigned* to
  (``assignments: {contract_id|finding_id -> role}`` from the data model). It is
  a plain, DB-free value object so authorization can be reasoned about (and
  tested) without a live database.
- :class:`Action` — the domain action being attempted.
- :class:`Resource` — what the action targets (a type plus an optional concrete
  reference such as ``contract_document:<id>``).
- :class:`Decision` — ``{allow: bool, reason: str}``.

Policy
------
Authorization is role-based with two layers:

1. A **global role → action matrix** (:data:`ROLE_ACTION_MATRIX`): does *any*
   role the User holds grant the attempted action at all?
2. A **scoped-assignment check** for the multi-team validation actions
   (Kebutuhan 18.1, 18.7): validating a Finding / deciding a Redline / giving
   feedback additionally requires that one of the User's Legal/Finance/Tax roles
   is assigned to the specific Contract_Document or Finding being acted on.
3. A **domain check** for validating a Finding / deciding a Redline: the
   clause's review domain (Legal / Finance / Tax) must belong to the caller's
   team; Legal Officer and Legal Counsel validate every domain
   (:func:`can_validate_domain`, enforced in the validation workflow, which
   knows the clause).

``authorize`` returns a :class:`Decision`; it never raises for an ordinary
deny and never includes resource content in ``reason`` (Kebutuhan 6.7, 7.6,
18.7, 21.5 — rejections must not leak content).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum

from app.models.enums import UserRole

# ---------------------------------------------------------------------------
# Deny reasons — fixed, content-free strings (Kebutuhan 6.7, 7.6, 18.7, 21.5)
# ---------------------------------------------------------------------------

#: Reason returned when the principal is not authenticated.
REASON_AUTH_REQUIRED = "autentikasi diperlukan"
#: Reason returned when an authenticated principal lacks authorization.
REASON_INSUFFICIENT_AUTHORIZATION = "otorisasi tidak mencukupi"
#: Reason returned when authorization succeeds.
REASON_ALLOWED = "diizinkan"


class ResourceType(StrEnum):
    """The kind of domain resource an :class:`Action` targets.

    Used both to pick the right policy and to keep deny reasons content-free:
    only the *type* of a resource is ever named, never its content.
    """

    CONTRACT_DOCUMENT = "contract_document"
    ANALYSIS_RESULT = "analysis_result"
    FINDING = "finding"
    REDLINE = "redline"
    PRECEDENT = "precedent"
    APPROVED_DOCUMENT = "approved_document"
    REPOSITORY = "repository"
    KNOWLEDGE_BASE = "knowledge_base"
    TAXONOMY = "taxonomy"
    DASHBOARD = "dashboard"
    AUDIT_REPORT = "audit_report"


class Action(StrEnum):
    """A domain action subject to authorization.

    Grouped by the requirement that motivates it. Values are stable string
    identifiers so routers can refer to actions without importing the enum.
    """

    # Repository / knowledge search & precedent research (Kebutuhan 6, 7)
    SEARCH_REPOSITORY = "repository.search"
    READ_PRECEDENT = "precedent.read"
    SEARCH_PRECEDENT = "precedent.search"
    WRITE_PRECEDENT = "precedent.write"

    # Contract_Document & analysis access (Kebutuhan 21.4, 21.5)
    READ_CONTRACT = "contract.read"
    UPLOAD_CONTRACT = "contract.upload"
    DELETE_CONTRACT = "contract.delete"
    READ_ANALYSIS = "analysis.read"
    COMPARE_CONTRACTS = "contract.compare"

    # Approved_Document / knowledge curation (Kebutuhan 4)
    WRITE_APPROVED_DOCUMENT = "approved_document.write"
    MANAGE_TAXONOMY = "taxonomy.manage"

    # Multi-team validation workflow (Kebutuhan 18)
    VALIDATE_FINDING = "finding.validate"
    DECIDE_REDLINE = "redline.decide"
    SUBMIT_FEEDBACK = "finding.feedback"

    # Review / reporting (Kebutuhan 16, 17, 19, 20)
    REVIEW_DOCUMENT = "document.review"
    VIEW_DASHBOARD = "dashboard.view"
    EXPORT_AUDIT_REPORT = "audit_report.export"


# Review-team roles whose validation authority is scoped per Contract_Document /
# Finding (Kebutuhan 18.1). A User "assigned" to a resource holds one of these.
REVIEW_TEAM_ROLES: frozenset[UserRole] = frozenset(
    {UserRole.LEGAL_REVIEWER, UserRole.FINANCE_REVIEWER, UserRole.TAX_REVIEWER}
)

# Senior roles that may validate Findings / Redlines of every domain.
ALL_DOMAIN_VALIDATOR_ROLES: frozenset[UserRole] = frozenset(
    {UserRole.LEGAL_OFFICER, UserRole.LEGAL_COUNSEL}
)

# Roles that can hold a scoped validation assignment.
VALIDATOR_ROLES: frozenset[UserRole] = REVIEW_TEAM_ROLES | ALL_DOMAIN_VALIDATOR_ROLES

# The review team responsible for each clause domain (ClauseDomain value).
DOMAIN_TEAM_ROLE: dict[str, UserRole] = {
    "Legal": UserRole.LEGAL_REVIEWER,
    "Finance": UserRole.FINANCE_REVIEWER,
    "Tax": UserRole.TAX_REVIEWER,
}

#: Fixed, content-free reason for a validation outside the caller's domain.
REASON_DOMAIN_NOT_PERMITTED = (
    "otorisasi tidak mencukupi: klausul ini hanya dapat divalidasi oleh tim domainnya"
)


def validation_domains(user: AuthenticatedUser | None) -> list[str]:
    """Clause domains whose Findings/Redlines ``user`` may validate.

    Legal Officer and Legal Counsel: every domain. Legal / Finance / Tax:
    only their own domain. Any other role: none.
    """
    if user is None:
        return []
    if user.roles & ALL_DOMAIN_VALIDATOR_ROLES:
        return list(DOMAIN_TEAM_ROLE)
    return [domain for domain, role in DOMAIN_TEAM_ROLE.items() if role in user.roles]


def can_validate_domain(user: AuthenticatedUser | None, domain: str | None) -> bool:
    """Whether ``user`` may validate a clause of ``domain`` (unknown → Legal)."""
    return (domain or "Legal") in validation_domains(user)

# Actions that, beyond the global matrix, additionally require a role assignment
# scoped to the specific Contract_Document / Finding (Kebutuhan 18.1, 18.7).
_SCOPED_ACTIONS: frozenset[Action] = frozenset(
    {Action.VALIDATE_FINDING, Action.DECIDE_REDLINE, Action.SUBMIT_FEEDBACK}
)


# ---------------------------------------------------------------------------
# Role → action permission matrix
# ---------------------------------------------------------------------------
#
# A role grants an action iff the action is in its permitted set. A User holds a
# subset of roles; the effective permission set is the union over held roles.
# Operational roles (Legal Officer, Legal Counsel, Business/Procurement)
# are supported alongside the Legal/Finance/Tax review teams.

_LEGAL_FINANCE_TAX_COMMON: frozenset[Action] = frozenset(
    {
        Action.SEARCH_REPOSITORY,
        Action.READ_PRECEDENT,
        Action.SEARCH_PRECEDENT,
        Action.READ_CONTRACT,
        Action.READ_ANALYSIS,
        Action.REVIEW_DOCUMENT,
        Action.VIEW_DASHBOARD,
        # Validation actions pass the global matrix for review-team roles; the
        # scoped-assignment layer still gates the concrete resource.
        Action.VALIDATE_FINDING,
        Action.DECIDE_REDLINE,
        Action.SUBMIT_FEEDBACK,
    }
)

ROLE_ACTION_MATRIX: dict[UserRole, frozenset[Action]] = {
    UserRole.LEGAL_REVIEWER: _LEGAL_FINANCE_TAX_COMMON
    | frozenset(
        {
            Action.UPLOAD_CONTRACT,
            Action.DELETE_CONTRACT,
            Action.COMPARE_CONTRACTS,
            Action.WRITE_PRECEDENT,
            Action.WRITE_APPROVED_DOCUMENT,
            Action.EXPORT_AUDIT_REPORT,
        }
    ),
    UserRole.FINANCE_REVIEWER: _LEGAL_FINANCE_TAX_COMMON,
    UserRole.TAX_REVIEWER: _LEGAL_FINANCE_TAX_COMMON,
    # Legal Officer — knowledge ingestion/curation + full review visibility.
    UserRole.LEGAL_OFFICER: frozenset(
        {
            Action.SEARCH_REPOSITORY,
            Action.READ_PRECEDENT,
            Action.SEARCH_PRECEDENT,
            Action.WRITE_PRECEDENT,
            Action.READ_CONTRACT,
            Action.UPLOAD_CONTRACT,
            Action.DELETE_CONTRACT,
            Action.READ_ANALYSIS,
            Action.COMPARE_CONTRACTS,
            Action.WRITE_APPROVED_DOCUMENT,
            Action.MANAGE_TAXONOMY,
            Action.REVIEW_DOCUMENT,
            Action.VIEW_DASHBOARD,
            Action.EXPORT_AUDIT_REPORT,
            # Validates every clause domain (domain check in the workflow).
            Action.VALIDATE_FINDING,
            Action.DECIDE_REDLINE,
            Action.SUBMIT_FEEDBACK,
        }
    ),
    # Legal Counsel — senior legal reviewer; curates approved patterns/precedents.
    UserRole.LEGAL_COUNSEL: frozenset(
        {
            Action.SEARCH_REPOSITORY,
            Action.READ_PRECEDENT,
            Action.SEARCH_PRECEDENT,
            Action.WRITE_PRECEDENT,
            Action.READ_CONTRACT,
            Action.UPLOAD_CONTRACT,
            Action.DELETE_CONTRACT,
            Action.READ_ANALYSIS,
            Action.COMPARE_CONTRACTS,
            Action.WRITE_APPROVED_DOCUMENT,
            Action.MANAGE_TAXONOMY,
            Action.REVIEW_DOCUMENT,
            Action.VIEW_DASHBOARD,
            Action.EXPORT_AUDIT_REPORT,
            # Validates every clause domain (domain check in the workflow).
            Action.VALIDATE_FINDING,
            Action.DECIDE_REDLINE,
            Action.SUBMIT_FEEDBACK,
        }
    ),
    # Business/Procurement — may upload/read contracts they work on and search
    # the repository, but cannot curate knowledge or validate findings.
    UserRole.BUSINESS_PROCUREMENT: frozenset(
        {
            Action.SEARCH_REPOSITORY,
            Action.READ_CONTRACT,
            Action.UPLOAD_CONTRACT,
            Action.READ_ANALYSIS,
            Action.VIEW_DASHBOARD,
        }
    ),
}


@dataclass(frozen=True, slots=True)
class AuthenticatedUser:
    """An authenticated principal used for authorization decisions.

    DB-free value object mirroring the User & Role data model
    (``{auth_identity, roles, assignments}``). ``assignments`` is the set of
    resource references (``contract_document:<id>`` / ``finding:<id>``) the User
    is scoped-assigned to, used to gate the multi-team validation actions
    (Kebutuhan 18.1, 18.7).
    """

    auth_identity: str
    roles: frozenset[UserRole] = field(default_factory=frozenset)
    assignments: frozenset[str] = field(default_factory=frozenset)
    user_id: str | None = None

    def has_role(self, role: UserRole) -> bool:
        return role in self.roles

    def permitted_actions(self) -> frozenset[Action]:
        """Union of actions granted by any role the User holds."""
        granted: frozenset[Action] = frozenset()
        for role in self.roles:
            granted |= ROLE_ACTION_MATRIX.get(role, frozenset())
        return granted


@dataclass(frozen=True, slots=True)
class Resource:
    """The target of an :class:`Action`.

    ``ref`` is the concrete resource reference (e.g. ``contract_document:<id>``
    or ``finding:<id>``) when the action targets a specific record; it is used
    only for scoped-assignment checks and is never echoed into a deny reason.
    """

    type: ResourceType
    ref: str | None = None


@dataclass(frozen=True, slots=True)
class Decision:
    """Outcome of :func:`authorize`: ``allow`` plus a content-free ``reason``."""

    allow: bool
    reason: str

    def __bool__(self) -> bool:  # convenience: ``if authorize(...):``
        return self.allow


#: Assignment ref that scopes a review-team User to *every* resource. Useful for
#: an administrator (or the development auth seed) who validates across the whole
#: corpus. A type-scoped wildcard (e.g. ``"finding:*"``) covers only one type.
WILDCARD_ASSIGNMENT = "*"


def _user_has_scoped_assignment(user: AuthenticatedUser, resource: Resource) -> bool:
    """True iff a review-team role of the User is assigned to ``resource``.

    The User must hold at least one Legal/Finance/Tax role (Kebutuhan 18.1) and
    be assigned to the resource via one of:

    - the resource's concrete ref (e.g. ``finding:<id>``) in ``assignments``;
    - a type-scoped wildcard for the resource type (e.g. ``finding:*``); or
    - the global wildcard :data:`WILDCARD_ASSIGNMENT` (``"*"``).

    If the resource carries no concrete ref there is nothing to scope to, so the
    scoped action cannot be authorized against an unspecified resource.
    """
    if resource.ref is None:
        return False
    if not (user.roles & VALIDATOR_ROLES):
        return False
    if WILDCARD_ASSIGNMENT in user.assignments:
        return True
    type_wildcard = f"{resource.type.value}:*"
    if type_wildcard in user.assignments:
        return True
    return resource.ref in user.assignments


def authorize(
    user: AuthenticatedUser | None,
    action: Action,
    resource: Resource,
) -> Decision:
    """Decide whether ``user`` may perform ``action`` on ``resource``.

    Returns a :class:`Decision`:

    - ``user is None`` (unauthenticated) → deny with
      :data:`REASON_AUTH_REQUIRED` (Kebutuhan 6.7, 7.6, 21.5).
    - authenticated but no held role grants ``action`` → deny with
      :data:`REASON_INSUFFICIENT_AUTHORIZATION` (Kebutuhan 4.3, 18.7).
    - a scoped validation action without a matching per-resource assignment →
      deny with :data:`REASON_INSUFFICIENT_AUTHORIZATION` (Kebutuhan 18.1,
      18.7).
    - otherwise → allow.

    The returned ``reason`` is always one of the fixed, content-free strings;
    resource content is never included (Kebutuhan 6.7, 7.6, 18.7, 21.5).
    """
    if user is None:
        return Decision(allow=False, reason=REASON_AUTH_REQUIRED)

    if action not in user.permitted_actions():
        return Decision(allow=False, reason=REASON_INSUFFICIENT_AUTHORIZATION)

    if action in _SCOPED_ACTIONS and not _user_has_scoped_assignment(user, resource):
        return Decision(allow=False, reason=REASON_INSUFFICIENT_AUTHORIZATION)

    return Decision(allow=True, reason=REASON_ALLOWED)
