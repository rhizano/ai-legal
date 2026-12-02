"""Live MCP transport over Streamable HTTP (Aturan.org MCP).

Implements the :class:`app.services.legal_knowledge_api_client.McpTransport`
seam against a real MCP server reachable over Streamable HTTP (a single POST
endpoint, JSON-RPC 2.0). It is the production adapter for the Aturan.org MCP
retrieval tools; tests still inject a fake transport, so nothing here runs in
the offline suite.

Protocol (MCP Streamable HTTP, 2025-03-26)
------------------------------------------
- All requests are HTTP POST of a JSON-RPC 2.0 message to the ``/mcp`` endpoint.
- The ``Accept`` header must list BOTH ``application/json`` and
  ``text/event-stream`` (servers reply 406 otherwise). The server may answer
  with plain JSON or a single Server-Sent-Events ``message`` frame; this adapter
  parses both.
- A session is established with an ``initialize`` request; the server may return
  an ``Mcp-Session-Id`` response header that every subsequent request must echo.
  After ``initialize`` the client sends a ``notifications/initialized``
  notification, then issues ``tools/call``.
- Authentication is a bearer token: ``Authorization: Bearer <API_KEY>``. The key
  is read from the resolved client config and is **never** logged.

Dependency-free: uses the Python standard library (``urllib``) so there is no
new runtime dependency.

Result shape
------------
``tools/call`` returns ``result`` with a ``content`` array of typed parts
(plus, on newer servers, ``structuredContent``). The aturan.org tools return
their JSON payload either as ``structuredContent`` or as a ``text`` part whose
body is JSON. :meth:`call_tool` unwraps that into the plain mapping the
``MCPClient`` parsers expect (e.g. ``{"groups": [...]}`` / ``{"items": [...]}``).
A JSON-RPC ``error`` becomes :class:`McpError` (retryable); a timeout becomes
:class:`McpTimeoutError`.
"""

from __future__ import annotations

import itertools
import json
import socket
import time
import urllib.error
import urllib.request
from collections.abc import Mapping
from typing import Any

from app.services.legal_knowledge_api_client import (
    McpError,
    McpInsufficientCreditError,
    McpTimeoutError,
)
from app.services.logging_utils import get_or_create_request_id, log_mcp_call

#: MCP protocol version this adapter negotiates.
_PROTOCOL_VERSION = "2025-03-26"
#: Accept header required by the Streamable HTTP transport.
_ACCEPT = "application/json, text/event-stream"


