"""Tests for the Vertex AI connector (app.services.vertex_connector).

Offline: a fake VertexTransport returns canned responses and a fake token
provider replaces google-auth, so no network or credentials are needed. ZDR
gating is exercised via a real LLMConnector + Settings.
"""

from __future__ import annotations

import json
import uuid

import pytest

from app.config import LLMSettings, Settings
from app.models.enums import IndexSourceType
from app.services.embeddings import EmbeddingError
from app.services.llm_connector import LLMConnector, ZDRTransmissionBlockedError
from app.services.reranking import RankedCandidate
from app.services.retrieval import Candidate
from app.services.risk_classification import RiskClassificationError
from app.services.vertex_connector import VertexAIClient, VertexError, generation_usage


def _ranked(text: str = "Pasal berbunyi ...", pasal: str = "Pasal 5") -> RankedCandidate:
    c = Candidate(
        chunk_id=uuid.uuid4(),
        source_type=IndexSourceType.REGULATION_DOCUMENT,
        source_id=uuid.uuid4(),
        pasal=pasal,
        ayat="(1)",
        text=text,
        dense_score=0.0,
        sparse_score=0.0,
        combined_score=0.5,
    )
    return RankedCandidate(candidate=c, rerank_score=1.0)


class FakeTransport:
    """Records requests and returns programmed responses (or raises them)."""

    def __init__(self, *responses) -> None:
        self.responses = list(responses)
        self.calls: list[dict] = []

    def post_json(self, url, payload, headers, *, timeout):
        self.calls.append(
            {"url": url, "payload": payload, "headers": dict(headers), "timeout": timeout}
        )
        item = self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
        if isinstance(item, Exception):
            raise item
        return item


_TOKEN = "ya29.FAKE-ACCESS-TOKEN"


def _settings(
    *, zdr: bool = True, project: str | None = "test-project", location: str = "global"
) -> Settings:
    return Settings(
        llm=LLMSettings(
            cloud_project=project,
            cloud_location=location,
            cloud_model="gemini-test",
            cloud_embedding_model="embed-test",
            embedding_dim=3,
            zero_data_retention_confirmed=zdr,
        )
    )


def _client(settings: Settings, transport: FakeTransport, **kw) -> VertexAIClient:
    return VertexAIClient(settings, transport=transport, token_provider=lambda: _TOKEN, **kw)


def _gen_response(obj: dict, usage: dict | None = None) -> dict:
    out = {"candidates": [{"content": {"parts": [{"text": json.dumps(obj)}]}}]}
    if usage is not None:
        out["usageMetadata"] = usage
    return out


def _embed_response(*vectors, tokens: int = 4) -> dict:
    return {
        "predictions": [
            {"embeddings": {"values": list(v), "statistics": {"token_count": tokens}}}
            for v in vectors
        ]
    }


# ===========================================================================
# endpoint + auth
# ===========================================================================


def test_global_location_uses_global_host():
    transport = FakeTransport(_gen_response({"conflicts_mandatory": False}))
    _client(_settings(), transport).judge("Klausa", [_ranked()])
    url = transport.calls[0]["url"]
    assert url == (
        "https://aiplatform.googleapis.com/v1/projects/test-project/locations/global"
        "/publishers/google/models/gemini-test:generateContent"
    )


def test_regional_location_uses_regional_host():
    transport = FakeTransport(_gen_response({"conflicts_mandatory": False}))
    _client(_settings(location="us-central1"), transport).judge("Klausa", [_ranked()])
    assert transport.calls[0]["url"].startswith(
        "https://us-central1-aiplatform.googleapis.com/v1/projects/test-project/"
        "locations/us-central1/"
    )


def test_token_sent_as_bearer_header_never_in_payload():
    transport = FakeTransport(_gen_response({"conflicts_mandatory": False}))
    _client(_settings(), transport).judge("Klausa", [_ranked()])
    call = transport.calls[0]
    assert call["headers"]["Authorization"] == f"Bearer {_TOKEN}"
    assert _TOKEN not in json.dumps(call["payload"])


def test_missing_project_raises():
    transport = FakeTransport(_gen_response({"conflicts_mandatory": False}))
    client = _client(_settings(project=None), transport)
    with pytest.raises(RiskClassificationError):
        client.judge("Klausa", [_ranked()])
    assert transport.calls == []


# ===========================================================================
# judge
# ===========================================================================


def test_judge_parses_conflict_with_provision():
    transport = FakeTransport(
        _gen_response(
            {
                "conflicts_mandatory": True,
                "conflicting_provision": {
                    "jenis_peraturan": "UU",
                    "nomor": "13",
                    "tahun": 2003,
                    "pasal": "Pasal 79",
                    "ayat": "(2)",
                },
                "ambiguous_or_nonstandard": False,
                "rationale": "melanggar cuti",
            }
        )
    )
    judgment = _client(_settings(), transport).judge("Klausa cuti", [_ranked()])
    assert judgment.conflicts_mandatory is True
    assert judgment.conflicting_provision is not None
    assert judgment.conflicting_provision.pasal == "Pasal 79"
    assert judgment.rationale == "melanggar cuti"


