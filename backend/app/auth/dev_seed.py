"""Development-only auth seed: one bearer token per role.

The default :class:`~app.auth.dependencies.StaticTokenAuthBackend` ships empty,
so every authenticated endpoint returns 401 until some backend registers a
principal. In the **development** environment only, :func:`seed_dev_auth`
installs a static backend with one token per :class:`UserRole`, so business
users testing the prototype can pick any role in the UI (``GET
/auth/dev-roles``) and try every action that role allows.

This is gated to ``environment == development`` (see
:meth:`app.config.Settings.is_development`) and is a no-op otherwise, so it can
never weaken a staging/production deployment. Token values come from settings
(``APP_DEV_TOKEN_*``) with obvious dev defaults.

Every role that can validate gets the global wildcard assignment, so scoped
validation actions work without pre-assigning each Finding (Kebutuhan 18.1).
The clause-domain rule still applies: Legal / Finance / Tax validate only their
own domain; Legal Officer and Legal Counsel validate every domain.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.auth.authorization import VALIDATOR_ROLES, WILDCARD_ASSIGNMENT
from app.auth.dependencies import (
    StaticTokenAuthBackend,
    build_authenticated_user,
    set_auth_backend,
)
from app.config import Settings, get_settings
from app.models.enums import UserRole


@dataclass(frozen=True, slots=True)
class DevRoleProfile:
    """One selectable development identity."""

    role: UserRole
    token: str
    auth_identity: str
    user_id: str
    description: str
    #: Offered in the UI role picker. Business/Procurement is hidden: every
    #: action it has is also available to Legal Officer. Its token still
    #: works (backend unchanged).
    listed: bool = True


def dev_role_profiles(settings: Settings | None = None) -> list[DevRoleProfile]:
    """The development identities, one per role, in UI display order."""
    s = settings if settings is not None else get_settings()
    # Display order of the UI role picker.
    rows = [
        (UserRole.LEGAL_OFFICER, s.dev_token_compliance, "dev-legal-officer@local", 1,
         "Upload, analisis, review, validasi semua domain, approval, ekspor, konfigurasi"),
        (UserRole.LEGAL_REVIEWER, s.dev_token_legal, "dev-legal-reviewer@local", 2,
         "Legal Reviewer: validasi klausul ber-domain Legal"),
        (UserRole.LEGAL_COUNSEL, s.dev_token_legal_counsel, "dev-counsel@local", 3,
         "Legal Counsel: validasi semua domain, approval, kurasi knowledge"),
        (UserRole.FINANCE_REVIEWER, s.dev_token_finance, "dev-finance-reviewer@local", 4,
         "Finance Reviewer: validasi klausul ber-domain Finance"),
        (UserRole.TAX_REVIEWER, s.dev_token_tax, "dev-tax-reviewer@local", 5,
         "Tax Reviewer: validasi klausul ber-domain Tax"),
        (UserRole.BUSINESS_PROCUREMENT, s.dev_token_procurement, "dev-procurement@local", 6,
         "Bisnis/Pengadaan: upload dan lihat kontrak, tanpa validasi"),
    ]
    return [
        DevRoleProfile(
            role=role,
            token=token,
            auth_identity=identity,
            user_id=f"00000000-0000-0000-0000-{n:012d}",
            description=description,
            listed=role is not UserRole.BUSINESS_PROCUREMENT,
        )
        for role, token, identity, n, description in rows
    ]


def seed_dev_auth(settings: Settings | None = None) -> bool:
    """Install a dev static-token auth backend when in development.

    Returns ``True`` when the seed was installed, ``False`` when skipped
    (non-development environment). Safe to call once at app startup.
    """
    settings = settings if settings is not None else get_settings()
    if not settings.is_development:
        return False

    backend = StaticTokenAuthBackend()
    for profile in dev_role_profiles(settings):
        backend.register(
            profile.token,
            build_authenticated_user(
                auth_identity=profile.auth_identity,
                roles=[profile.role],
                assignments=[WILDCARD_ASSIGNMENT] if profile.role in VALIDATOR_ROLES else [],
                user_id=profile.user_id,
            ),
        )
    set_auth_backend(backend)
    return True


__all__ = ["DevRoleProfile", "dev_role_profiles", "seed_dev_auth"]
