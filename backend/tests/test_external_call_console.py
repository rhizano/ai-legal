"""Vertex AI and Aturan.org calls are announced at INFO on the backend console.

Only metadata is printed. The contract text never appears in the announcement.
"""

from __future__ import annotations

import logging

import pytest

from app.services.logging_utils import log_llm_call, log_mcp_call


@pytest.fixture()
def console_records() -> list[logging.LogRecord]:
    records: list[logging.LogRecord] = []

    class _Collect(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            records.append(record)

    handler = _Collect(level=logging.INFO)
    logger = logging.getLogger("legal.external_calls")
    logger.addHandler(handler)
    try:
        yield records
    finally:
        logger.removeHandler(handler)


def test_vertex_call_is_announced_at_info_with_tokens(console_records) -> None:  # noqa: ANN001
    log_llm_call(
        request_id="req-1",
        model="gemini-test",
        provider="vertex_ai",
        operation="judge",
        input_data={"prompt": "SECRET CONTRACT TEXT"},
        output_data={"text": "ok", "usage": {"input": 12, "output": 3}},
        latency_ms=1234.4,
        status="success",
    )

    messages = [r for r in console_records if "Vertex AI" in r.getMessage()]
    assert len(messages) == 1
    msg = messages[0].getMessage()
    assert messages[0].levelno == logging.INFO
    assert "operation=judge" in msg and "model=gemini-test" in msg
    assert "tokens_in=12 tokens_out=3" in msg and "latency=1234 ms" in msg
    assert "SECRET CONTRACT TEXT" not in msg


def test_mcp_http_call_is_announced_with_error(console_records) -> None:  # noqa: ANN001
    log_mcp_call(
        provider="http_mcp",
        tool_name="baca_isi_pasal",
        input_data={},
        output_data={},
        latency_ms=50,
        status="timeout",
        error="timed out",
    )

    messages = [r.getMessage() for r in console_records if "Aturan.org" in r.getMessage()]
    assert len(messages) == 1
    assert "tool=baca_isi_pasal" in messages[0] and "status=timeout" in messages[0]
    assert "error=timed out" in messages[0]


def test_mcp_client_build_event_is_not_announced(console_records) -> None:  # noqa: ANN001
    log_mcp_call(
        provider="mcp_client",
        tool_name="build",
        input_data={},
        output_data={},
        latency_ms=0,
        status="success",
    )
    assert not [r for r in console_records if "Aturan.org" in r.getMessage()]
