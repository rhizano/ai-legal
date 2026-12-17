"""Seeding the Legal_Knowledge_API config from .env into an empty database.

``seed_config_if_empty`` must write only when no config row exists, so a key saved
on the Configuration page is never overwritten by ``.env`` at startup.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

import app.services.legal_knowledge_api as lka
from app.services.legal_knowledge_api import (
    LegalKnowledgeApiConfigInput,
    seed_config_if_empty,
)


class _FakeSession:
    """Session whose config query returns ``row`` (None means an empty table)."""

    def __init__(self, row: object | None) -> None:
        self._row = row

    def query(self, *_args: object) -> SimpleNamespace:
        return SimpleNamespace(first=lambda: self._row)


def _config() -> LegalKnowledgeApiConfigInput:
    return LegalKnowledgeApiConfigInput(
        endpoint="https://mcp.aturan.org/mcp",
        api_key="test-key-from-env",
    )


def test_seed_saves_config_when_table_is_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    saved: list[LegalKnowledgeApiConfigInput] = []
    monkeypatch.setattr(lka, "save_config", lambda _s, *, config, **_kw: saved.append(config))

    seeded = seed_config_if_empty(_FakeSession(None), config=_config())

    assert seeded is True
    assert saved == [_config()]


def test_seed_keeps_existing_config(monkeypatch: pytest.MonkeyPatch) -> None:
    saved: list[LegalKnowledgeApiConfigInput] = []
    monkeypatch.setattr(lka, "save_config", lambda _s, *, config, **_kw: saved.append(config))

    seeded = seed_config_if_empty(_FakeSession(object()), config=_config())

    assert seeded is False
    assert saved == []
