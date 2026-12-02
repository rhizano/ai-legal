"""Tests for the development-only auth seed (app.auth.dev_seed)."""

from __future__ import annotations

import pytest

from app.auth.dependencies import (
    StaticTokenAuthBackend,
    get_auth_backend,
    set_auth_backend,
)
from app.auth.dev_seed import seed_dev_auth
from app.config import Environment, Settings
from app.models.enums import UserRole


@pytest.fixture(autouse=True)
def _restore_backend():
    """Snapshot and restore the process-global auth backend around each test."""
    original = get_auth_backend()
    try:
        yield
    finally:
        set_auth_backend(original)


def test_seed_installs_tokens_in_development() -> None:
    set_auth_backend(StaticTokenAuthBackend())  # start empty
    settings = Settings(environment=Environment.DEVELOPMENT)

    installed = seed_dev_auth(settings)

    assert installed is True
    backend = get_auth_backend()
    compliance = backend.authenticate(settings.dev_token_compliance)
    counsel = backend.authenticate(settings.dev_token_legal_counsel)
    legal = backend.authenticate(settings.dev_token_legal)

    assert compliance is not None
    assert UserRole.LEGAL_OFFICER in compliance.roles
    assert counsel is not None
    assert UserRole.LEGAL_COUNSEL in counsel.roles
    assert legal is not None
    assert UserRole.LEGAL_REVIEWER in legal.roles


def test_seed_has_one_single_role_token_per_role() -> None:
    from app.auth.authorization import VALIDATOR_ROLES, WILDCARD_ASSIGNMENT
    from app.auth.dev_seed import dev_role_profiles

    set_auth_backend(StaticTokenAuthBackend())
    settings = Settings(environment=Environment.DEVELOPMENT)
    seed_dev_auth(settings)
    profiles = dev_role_profiles(settings)

    assert {p.role for p in profiles} == set(UserRole)
    assert len({p.token for p in profiles}) == len(profiles)
    for p in profiles:
        user = get_auth_backend().authenticate(p.token)
        assert user is not None and user.roles == frozenset({p.role})
        assert (WILDCARD_ASSIGNMENT in user.assignments) == (p.role in VALIDATOR_ROLES)


def test_seed_is_noop_outside_development() -> None:
    empty = StaticTokenAuthBackend()
    set_auth_backend(empty)
    settings = Settings(environment=Environment.PRODUCTION)

    installed = seed_dev_auth(settings)

    assert installed is False
    # Backend unchanged: no token resolves.
    assert get_auth_backend() is empty
    assert get_auth_backend().authenticate(settings.dev_token_compliance) is None


def test_seed_unknown_token_returns_none() -> None:
    set_auth_backend(StaticTokenAuthBackend())
    seed_dev_auth(Settings(environment=Environment.DEVELOPMENT))
    assert get_auth_backend().authenticate("not-a-real-token") is None