def test_judge_conflict_without_provision_is_downgraded():
    # Model claims a conflict but gives no usable provision -> flag cleared so no
    # un-grounded Red_Flag provision can propagate.
    transport = FakeTransport(
        _gen_response(
            {"conflicts_mandatory": True, "conflicting_provision": None,
             "ambiguous_or_nonstandard": True, "rationale": "x"}
        )
    )
    judgment = _client(_settings(), transport).judge("Klausa", [_ranked()])
    assert judgment.conflicts_mandatory is False
    assert judgment.conflicting_provision is None
    assert judgment.ambiguous_or_nonstandard is True


def test_judge_empty_clause_raises():
    with pytest.raises(RiskClassificationError):
        _client(_settings(), FakeTransport({})).judge("   ", [_ranked()])


def test_judge_invalid_json_raises():
    transport = FakeTransport({"candidates": [{"content": {"parts": [{"text": "not json"}]}}]})
    with pytest.raises(RiskClassificationError):
        _client(_settings(), transport).judge("Klausa", [_ranked()])


def test_judge_http_error_is_risk_classification_error():
    transport = FakeTransport(VertexError("Vertex AI HTTP 404: not found", status=404))
    with pytest.raises(RiskClassificationError):
        _client(_settings(), transport).judge("Klausa", [_ranked()])
    assert len(transport.calls) == 1  # 404 is not retried


def test_judge_blocked_when_zdr_unconfirmed():
    settings = _settings(zdr=False)
    transport = FakeTransport(_gen_response({"conflicts_mandatory": False}))
    client = _client(settings, transport, connector=LLMConnector(settings))
    with pytest.raises(ZDRTransmissionBlockedError):
        client.judge("Klausa", [_ranked()])
    assert transport.calls == []  # never transmitted


def test_transient_error_is_retried(monkeypatch):
    monkeypatch.setattr("app.services.vertex_connector.time.sleep", lambda _s: None)
    transport = FakeTransport(
        VertexError("Vertex AI HTTP 429: quota", status=429),
        _gen_response({"conflicts_mandatory": False}),
    )
    judgment = _client(_settings(), transport).judge("Klausa", [_ranked()])
    assert judgment.conflicts_mandatory is False
    assert len(transport.calls) == 2


# ===========================================================================
# complete
# ===========================================================================


def test_complete_sends_system_instruction_and_returns_text():
    transport = FakeTransport(_gen_response({"proposed_text": "baru"}))
    text = _client(_settings(), transport).complete(
        "SYSTEM", "USER", operation="amend", zdr_payload="klausa"
    )
    assert json.loads(text) == {"proposed_text": "baru"}
    payload = transport.calls[0]["payload"]
    assert payload["systemInstruction"]["parts"][0]["text"] == "SYSTEM"
    assert payload["contents"][0]["parts"][0]["text"] == "USER"


# ===========================================================================
# usage
# ===========================================================================


def test_generation_usage_counts_thinking_as_output():
    response = _gen_response(
        {}, usage={"promptTokenCount": 100, "candidatesTokenCount": 20, "thoughtsTokenCount": 5}
    )
    assert generation_usage(response) == (100, 25)


def test_generation_usage_missing_metadata_is_zero():
    assert generation_usage({"candidates": []}) == (0, 0)


# ===========================================================================
# embed
# ===========================================================================


def test_embed_parses_vectors_and_requests_dimension():
    transport = FakeTransport(_embed_response([0.1, 0.2, 0.3]))
    vectors = _client(_settings(), transport).embed(["teks a"])
    assert vectors == [[0.1, 0.2, 0.3]]
    call = transport.calls[0]
    assert call["url"].endswith("/models/embed-test:predict")
    assert call["payload"]["parameters"]["outputDimensionality"] == 3


def test_embed_multiple_texts_uses_one_batch_call():
    transport = FakeTransport(_embed_response([0.1, 0.2, 0.3], [0.4, 0.5, 0.6]))
    vectors = _client(_settings(), transport).embed(["teks a", "teks b"])
    assert vectors == [[0.1, 0.2, 0.3], [0.4, 0.5, 0.6]]
    assert len(transport.calls) == 1


def test_embed_empty_text_raises():
    with pytest.raises(EmbeddingError):
        _client(_settings(), FakeTransport({})).embed([""])


def test_embed_missing_values_raises():
    transport = FakeTransport({"predictions": [{"embeddings": {}}]})
    with pytest.raises(EmbeddingError):
        _client(_settings(), transport).embed(["teks"])


