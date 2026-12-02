"""Shared pytest fixtures."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.config import (
    DatabaseSettings,
    LLMSettings,
    Settings,
    get_settings,
)
from app.main import create_app


@pytest.fixture(autouse=True)
def _isolate_env_file(monkeypatch: pytest.MonkeyPatch):
    """Make the test suite ignore the developer's backend/.env file.

    Settings sub-models read ``.env`` at runtime; tests must be deterministic
    regardless of any local .env, so disable env-file loading for every
    Settings class during tests. Tests that need specific values pass them
    explicitly (e.g. ``Settings(environment=...)`` /
    ``LLMSettings(cloud_project=...)``).
    """
    for cls in (Settings, DatabaseSettings, LLMSettings):
        patched = dict(cls.model_config)
        patched["env_file"] = None
        monkeypatch.setattr(cls, "model_config", patched)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture(autouse=True)
def usage_records():
    """Capture LLM token usage in memory instead of writing to the database.

    Connectors meter every successful call; tests must never write to a real
    database, so the recorder is swapped for a list the test can inspect.
    """
    from app.services import token_usage

    records: list = []
    previous = token_usage.set_usage_recorder(records.append)
    yield records
    token_usage.set_usage_recorder(previous)


@pytest.fixture
def client() -> TestClient:
    """FastAPI test client backed by a freshly created app instance."""
    return TestClient(create_app())
