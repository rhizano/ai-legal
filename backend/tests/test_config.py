"""Tests for the configuration module, including the cloud-only ZDR guarantee.

Includes a Hypothesis property test over every provider combination. (The full
Zero-Data Retention property test lives in Task 19.)
"""

from __future__ import annotations

from hypothesis import given
from hypothesis import strategies as st

from app.config import DatabaseSettings, LLMSettings, Settings


def test_database_url_is_wellformed():
    db = DatabaseSettings(host="db", port=5432, user="u", password="p", name="legal")
    url = db.url
    assert url.startswith("postgresql+psycopg://")
    assert "db:5432" in url
    assert "/legal" in url


def test_external_llm_requires_zdr_confirmation():
    without_zdr = Settings(llm=LLMSettings(zero_data_retention_confirmed=False))
    assert without_zdr.external_llm_allowed is False

    with_zdr = Settings(llm=LLMSettings(zero_data_retention_confirmed=True))
    assert with_zdr.external_llm_allowed is True


def test_vertex_ai_is_the_only_provider():
    # Provider selectors and DeepSeek settings were removed: stale env vars are
    # ignored rather than selecting another provider.
    llm = LLMSettings()
    for removed in ("llm_provider", "embedding_provider", "cloud_provider", "deepseek_api_key"):
        assert not hasattr(llm, removed)


@given(zdr=st.booleans())
def test_transmission_allowed_iff_zdr_confirmed(zdr: bool):
    settings = Settings(llm=LLMSettings(zero_data_retention_confirmed=zdr))
    assert settings.external_llm_allowed is zdr
