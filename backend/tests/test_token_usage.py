"""Tests for LLM token usage metering and the Dashboard token-usage endpoint.

Offline: the conftest ``usage_records`` fixture captures records in memory, the
connectors use fake transports, and the endpoint uses a fake grouped-rows
fetcher, so no database or network is touched.
"""

from __future__ import annotations

import datetime
import json
import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.dashboard import router as dashboard_router
from app.auth import get_auth_backend
from app.auth.dependencies import StaticTokenAuthBackend, build_authenticated_user
from app.config import LLMSettings, Settings
from app.db import get_db
from app.models.enums import IndexSourceType, UserRole
from app.services import token_usage
from app.services.reranking import RankedCandidate
from app.services.retrieval import Candidate
from app.services.token_usage import ModelUsage, UsageRecord, summarize_token_usage
from app.services.vertex_connector import VertexAIClient, VertexError


def _ranked() -> RankedCandidate:
    c = Candidate(
        chunk_id=uuid.uuid4(),
        source_type=IndexSourceType.REGULATION_DOCUMENT,
        source_id=uuid.uuid4(),
        pasal="Pasal 5",
        ayat=None,
        text="Pasal berbunyi ...",
        dense_score=0.0,
        sparse_score=0.0,
        combined_score=0.5,
    )
    return RankedCandidate(candidate=c, rerank_score=1.0)


class _Transport:
    def __init__(self, response) -> None:
        self.response = response

    def post_json(self, url, payload, headers, *, timeout):
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


def _vertex(response) -> VertexAIClient:
    settings = Settings(
        llm=LLMSettings(
            cloud_project="p",
            cloud_model="gemini-test",
            cloud_embedding_model="embed-test",
            embedding_dim=2,
            zero_data_retention_confirmed=True,
        )
    )
    return VertexAIClient(settings, transport=_Transport(response), token_provider=lambda: "t")


def _judge_response(usage: dict | None) -> dict:
    out: dict = {
        "candidates": [{"content": {"parts": [{"text": json.dumps({"conflicts_mandatory": False})}]}}]
    }
    if usage is not None:
        out["usageMetadata"] = usage
    return out


# ===========================================================================
# Vertex AI metering
# ===========================================================================


def test_vertex_judge_records_input_and_output_tokens(usage_records):
    _vertex(
        _judge_response({"promptTokenCount": 120, "candidatesTokenCount": 30, "thoughtsTokenCount": 10})
    ).judge("Klausa", [_ranked()])
    assert usage_records == [
        UsageRecord(
            provider="vertex_ai",
            model="gemini-test",
            operation="judge",
            input_tokens=120,
            output_tokens=40,
        )
    ]


def test_vertex_embed_records_input_tokens(usage_records):
    response = {
        "predictions": [
            {"embeddings": {"values": [0.1, 0.2], "statistics": {"token_count": 7}}},
            {"embeddings": {"values": [0.3, 0.4], "statistics": {"token_count": 5}}},
        ]
    }
    _vertex(response).embed(["a", "b"])
    assert len(usage_records) == 1
    rec = usage_records[0]
    assert (rec.operation, rec.model, rec.input_tokens, rec.output_tokens) == (
        "embed",
        "embed-test",
        12,
        0,
    )


def test_vertex_failed_call_records_nothing(usage_records):
    with pytest.raises(Exception):
        _vertex(VertexError("Vertex AI HTTP 404: x", status=404)).judge("Klausa", [_ranked()])
    assert usage_records == []


def test_vertex_response_without_usage_records_nothing(usage_records):
    _vertex(_judge_response(None)).judge("Klausa", [_ranked()])
    assert usage_records == []



# ===========================================================================
# record_llm_usage safety
# ===========================================================================


def test_recorder_failure_never_raises():
    def _boom(_record):
        raise RuntimeError("db down")

    previous = token_usage.set_usage_recorder(_boom)
    try:
        token_usage.record_llm_usage(
            provider="vertex_ai", model="m", operation="judge", input_tokens=1, output_tokens=1
        )
    finally:
        token_usage.set_usage_recorder(previous)


def test_zero_usage_is_skipped(usage_records):
    token_usage.record_llm_usage(
        provider="vertex_ai", model="m", operation="judge", input_tokens=0, output_tokens=0
    )
    assert usage_records == []


# ===========================================================================
# summarize_token_usage
# ===========================================================================


def test_summary_totals_and_orders_by_volume():
    rows = [
        ModelUsage("vertex_ai", "embed", 100, 0, 3),
        ModelUsage("vertex_ai", "gemini", 500, 200, 5),
        ModelUsage("vertex_ai", "gemini-lite", 40, 10, 1),
    ]
    seen = {}

    def _fetch(session, date_from, date_to):
        seen["range"] = (date_from, date_to)
        return rows

    start = datetime.datetime(2026, 11, 1, tzinfo=datetime.UTC)
    summary = summarize_token_usage(None, date_from=start, fetcher=_fetch)
    assert seen["range"] == (start, None)
    assert (summary.input_tokens, summary.output_tokens, summary.call_count) == (640, 210, 9)
    assert summary.total_tokens == 850
    assert [m.model for m in summary.by_model] == ["gemini", "embed", "gemini-lite"]


def test_summary_of_nothing_is_zero():
    summary = summarize_token_usage(None, fetcher=lambda *_: [])
    assert (summary.input_tokens, summary.output_tokens, summary.call_count) == (0, 0, 0)
    assert summary.by_model == ()


# ===========================================================================
# GET /dashboard/token-usage
# ===========================================================================


@pytest.fixture
def token_api(monkeypatch):
    import app.api.dashboard as endpoint_mod

    rows = [ModelUsage("vertex_ai", "gemini", 1200, 300, 4)]
    real = endpoint_mod.summarize_token_usage

    def _summary(db, *, date_from=None, date_to=None):
        return real(db, date_from=date_from, date_to=date_to, fetcher=lambda *_: rows)

    monkeypatch.setattr(endpoint_mod, "summarize_token_usage", _summary)

    backend = StaticTokenAuthBackend()
    backend.register(
        "officer-token",
        build_authenticated_user(
            auth_identity="officer@corp",
            roles=[UserRole.LEGAL_OFFICER],
            user_id=str(uuid.uuid4()),
        ),
    )
    backend.register("norole-token", build_authenticated_user(auth_identity="n@corp", roles=[]))

    app = FastAPI()
    app.include_router(dashboard_router)
    app.dependency_overrides[get_db] = lambda: None
    app.dependency_overrides[get_auth_backend] = lambda: backend
    return TestClient(app)


def test_endpoint_returns_totals(token_api):
    resp = token_api.get("/dashboard/token-usage", headers={"Authorization": "Bearer officer-token"})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["input_tokens"] == 1200
    assert body["output_tokens"] == 300
    assert body["total_tokens"] == 1500
    assert body["call_count"] == 4
    assert body["by_model"][0]["model"] == "gemini"


def test_endpoint_requires_authentication(token_api):
    assert token_api.get("/dashboard/token-usage").status_code == 401


def test_endpoint_requires_dashboard_permission(token_api):
    resp = token_api.get("/dashboard/token-usage", headers={"Authorization": "Bearer norole-token"})
    assert resp.status_code == 403
