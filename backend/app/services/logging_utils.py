"""Logging utility module for LLM and MCP calls with structured JSON output.

This module provides infrastructure for logging LLM calls and MCP tool calls
with structured JSON lines format. It includes request_id generation for tracing,
sensitive data filtering, and error-safe logging operations.

Features:
- Structured JSON logging (one JSON object per line)
- Separate loggers for LLM calls and MCP calls
- Request ID generation and async context tracking
- Sensitive data (API keys, personal info) filtering
- Error-safe logging that doesn't crash the application
- Async context support using contextvars
"""

from __future__ import annotations

import json
import logging
import logging.handlers
import os
import time
import uuid
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

# Context variable for tracking request_id across async operations
_request_id_context: ContextVar[Optional[str]] = ContextVar(
    "request_id", default=None
)

# Sensitive keys that should be redacted from logs
SENSITIVE_KEYS = {
    "api_key",
    "apikey",
    "api-key",
    "secret",
    "password",
    "token",
    "auth",
    "authorization",
    "x-api-key",
    "access_token",
    "refresh_token",
    "private_key",
    "private-key",
    "credentials",
    "credential",
}

# Patterns that indicate personal/sensitive data
PERSONAL_DATA_PATTERNS = {
    "email",
    "phone",
    "ssn",
    "social_security",
    "credit_card",
    "account_number",
    "passport",
    "license",
    "tax_id",
}


class JsonFormatter(logging.Formatter):
    """Custom formatter that outputs JSON lines format."""

    def format(self, record: logging.LogRecord) -> str:
        """Format log record as JSON line."""
        log_data = {
            "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }

        # Add extra fields if present
        if hasattr(record, "type"):
            log_data["type"] = record.type
        if hasattr(record, "request_id"):
            log_data["request_id"] = record.request_id
        if hasattr(record, "input"):
            log_data["input"] = record.input
        if hasattr(record, "output"):
            log_data["output"] = record.output
        if hasattr(record, "latency_ms"):
            log_data["latency_ms"] = record.latency_ms
        if hasattr(record, "status"):
            log_data["status"] = record.status
        if hasattr(record, "error"):
            log_data["error"] = record.error
        if hasattr(record, "model"):
            log_data["model"] = record.model
        if hasattr(record, "provider"):
            log_data["provider"] = record.provider
        if hasattr(record, "operation"):
            log_data["operation"] = record.operation

        # Add exception info if present
        if record.exc_info:
            log_data["exception"] = self.formatException(record.exc_info)

        try:
            return json.dumps(log_data, default=str)
        except (TypeError, ValueError) as e:
            # Fallback if JSON serialization fails
            log_data["_serialization_error"] = str(e)
            try:
                return json.dumps(log_data, default=str)
            except Exception:
                return f"{{\"error\": \"Failed to serialize log: {str(e)}\"}}"


def _redact_sensitive_data(data: Any, depth: int = 0) -> Any:
    """Recursively redact sensitive data from dictionaries and lists.
    
    Args:
        data: Data to redact (dict, list, or primitive)
        depth: Current recursion depth (prevents infinite recursion)
        
    Returns:
        Data with sensitive values replaced with [REDACTED]
    """
    if depth > 10:  # Prevent infinite recursion
        return "[REDACTED_MAX_DEPTH]"

    if isinstance(data, dict):
        redacted = {}
        for key, value in data.items():
            key_lower = str(key).lower()
            # Check if key is sensitive
            if any(
                sensitive in key_lower for sensitive in SENSITIVE_KEYS | PERSONAL_DATA_PATTERNS
            ):
                redacted[key] = "[REDACTED]"
            else:
                redacted[key] = _redact_sensitive_data(value, depth + 1)
        return redacted
    elif isinstance(data, list):
        return [_redact_sensitive_data(item, depth + 1) for item in data]
    elif isinstance(data, str):
        # Check if string value looks like sensitive data
        data_lower = data.lower()
        if any(pattern in data_lower for pattern in SENSITIVE_KEYS | PERSONAL_DATA_PATTERNS):
            # Only redact if it looks like structured data (contains specific patterns)
            if any(
                keyword in data_lower
                for keyword in ["key", "secret", "token", "password", "auth"]
            ):
                return "[REDACTED]"
        return data
    else:
        return data


#: Default retention of the LLM/MCP call logs, in days (one week).
DEFAULT_CALL_LOG_RETENTION_DAYS = 7


def _call_log_retention_days() -> int:
    """APP_CALL_LOG_RETENTION_DAYS from settings; the default if unavailable."""
    try:
        from app.config import get_settings  # lazy: avoid import cycles

        return int(get_settings().call_log_retention_days)
    except Exception:  # noqa: BLE001 - logging must never break the app
        return DEFAULT_CALL_LOG_RETENTION_DAYS


def _setup_logger(
    name: str,
    log_file: str,
    logs_dir: str = "logs",
    retention_days: int | None = None,
) -> logging.Logger:
    """Set up a structured logger with JSON formatting.
    
    Args:
        name: Logger name
        log_file: Filename for the log file
        logs_dir: Directory to store logs (relative to backend root)
        retention_days: Days of daily-rotated files to keep; ``None`` reads
            ``APP_CALL_LOG_RETENTION_DAYS``; ``0`` disables file logging.
        
    Returns:
        Configured logger instance
    """
    try:
        # Create logs directory if it doesn't exist
        log_path = Path(logs_dir)
        log_path.mkdir(parents=True, exist_ok=True)

        logger = logging.getLogger(name)
        logger.setLevel(logging.DEBUG)

        # Remove existing handlers to avoid duplicates
        logger.handlers.clear()

        # Create JSON formatter
        json_formatter = JsonFormatter()

        # These call logs are troubleshooting-only (they quote contract text):
        # rotated daily and kept for APP_CALL_LOG_RETENTION_DAYS; 0 disables
        # them. Token accounting (llm_token_usage) and audit_log are separate.
        if retention_days is None:
            retention_days = _call_log_retention_days()
        if retention_days <= 0:
            logger.addHandler(logging.NullHandler())
            logger.propagate = False
            return logger

        log_file_path = log_path / log_file
        try:
            # backupCount = number of past daily files kept besides today's.
            file_handler = logging.handlers.TimedRotatingFileHandler(
                str(log_file_path),
                when="midnight",
                backupCount=retention_days,
                encoding="utf-8",
            )
            file_handler.setLevel(logging.DEBUG)
            file_handler.setFormatter(json_formatter)
            logger.addHandler(file_handler)
        except (OSError, IOError) as e:
            # If file handler fails, log to stderr as fallback
            print(f"Warning: Could not create file handler for {log_file}: {e}")
            stderr_handler = logging.StreamHandler()
            stderr_handler.setLevel(logging.DEBUG)
            stderr_handler.setFormatter(json_formatter)
            logger.addHandler(stderr_handler)

        # Prevent propagation to root logger
        logger.propagate = False

        return logger
    except Exception as e:
        # If logger setup fails, return a no-op logger
        print(f"Error setting up logger {name}: {e}")
        return logging.getLogger(name)


# Global logger instances
_llm_logger: Optional[logging.Logger] = None
_mcp_logger: Optional[logging.Logger] = None

# Console announcement of external calls (Vertex AI and Aturan.org) at INFO, so
# the backend terminal shows each call during Run Analysis. Only metadata is
# printed (operation, model or tool, status, latency, token counts), never the
# contract text. The file loggers above stay separate and do not propagate here.
_external_console = logging.getLogger("legal.external_calls")
if not _external_console.handlers:
    _console_handler = logging.StreamHandler()  # stderr, as uvicorn logs do
    _console_handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s [external] %(message)s")
    )
    _external_console.addHandler(_console_handler)
    _external_console.setLevel(logging.INFO)
    _external_console.propagate = False