class HttpMcpTransport:
    """A live :class:`McpTransport` over MCP Streamable HTTP.

    Lazily performs the ``initialize`` handshake on first use, caches the
    negotiated ``Mcp-Session-Id`` (when the server issues one), and then issues
    ``tools/call`` requests. The bearer ``api_key`` is sent on every request and
    never logged.
    """

    def __init__(
        self,
        endpoint: str,
        api_key: str | None,
        *,
        client_name: str = "legal-document-review",
        client_version: str = "0.1.0",
    ) -> None:
        if not endpoint.lower().startswith("https://"):
            # Allow http only for a local test server; production is https.
            if not endpoint.lower().startswith("http://"):
                raise McpError("MCP endpoint must be an http(s) URL")
        self._endpoint = endpoint
        self._api_key = api_key
        self._client_name = client_name
        self._client_version = client_version
        self._session_id: str | None = None
        self._initialized = False
        self._ids = itertools.count(1)
        self._request_id: str | None = None

    # -- public seam --------------------------------------------------------

    def call_tool(
        self,
        tool: str,
        arguments: Mapping[str, Any],
        *,
        timeout: float,
    ) -> Mapping[str, Any]:
        """Issue one ``tools/call`` and return the unwrapped tool result mapping."""
        if not self._initialized:
            self._initialize(timeout)

        # Get or create request_id for logging
        if self._request_id is None:
            self._request_id = get_or_create_request_id()

        sanitized_args = self._sanitize_arguments(arguments)
        start_time = time.time()

        try:
            result = self._rpc(
                "tools/call",
                {"name": tool, "arguments": dict(arguments)},
                timeout=timeout,
            )
            latency_ms = (time.time() - start_time) * 1000
            
            # Log success
            output_summary = self._summarize_output(result)
            log_mcp_call(
                provider="http_mcp",
                tool_name=tool,
                input_data=sanitized_args,
                output_data=output_summary,
                latency_ms=latency_ms,
                status="success",
                request_id=self._request_id,
            )
            
            return _unwrap_tool_result(result)
        except (McpError, McpTimeoutError, McpInsufficientCreditError) as e:
            latency_ms = (time.time() - start_time) * 1000
            if isinstance(e, McpTimeoutError):
                status = "timeout"
            elif isinstance(e, McpInsufficientCreditError):
                status = "insufficient_credit"
            else:
                status = "error"
            log_mcp_call(
                provider="http_mcp",
                tool_name=tool,
                input_data=sanitized_args,
                output_data={},
                latency_ms=latency_ms,
                status=status,
                error=str(e),
                request_id=self._request_id,
            )
            raise

    # -- handshake ----------------------------------------------------------

    def _initialize(self, timeout: float) -> None:
        result = self._rpc(
            "initialize",
            {
                "protocolVersion": _PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {
                    "name": self._client_name,
                    "version": self._client_version,
                },
            },
            timeout=timeout,
            expect_session=True,
        )
        # The negotiated protocol version is informational here; we only require
        # that initialize succeeded (a JSON-RPC error would have raised).
        _ = result
        # Notify the server the client is ready (a notification: no id/response).
        self._notify("notifications/initialized", timeout=timeout)
        self._initialized = True

    # -- JSON-RPC over Streamable HTTP --------------------------------------

    def _headers(self) -> dict[str, str]:
        headers = {
            "Content-Type": "application/json",
            "Accept": _ACCEPT,
            "MCP-Protocol-Version": _PROTOCOL_VERSION,
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        }
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        if self._session_id:
            headers["Mcp-Session-Id"] = self._session_id
        return headers

    def _post(
        self, body: Mapping[str, Any], *, timeout: float
    ) -> tuple[int, dict[str, str], bytes]:
        data = json.dumps(body).encode("utf-8")
        req = urllib.request.Request(self._endpoint, data=data, method="POST")  # noqa: S310
        for key, value in self._headers().items():
            req.add_header(key, value)
        try:
            start_time = time.time()
            with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
                response_time = time.time() - start_time
                return (
                    resp.status,
                    {k.lower(): v for k, v in resp.headers.items()},
                    resp.read(),
                )
        except urllib.error.HTTPError as exc:
            # A 4xx/5xx may still carry a JSON-RPC error body; surface as McpError.
            raise McpError(f"MCP HTTP {exc.code}") from exc
        except TimeoutError as exc:
            raise McpTimeoutError("MCP request timed out") from exc
        except urllib.error.URLError as exc:
            if isinstance(exc.reason, (TimeoutError, socket.timeout)):
                raise McpTimeoutError("MCP request timed out") from exc
            raise McpError(f"MCP unreachable: {exc.reason}") from exc

    def _rpc(
        self,
        method: str,
        params: Mapping[str, Any],
        *,
        timeout: float,
        expect_session: bool = False,
    ) -> Mapping[str, Any]:
        request_id = next(self._ids)
        body = {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params}
        status, headers, raw = self._post(body, timeout=timeout)

        if expect_session:
            sid = headers.get("mcp-session-id")
            if sid:
                self._session_id = sid

        message = _decode_message(raw, headers.get("content-type", ""))
        if message is None:
            raise McpError(f"MCP {method}: empty/undecodable response")
        error = message.get("error")
        if error is not None:
            code = error.get("code") if isinstance(error, Mapping) else None
            raise McpError(f"MCP {method} error (code={code})")
        result = message.get("result")
        if not isinstance(result, Mapping):
            raise McpError(f"MCP {method}: missing result object")
        return result

    def _notify(self, method: str, *, timeout: float) -> None:
        # A notification has no id and expects no response body.
        body = {"jsonrpc": "2.0", "method": method, "params": {}}
        try:
            self._post(body, timeout=timeout)
        except McpError:
            # A server that rejects the readiness notification is not fatal for
            # the subsequent tools/call attempt; ignore and proceed.
            pass

    def _sanitize_arguments(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        """Remove sensitive fields from arguments for logging.
        
        Removes fields that may contain API keys or other credentials.
        """
        sensitive_keys = {"api_key", "apikey", "api-key", "secret", "token", "password"}
        sanitized = {}
        for key, value in arguments.items():
            if key.lower() in sensitive_keys:
                sanitized[key] = "[REDACTED]"
            else:
                sanitized[key] = value
        return sanitized

    def _summarize_output(self, result: Mapping[str, Any]) -> dict[str, Any]:
        """Create a summary of the tool result for logging.
        
        Extracts key information without including full response bodies.
        """
        summary: dict[str, Any] = {}
        
        if "content" in result:
            content = result["content"]
            if isinstance(content, list):
                summary["content_count"] = len(content)
                # Summarize each part
                for i, part in enumerate(content):
                    if isinstance(part, Mapping):
                        part_type = part.get("type", "unknown")
                        summary[f"part_{i}_type"] = part_type
                        if part_type == "text" and isinstance(part.get("text"), str):
                            text_len = len(part["text"])
                            summary[f"part_{i}_text_length"] = text_len
            
        if "structuredContent" in result and isinstance(result["structuredContent"], Mapping):
            summary["has_structured_content"] = True
            # Extract key counts if it's a common pattern
            for key in ["groups", "items", "clauses", "categories"]:
                if key in result["structuredContent"]:
                    val = result["structuredContent"][key]
                    if isinstance(val, list):
                        summary[f"{key}_count"] = len(val)
        
        if "isError" in result:
            summary["is_error"] = result["isError"]
        
        return summary


# ---------------------------------------------------------------------------
# Response decoding (plain JSON or a single SSE message frame)
# ---------------------------------------------------------------------------


def _decode_message(raw: bytes, content_type: str) -> Mapping[str, Any] | None:
    text = raw.decode("utf-8", errors="replace").strip()
    if not text:
        return None
    if "text/event-stream" in content_type.lower():
        text = _extract_sse_data(text)
        if text is None:
            return None
    try:
        obj = json.loads(text)
    except json.JSONDecodeError:
        return None
    return obj if isinstance(obj, Mapping) else None


def _extract_sse_data(text: str) -> str | None:
    """Join the ``data:`` lines of the first SSE event into one JSON string."""
    data_lines: list[str] = []
    for line in text.splitlines():
        if line.startswith("data:"):
            data_lines.append(line[len("data:") :].lstrip())
        elif line.strip() == "" and data_lines:
            break
    return "\n".join(data_lines) if data_lines else None


def _unwrap_tool_result(result: Mapping[str, Any]) -> Mapping[str, Any]:
    """Return the tool's structured payload mapping from a ``tools/call`` result.

    Prefers ``structuredContent`` when present; otherwise parses the first
    ``text`` content part as JSON. Falls back to the raw ``result`` mapping so a
    server that returns the payload directly still works.
    """
    structured = result.get("structuredContent")
    if isinstance(structured, Mapping):
        _raise_on_tool_error(structured)
        return structured

    content = result.get("content")
    if isinstance(content, list):
        for part in content:
            if not isinstance(part, Mapping):
                continue
            if part.get("type") == "text" and isinstance(part.get("text"), str):
                try:
                    parsed = json.loads(part["text"])
                except json.JSONDecodeError:
                    continue
                if isinstance(parsed, Mapping):
                    _raise_on_tool_error(parsed)
                    return parsed
        # A tool error flagged by the server.
        if result.get("isError"):
            raise McpError("MCP tool returned isError=true")

    # Last resort: the result mapping itself is the payload.
    return result


def _raise_on_tool_error(payload: Mapping[str, Any]) -> None:
    """Surface an aturan.org business error carried in a 200/``isError:false`` body.

    Some tools report failure in-band as ``{"ok": false, "error": {"code": ...}}``
    with HTTP 200 and ``isError`` unset, so the JSON-RPC layer sees "success".
    ``insufficient_credit`` is the common one and must not be retried or
    mistaken for an empty result set — raise a specific, non-retryable error so
    the caller can log the real cause.
    """
    if payload.get("ok") is not False:
        return
    error = payload.get("error")
    if not isinstance(error, Mapping):
        return
    code = str(error.get("code") or "")
    message = str(error.get("message") or code or "tool reported ok=false")
    tool = str(payload.get("tool") or "unknown")
    if code == "insufficient_credit":
        raise McpInsufficientCreditError(tool, message)
    # Any other in-band business error: retrying will not help, so raise a
    # plain McpError-free signal by reusing the credit error's non-retryable
    # path would be wrong; treat unknown ok=false as a (retryable) McpError so
    # a transient server-side issue still gets the retry budget.
    raise McpError(f"MCP '{tool}' reported ok=false (code={code!r})")


__all__ = ["HttpMcpTransport"]
