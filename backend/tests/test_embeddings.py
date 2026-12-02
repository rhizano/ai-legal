"""Tests for the embedding provider abstraction (Task 6.2).

Covers ``app.services.embeddings``: the deterministic/offline provider used by
tests, the deployment-mode selection in ``get_embedding_provider``, and the
network-backed providers' refuse-to-run-offline contract.

Environment note
----------------
These tests never touch the network: the on-cloud / on-prem providers are only
exercised to assert that their ``embed`` raises offline, and the deterministic
provider is pure-Python.
"""

from __future__ import annotations

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from app.config import LLMSettings, Settings
from app.services.embeddings import (
    DeterministicEmbeddingProvider,
    EmbeddingError,
    VertexAIEmbeddingProvider,
    get_embedding_provider,
)

# ---------------------------------------------------------------------------
# DeterministicEmbeddingProvider
# ---------------------------------------------------------------------------


def test_deterministic_provider_returns_configured_dimension() -> None:
    provider = DeterministicEmbeddingProvider(dim=768)
    [vector] = provider.embed(["Pasal 1 ayat (1) ketentuan umum"])
    assert provider.dim == 768
    assert len(vector) == 768
    assert all(isinstance(component, float) for component in vector)


def test_deterministic_provider_is_deterministic_and_order_preserving() -> None:
    provider = DeterministicEmbeddingProvider(dim=32)
    texts = ["klausa pertama", "klausa kedua", "klausa pertama"]
    first = provider.embed(texts)
    second = provider.embed(texts)

    assert first == second  # deterministic
    assert len(first) == len(texts)  # one vector per input, in order
    # Same text → same vector; different text → (almost always) different.
    assert first[0] == first[2]
    assert first[0] != first[1]


def test_deterministic_provider_vectors_are_unit_norm() -> None:
    provider = DeterministicEmbeddingProvider(dim=64)
    [vector] = provider.embed(["beberapa teks hukum"])
    norm = sum(component * component for component in vector) ** 0.5
    assert norm == pytest.approx(1.0, abs=1e-9)


def test_deterministic_provider_rejects_empty_text() -> None:
    provider = DeterministicEmbeddingProvider(dim=16)
    with pytest.raises(EmbeddingError):
        provider.embed([""])
    with pytest.raises(EmbeddingError):
        provider.embed(["   "])


def test_deterministic_provider_rejects_nonpositive_dimension() -> None:
    with pytest.raises(ValueError):
        DeterministicEmbeddingProvider(dim=0)


@settings(max_examples=100)
@given(
    text=st.text(min_size=1).filter(lambda s: s.strip() != ""),
    dim=st.integers(min_value=1, max_value=128),
)
def test_deterministic_provider_always_returns_requested_dimension(
    text: str, dim: int
) -> None:
    # Feature: legal-document-review — embedding dimensionality is stable.
    provider = DeterministicEmbeddingProvider(dim=dim)
    [vector] = provider.embed([text])
    assert len(vector) == dim


# ---------------------------------------------------------------------------
# Provider selection (EMBEDDING_PROVIDER)
# ---------------------------------------------------------------------------


def test_embedding_provider_defaults_to_vertex() -> None:
    settings_obj = Settings()
    provider = get_embedding_provider(settings_obj)
    assert isinstance(provider, VertexAIEmbeddingProvider)
    assert provider.dim == settings_obj.llm.embedding_dim



def test_unconfigured_vertex_provider_fails_without_network() -> None:
    # No GCP project configured -> fails before any request is built.
    settings_obj = Settings(llm=LLMSettings(cloud_project=None, zero_data_retention_confirmed=True))
    with pytest.raises(EmbeddingError):
        VertexAIEmbeddingProvider(settings_obj).embed(["teks"])


def test_vertex_provider_blocked_without_zdr() -> None:
    from app.services.llm_connector import ZDRTransmissionBlockedError

    settings_obj = Settings(llm=LLMSettings(cloud_project="p", zero_data_retention_confirmed=False))
    with pytest.raises(ZDRTransmissionBlockedError):
        VertexAIEmbeddingProvider(settings_obj).embed(["teks"])