def _announce_llm_call(
    operation: str,
    model: str,
    status: str,
    latency_ms: float,
    output_data: Any,
    error: str | None,
) -> None:
    usage = output_data.get("usage") if isinstance(output_data, dict) else None
    tokens = ""
    if isinstance(usage, dict):
        tokens = f" tokens_in={usage.get('input', 0)} tokens_out={usage.get('output', 0)}"
    message = (
        f"Pemanggilan Vertex AI: operation={operation} model={model} "
        f"status={status} latency={latency_ms:.0f} ms{tokens}"
    )
    if error:
        message += f" error={error}"
    _external_console.info(message)


def _announce_mcp_call(
    tool_name: str,
    status: str,
    latency_ms: float,
    error: str | None,
) -> None:
    message = (
        f"Pemanggilan Aturan.org MCP: tool={tool_name} status={status} "
        f"latency={latency_ms:.0f} ms"
    )
    if error:
        message += f" error={error}"
    _external_console.info(message)


def get_llm_logger() -> logging.Logger:
    """Get or create the LLM calls logger.
    
    Returns:
        Logger instance for LLM calls
    """
    global _llm_logger
    if _llm_logger is None:
        _llm_logger = _setup_logger(
            "llm_calls", "llm_calls.log", logs_dir="logs"
        )
    return _llm_logger


