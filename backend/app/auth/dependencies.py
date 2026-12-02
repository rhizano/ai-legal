"""FastAPI authentication & authorization dependencies.

This module is the HTTP wiring around the pure :mod:`app.auth.authorization`
core. It provides:

- :class:`AuthBackend` — a pluggable interface that resolves an inbound request
  credential to an :class:`~app.auth.authorization.AuthenticatedUser`. The MVP
  ships :class:`StaticTokenAuthBackend` (a simple in-memory bearer-token map) so
  the system is usable without an identity provider; a real SSO backend can be
  swapped in later via :func:`set_auth_backend` without changing any router.
- :func:`get_current_user` — a FastAPI dependency returning the authenticated
  User or rejecting with **401 "autentikasi diperlukan"** (Kebutuhan 21.5, 6.7,
  7.6). It never reveals resource content.
- :func:`require_authorization` / :func:`require_roles` — dependency factories a
  domain router attaches to an endpoint. Unauthenticated → **401**;
  authenticated-but-unauthorized → **403 "otorisasi tidak mencukupi"**
  (Kebutuhan 4.3, 18.7, 21.4). Neither reveals resource content.

Design intent: domain routers (added in later tasks) attach
``Depends(require_authorization(Action.X))`` — nothing here constructs real
endpoints; it is the reusable authorization middleware the design calls for
("Middleware otorisasi yang membungkus seluruh endpoint domain").
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable, Iterable

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.security.utils import get_authorization_scheme_param

from app.auth.authorization import (
    REASON_AUTH_REQUIRED,
    REASON_INSUFFICIENT_AUTHORIZATION,
    Action,
    AuthenticatedUser,
    Resource,
    ResourceType,
    authorize,
)
from app.models.enums import UserRole

# Public, content-free rejection messages (Kebutuhan 6.7, 7.6, 18.7, 21.5).
AUTH_REQUIRED_MESSAGE = REASON_AUTH_REQUIRED
INSUFFICIENT_AUTHORIZATION_MESSAGE = REASON_INSUFFICIENT_AUTHORIZATION


class AuthBackend(ABC):
    """Resolves a request credential to an :class:`AuthenticatedUser`.

    The abstraction exists so the MVP bearer-token scheme can be replaced by an
    SSO / OIDC backend later without touching domain routers or the
    authorization core. Implementations return ``None`` when the credential is
    missing or invalid; they MUST NOT raise for ordinary "not authenticated"
    — the dependency layer maps ``None`` to a 401.
    """

    @abstractmethod
    def authenticate(self, credential: str | None) -> AuthenticatedUser | None:
        """Return the authenticated User for ``credential`` or ``None``."""
        raise NotImplementedError


class StaticTokenAuthBackend(AuthBackend):
    """A trivial bearer-token backend for the MVP / tests.

    Maps opaque bearer tokens to pre-registered :class:`AuthenticatedUser`
    principals. Not for production use — it is a stand-in that satisfies the
    :class:`AuthBackend` contract so the rest of the system (and SSO migration)
    can be built and tested against a stable interface.
    """

    def __init__(
        self, tokens: dict[str, AuthenticatedUser] | None = None
    ) -> None:
        self._tokens: dict[str, AuthenticatedUser] = dict(tokens or {})

    def register(self, token: str, user: AuthenticatedUser) -> None:
        """Register (or replace) the principal for ``token``."""
        self._tokens[token] = user

    def authenticate(self, credential: str | None) -> AuthenticatedUser | None:
        if not credential:
            return None
        return self._tokens.get(credential)


# Process-wide backend. Defaults to an empty static backend so the dependency is
# importable without configuration; callers/tests register tokens or install a
# different backend via ``set_auth_backend``.
_auth_backend: AuthBackend = StaticTokenAuthBackend()


def set_auth_backend(backend: AuthBackend) -> None:
    """Install the process-wide :class:`AuthBackend` (e.g. swap in SSO)."""
    global _auth_backend
    _auth_backend = backend


def get_auth_backend() -> AuthBackend:
    """Return the active :class:`AuthBackend` (FastAPI-overridable dependency)."""
    return _auth_backend


# ``auto_error=False`` so a missing/malformed header yields our own content-free
# 401 instead of FastAPI's default — and so the extracted token (if any) is
# handed to the pluggable backend uniformly.
_bearer_scheme = HTTPBearer(auto_error=False)


def _extract_bearer_token(
    request: Request,
    creds: HTTPAuthorizationCredentials | None,
) -> str | None:
    """Return the bearer token from the request, or ``None`` if absent/malformed."""
    if creds is not None and creds.scheme.lower() == "bearer":
        return creds.credentials
    # Fallback: parse the raw header (covers backends that supply it directly).
    header = request.headers.get("Authorization")
    if header:
        scheme, param = get_authorization_scheme_param(header)
        if scheme.lower() == "bearer" and param:
            return param
    return None


def _unauthenticated() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=AUTH_REQUIRED_MESSAGE,
        headers={"WWW-Authenticate": "Bearer"},
    )


def _forbidden() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail=INSUFFICIENT_AUTHORIZATION_MESSAGE,
    )


def get_current_user(
    request: Request,
    creds: HTTPAuthorizationCredentials | None = Depends(_bearer_scheme),
    backend: AuthBackend = Depends(get_auth_backend),
) -> AuthenticatedUser:
    """FastAPI dependency: the authenticated User, or reject with 401.

    Resolves the inbound bearer credential via the active :class:`AuthBackend`.
    On a missing/invalid credential it raises **401 "autentikasi diperlukan"**
    without revealing any resource content (Kebutuhan 21.5, 6.7, 7.6).
    """
    token = _extract_bearer_token(request, creds)
    user = backend.authenticate(token)
    if user is None:
        raise _unauthenticated()
    return user


def _resource_ref_from_path(
    request: Request, resource_type: ResourceType
) -> str | None:
    """Best-effort concrete resource ref from path params for scoped checks.

    Looks for a conventional id path parameter and composes
    ``"<resource_type>:<id>"``. Returns ``None`` when no id is present (the
    authorization core then treats the action as unscoped-resource).
    """
    params = request.path_params
    for key in ("id", f"{resource_type.value}_id", "finding_id", "contract_id"):
        value = params.get(key)
        if value is not None:
            return f"{resource_type.value}:{value}"
    return None


def require_authorization(
    action: Action,
    resource_type: ResourceType | None = None,
) -> Callable[..., AuthenticatedUser]:
    """Build a dependency enforcing ``action`` (optionally on ``resource_type``).

    Attach to a domain endpoint as
    ``user = Depends(require_authorization(Action.READ_CONTRACT, ResourceType.CONTRACT_DOCUMENT))``.

    Behaviour (Kebutuhan 4.3, 18.7, 21.4, 21.5):

    - not authenticated → **401 "autentikasi diperlukan"**;
    - authenticated but the authorization decision denies → **403 "otorisasi
      tidak mencukupi"**;
    - otherwise returns the authenticated User for the handler to use.

    For scoped validation actions a concrete resource reference is derived from
    the request path params so per-resource assignment is enforced
    (Kebutuhan 18.1). Rejections never include resource content.
    """
    effective_type = resource_type or ResourceType.CONTRACT_DOCUMENT

    def dependency(
        request: Request,
        user: AuthenticatedUser = Depends(get_current_user),
    ) -> AuthenticatedUser:
        resource = Resource(
            type=effective_type,
            ref=_resource_ref_from_path(request, effective_type),
        )
        decision = authorize(user, action, resource)
        if not decision.allow:
            # ``get_current_user`` already guaranteed authentication, so any
            # deny here is an authorization (403) failure.
            raise _forbidden()
        return user

    return dependency


def require_roles(
    *roles: UserRole,
    require_all: bool = False,
) -> Callable[..., AuthenticatedUser]:
    """Build a dependency requiring the User to hold the given role(s).

    A coarser alternative to :func:`require_authorization` for endpoints gated
    purely by role membership. ``require_all=False`` (default) allows the User
    if they hold *any* of ``roles``; ``require_all=True`` requires *all*.

    - not authenticated → **401 "autentikasi diperlukan"**;
    - authenticated but lacking the required role(s) → **403 "otorisasi tidak
      mencukupi"**.
    """
    required = frozenset(roles)

    def dependency(
        user: AuthenticatedUser = Depends(get_current_user),
    ) -> AuthenticatedUser:
        held = user.roles & required
        ok = held == required if require_all else bool(held)
        if not ok:
            raise _forbidden()
        return user

    return dependency


def build_authenticated_user(
    *,
    auth_identity: str,
    roles: Iterable[UserRole] = (),
    assignments: Iterable[str] = (),
    user_id: str | None = None,
) -> AuthenticatedUser:
    """Convenience constructor for an :class:`AuthenticatedUser`.

    Mostly used by auth backends (and tests) to assemble a principal from role
    strings/refs without repeating the frozenset conversions.
    """
    return AuthenticatedUser(
        auth_identity=auth_identity,
        roles=frozenset(roles),
        assignments=frozenset(assignments),
        user_id=user_id,
    )