def test_embed_wrong_dimension_raises():
    transport = FakeTransport(_embed_response([0.1, 0.2]))
    with pytest.raises(EmbeddingError):
        _client(_settings(), transport).embed(["teks"])


def test_embed_blocked_when_zdr_unconfirmed():
    settings = _settings(zdr=False)
    transport = FakeTransport(_embed_response([0.1, 0.2, 0.3]))
    client = _client(settings, transport, connector=LLMConnector(settings))
    with pytest.raises(ZDRTransmissionBlockedError):
        client.embed(["teks"])
    assert transport.calls == []


# ===========================================================================
# thinking mode
# ===========================================================================

from pydantic import ValidationError  # noqa: E402

from app.services.vertex_connector import thinking_config  # noqa: E402


def _thinking_settings(model: str = "gemini-3.1-flash-lite", **kw) -> Settings:
    return Settings(llm=LLMSettings(cloud_model=model, **kw))


@pytest.mark.parametrize(
    ("model", "kw", "expected"),
    [
        # Disabled: explicit off, because model defaults differ.
        ("gemini-3.1-flash-lite", {}, {"thinkingLevel": "MINIMAL"}),
        ("gemini-2.5-flash", {}, {"thinkingBudget": 0}),
        # Enabled with a budget -> budget only.
        ("gemini-3.1-flash-lite", {"cloud_thinking_enabled": True, "cloud_thinking_budget": 2048},
         {"thinkingBudget": 2048}),
        ("gemini-3.1-flash-lite", {"cloud_thinking_enabled": True, "cloud_thinking_budget": -1},
         {"thinkingBudget": -1}),
        # Enabled with a level -> level only (Gemini 3+).
        ("gemini-3.1-flash-lite", {"cloud_thinking_enabled": True, "cloud_thinking_level": "high"},
         {"thinkingLevel": "HIGH"}),
        # Enabled with nothing set -> sensible per-family default.
        ("gemini-3.1-flash-lite", {"cloud_thinking_enabled": True}, {"thinkingLevel": "MEDIUM"}),
        ("gemini-2.5-flash", {"cloud_thinking_enabled": True}, {"thinkingBudget": -1}),
        # Gemini 2.5 does not accept a level -> falls back to dynamic budget.
        ("gemini-2.5-flash", {"cloud_thinking_enabled": True, "cloud_thinking_level": "LOW"},
         {"thinkingBudget": -1}),
    ],
)
def test_thinking_config(model, kw, expected):
    assert thinking_config(_thinking_settings(model, **kw), model) == expected


def test_thinking_config_is_sent_with_judge_and_complete():
    settings = _settings()
    settings.llm.cloud_thinking_enabled = True
    settings.llm.cloud_thinking_budget = 512
    transport = FakeTransport(_gen_response({"conflicts_mandatory": False, "proposed_text": "x"}))
    client = _client(settings, transport)
    client.judge("Klausa", [_ranked()])
    client.complete("S", "U", operation="amend", zdr_payload="k")
    for call in transport.calls:
        gc = call["payload"]["generationConfig"]
        assert gc["thinkingConfig"] == {"thinkingBudget": 512}
        assert gc["responseMimeType"] == "application/json"  # original config kept


def test_thought_parts_are_skipped_when_extracting_text():
    response = {
        "candidates": [{"content": {"parts": [
            {"text": "reasoning...", "thought": True},
            {"text": json.dumps({"conflicts_mandatory": False})},
        ]}}],
        "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 5, "thoughtsTokenCount": 40},
    }
    judgment = _client(_settings(), FakeTransport(response)).judge("Klausa", [_ranked()])
    assert judgment.conflicts_mandatory is False


def test_thinking_tokens_counted_as_output(usage_records):
    response = _gen_response(
        {"conflicts_mandatory": False},
        usage={"promptTokenCount": 100, "candidatesTokenCount": 20, "thoughtsTokenCount": 300},
    )
    _client(_settings(), FakeTransport(response)).judge("Klausa", [_ranked()])
    assert usage_records[0].output_tokens == 320


@pytest.mark.parametrize("budget", [0, -2, 32769])
def test_invalid_thinking_budget_rejected(budget):
    with pytest.raises(ValidationError):
        LLMSettings(cloud_thinking_budget=budget)


def test_budget_and_level_together_rejected():
    with pytest.raises(ValidationError):
        LLMSettings(cloud_thinking_budget=1024, cloud_thinking_level="LOW")


def test_blank_env_values_mean_unset(monkeypatch):
    monkeypatch.setenv("LLM_CLOUD_THINKING_BUDGET", "")
    monkeypatch.setenv("LLM_CLOUD_THINKING_LEVEL", "")
    llm = LLMSettings()
    assert llm.cloud_thinking_budget is None
    assert llm.cloud_thinking_level is None
