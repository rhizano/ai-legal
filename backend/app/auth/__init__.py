"""Auth & RBAC component (Kebutuhan 4, 6, 7, 18, 21).

This package implements the design's *Auth & RBAC* component:

- :mod:`app.auth.authorization` — the pure, testable
  ``authorize(user, action, resource) -> Decision{allow|deny, reason}`` plus the
  :class:`Action`, :class:`Resource`, :class:`Decision` and
  :class:`AuthenticatedUser` types and the role→action permission matrix.
- :mod:`app.auth.dependencies` — the FastAPI authentication/authorization
  dependencies (``get_current_user``, ``require_authorization``,
  ``require_roles``) and the pluggable :class:`AuthBackend` abstraction so the
  simple MVP bearer-token scheme can later be swapped for SSO without touching
  domain routers.

Rejections never reveal resource content: an unauthenticated request yields
"autentikasi diperlukan" (HTTP 401) and an authenticated-but-unauthorized
request yields "otorisasi tidak mencukupi" (HTTP 403) (Kebutuhan 6.7, 7.6,
18.7, 21.4, 21.5).
"""

from __future__ import annotations

from app.auth.authorization import (
    WILDCARD_ASSIGNMENT,
    Action,
    AuthenticatedUser,
    Decision,
    Resource,
    ResourceType,
    authorize,
)
from app.auth.dependencies import (
    AUTH_REQUIRED_MESSAGE,
    INSUFFICIENT_AUTHORIZATION_MESSAGE,
    AuthBackend,
    StaticTokenAuthBackend,
    get_auth_backend,
    get_current_user,
    require_authorization,
    require_roles,
    set_auth_backend,
)

__all__ = [
    "AUTH_REQUIRED_MESSAGE",
    "INSUFFICIENT_AUTHORIZATION_MESSAGE",
    "Action",
    "AuthBackend",
    "AuthenticatedUser",
    "Decision",
    "Resource",
    "ResourceType",
    "WILDCARD_ASSIGNMENT",
    "StaticTokenAuthBackend",
    "authorize",
    "get_auth_backend",
    "get_current_user",
    "require_authorization",
    "require_roles",
    "set_auth_backend",
]