def get_mcp_logger() -> logging.Logger:
    """Get or create the MCP calls logger.
    
    Returns:
        Logger instance for MCP calls
    """
    global _mcp_logger
    if _mcp_logger is None:
        _mcp_logger = _setup_logger(
            "mcp_calls", "mcp_calls.log", logs_dir="logs"
        )
    return _mcp_logger


def get_request_id() -> Optional[str]:
    """Get the current request ID from context.
    
    Returns:
        Current request ID or None if not set
    """
    return _request_id_context.get()


def set_request_id(request_id: str) -> None:
    """Set the request ID in context.
    
    Args:
        request_id: Request ID to set
    """
    _request_id_context.set(request_id)


def get_or_create_request_id() -> str:
    """Get existing request ID or create a new one.
    
    Returns:
        Request ID (UUID v4)
    """
    request_id = get_request_id()
    if request_id is None:
        request_id = str(uuid.uuid4())
        set_request_id(request_id)
    return request_id


def log_llm_call(
    request_id: str,
    model: str,
    provider: str,
    operation: str,
    input_data: Any,
    output_data: Any,
    latency_ms: float,
    status: str = "success",
    error: Optional[str] = None,
) -> None:
    """Log an LLM call with structured data.
    
    Args:
        request_id: Request ID for tracing
        model: Name or identifier of the LLM model used
        provider: Name of the LLM provider (e.g., 'gemini', 'openai')
        operation: Type of operation (e.g., 'judge', 'embed')
        input_data: Input sent to the LLM (will be redacted for sensitive data)
        output_data: Output received from the LLM (will be redacted)
        latency_ms: Latency of the call in milliseconds
        status: Status of the call ('success', 'error', 'timeout', etc.)
        error: Error message if status is 'error'
    """
    try:
        logger = get_llm_logger()

        # Redact sensitive data
        safe_input = _redact_sensitive_data(input_data)
        safe_output = _redact_sensitive_data(output_data)

        # Create log record with extra fields
        record = logger.makeRecord(
            name="llm_calls",
            level=logging.INFO if status == "success" else logging.WARNING,
            fn="",
            lno=0,
            msg=f"LLM call: {operation}",
            args=(),
            exc_info=None,
        )

        # Attach extra fields
        record.type = "llm_call"
        record.request_id = request_id
        record.model = model
        record.provider = provider
        record.operation = operation
        record.input = safe_input
        record.output = safe_output
        record.latency_ms = latency_ms
        record.status = status
        if error:
            record.error = error

        logger.handle(record)
        _announce_llm_call(operation, model, status, latency_ms, output_data, error)
    except Exception as e:
        # Logging errors should never crash the application
        print(f"Error logging LLM call: {e}")


def log_mcp_call(
    provider: str,
    tool_name: str,
    input_data: Any,
    output_data: Any,
    latency_ms: float,
    status: str = "success",
    error: Optional[str] = None,
    request_id: Optional[str] = None,
) -> None:
    """Log an MCP tool call with structured data.
    
    Args:
        provider: Name of the MCP provider/server
        tool_name: Name of the tool called
        input_data: Arguments passed to the tool (will be redacted)
        output_data: Result returned from the tool (will be redacted)
        latency_ms: Latency of the call in milliseconds
        status: Status of the call ('success', 'error', 'timeout', etc.)
        error: Error message if status is 'error'
        request_id: Optional request ID for tracing (generated if not provided)
    """
    if request_id is None:
        request_id = get_or_create_request_id()

    try:
        logger = get_mcp_logger()

        # Redact sensitive data
        safe_input = _redact_sensitive_data(input_data)
        safe_output = _redact_sensitive_data(output_data)

        # Create log record with extra fields
        record = logger.makeRecord(
            name="mcp_calls",
            level=logging.INFO if status == "success" else logging.WARNING,
            fn="",
            lno=0,
            msg="MCP tool call",
            args=(),
            exc_info=None,
        )

        # Attach extra fields
        record.type = "mcp_call"
        record.request_id = request_id
        record.provider = provider
        record.input = {"tool": tool_name, **safe_input}
        record.output = safe_output
        record.latency_ms = latency_ms
        record.status = status
        if error:
            record.error = error

        logger.handle(record)
        # Only real HTTP calls to the MCP server; the client's build/cache events
        # use another provider label and are not announced.
        if provider == "http_mcp":
            _announce_mcp_call(tool_name, status, latency_ms, error)
    except Exception as e:
        # Logging errors should never crash the application
        print(f"Error logging MCP call: {e}")


__all__ = [
    "get_llm_logger",
    "get_mcp_logger",
    "log_llm_call",
    "log_mcp_call",
    "get_request_id",
    "set_request_id",
    "get_or_create_request_id",
    "JsonFormatter",
]
