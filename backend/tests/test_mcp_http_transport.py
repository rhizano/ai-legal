"""Offline tests for the live MCP Streamable HTTP transport.

No network: ``_post`` is patched to return canned (status, headers, body)
triples so the JSON-RPC handshake, result unwrapping, SSE decoding, and error
mapping are exercised deterministically.
"""

from __future__ import annotations

import json

import pytest

from app.services.legal_knowledge_api_client import McpError, McpTimeoutError
from app.services.mcp_http_transport import (
    HttpMcpTransport,
    _decode_message,
    _extract_sse_data,
    _unwrap_tool_result,
)

_ENDPOINT = "https://mcp.aturan.org/mcp"


def _jsonrpc_result(result: dict, *, headers: dict | None = None) -> tuple[int, dict, bytes]:
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "result": result}).encode("utf-8")
    return (200, headers or {"content-type": "application/json"}, body)


class _ScriptedPost:
    """Returns queued (status, headers, body) triples per _post call."""

    def __init__(self, responses: list) -> None:
        self._responses = list(responses)
        self.bodies: list[dict] = []
        self.header_log: list[dict] = []

    def __call__(self, transport, body, *, timeout):  # bound-method signature
        self.bodies.append(body)
        self.header_log.append(transport._headers())
        if not self._responses:
            raise AssertionError("more _post calls than scripted responses")
        item = self._responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def _wire(monkeypatch, transport: HttpMcpTransport, scripted: _ScriptedPost) -> None:
    # Bind the scripted callable as the instance _post (pass transport explicitly).
    monkeypatch.setattr(
        transport,
        "_post",
        lambda body, *, timeout: scripted(transport, body, timeout=timeout),
    )


# ===========================================================================
# Pure decoding helpers
# ===========================================================================


def test_decode_plain_json():
    raw = json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"ok": True}}).encode()
    msg = _decode_message(raw, "application/json")
    assert msg["result"]["ok"] is True


def test_decode_sse_message_frame():
    payload = {"jsonrpc": "2.0", "id": 1, "result": {"ok": True}}
    sse = f"event: message\ndata: {json.dumps(payload)}\n\n"
    assert _extract_sse_data(sse) == json.dumps(payload)
    msg = _decode_message(sse.encode(), "text/event-stream")
    assert msg["result"]["ok"] is True


def test_unwrap_prefers_structured_content():
    result = {"structuredContent": {"groups": [1, 2]}, "content": []}
    assert _unwrap_tool_result(result) == {"groups": [1, 2]}


def test_unwrap_parses_text_part_json():
    result = {"content": [{"type": "text", "text": json.dumps({"results": [{"x": 1}]})}]}
    assert _unwrap_tool_result(result) == {"results": [{"x": 1}]}


def test_unwrap_raises_on_tool_error():
    result = {"content": [{"type": "text", "text": "not-json"}], "isError": True}
    with pytest.raises(McpError):
        _unwrap_tool_result(result)


# ===========================================================================
# Handshake + call_tool
# ===========================================================================


def test_call_tool_initializes_then_calls_and_echoes_session(monkeypatch):
    scripted = _ScriptedPost(
        [
            # initialize -> returns a session id header
            _jsonrpc_result(
                {"protocolVersion": "2025-03-26"},
                headers={
                    "content-type": "application/json",
                    "mcp-session-id": "sess-123",
                },
            ),
            # notifications/initialized notification -> empty 202-ish
            (202, {}, b""),
            # tools/call -> structured payload
            _jsonrpc_result({"structuredContent": {"results": [{"regulation_id": "011208"}]}}),
        ]
    )
    transport = HttpMcpTransport(_ENDPOINT, "SECRET-KEY")
    _wire(monkeypatch, transport, scripted)

    result = transport.call_tool("cari_pasal_terkait", {"query": "x y z"}, timeout=30.0)

    assert result == {"results": [{"regulation_id": "011208"}]}
    # The session id from initialize is echoed on the tools/call request.
    assert scripted.header_log[-1]["Mcp-Session-Id"] == "sess-123"
    # The API key is sent as a bearer header on every request, never in the body.
    assert scripted.header_log[0]["Authorization"] == "Bearer SECRET-KEY"
    for body in scripted.bodies:
        assert "SECRET-KEY" not in json.dumps(body)
    # Accept must list both JSON and SSE.
    assert "text/event-stream" in scripted.header_log[0]["Accept"]
    assert "application/json" in scripted.header_log[0]["Accept"]


def test_call_tool_second_call_skips_reinitialize(monkeypatch):
    scripted = _ScriptedPost(
        [
            _jsonrpc_result(
                {},
                headers={
                    "content-type": "application/json",
                    "mcp-session-id": "s1",
                },
            ),
            (202, {}, b""),
            _jsonrpc_result({"structuredContent": {"a": 1}}),
            _jsonrpc_result({"structuredContent": {"b": 2}}),
        ]
    )
    transport = HttpMcpTransport(_ENDPOINT, "k")
    _wire(monkeypatch, transport, scripted)

    first = transport.call_tool("cari_pasal_terkait", {"query": "a b c"}, timeout=30.0)
    second = transport.call_tool("cari_pasal_terkait", {"query": "d e f"}, timeout=30.0)

    assert first == {"a": 1}
    assert second == {"b": 2}
    # 4 posts total: initialize + initialized + 2 tool calls (no re-init).
    assert len(scripted.bodies) == 4


def test_jsonrpc_error_becomes_mcp_error(monkeypatch):
    err_body = json.dumps(
        {"jsonrpc": "2.0", "id": 1, "error": {"code": -32000, "message": "nope"}}
    ).encode()
    scripted = _ScriptedPost(
        [
            _jsonrpc_result({}),
            (202, {}, b""),
            (200, {"content-type": "application/json"}, err_body),
        ]
    )
    transport = HttpMcpTransport(_ENDPOINT, "k")
    _wire(monkeypatch, transport, scripted)
    with pytest.raises(McpError):
        transport.call_tool(
            "baca_isi_pasal",
            {"regulation_id": "011208", "pasal": "5"},
            timeout=30.0,
        )


def test_timeout_propagates_as_mcp_timeout(monkeypatch):
    scripted = _ScriptedPost([McpTimeoutError("timed out")])
    transport = HttpMcpTransport(_ENDPOINT, "k")
    _wire(monkeypatch, transport, scripted)
    with pytest.raises(McpTimeoutError):
        transport.call_tool("cari_pasal_terkait", {"query": "a b c"}, timeout=1.0)


def test_rejects_non_http_endpoint():
    with pytest.raises(McpError):
        HttpMcpTransport("ftp://evil/mcp", "k")
