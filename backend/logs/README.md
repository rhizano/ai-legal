# Logging Documentation

This directory contains structured JSON logs for the Legal Document Review backend application.

## Log Files

### llm_calls.log
- **Location:** `d:\Kiro\legal\backend\logs\llm_calls.log`
- **Purpose:** Records all calls to Language Model (LLM) services including Gemini
- **Format:** JSON Lines (one JSON object per line)
- **Rotation:** Automatic rotation at 10 MB with 5 backup files retained
- **Contains:** Prompts, responses, latency, status, model name, and operation type

### mcp_calls.log
- **Location:** `d:\Kiro\legal\backend\logs\mcp_calls.log`
- **Purpose:** Records all calls to Model Context Protocol (MCP) tools
- **Format:** JSON Lines (one JSON object per line)
- **Rotation:** Automatic rotation at 10 MB with 5 backup files retained
- **Contains:** Tool names, arguments, results, latency, status, and provider info

## Log Entry Format

### Common Fields (All Logs)

```json
{
  "timestamp": "2026-10-29T14:35:33.078499Z",
  "level": "INFO",
  "logger": "llm_calls",
  "message": "LLM call",
  "type": "llm_call",
  "request_id": "e3e3f2df-e3d8-4e38-a7be-4f595747ef18",
  "input": { ... },
  "output": { ... },
  "latency_ms": 1234.5,
  "status": "success"
}
```

| Field | Type | Description |
|-------|------|-------------|
| `timestamp` | string (ISO 8601) | When the call occurred (UTC) |
| `level` | string | Log level: `INFO`, `WARNING`, `ERROR` |
| `logger` | string | Logger name: `llm_calls` or `mcp_calls` |
| `message` | string | Human-readable description |
| `type` | string | Call type: `llm_call` or `mcp_call` |
| `request_id` | string | Unique request ID for distributed tracing |
| `input` | object | Input data (redacted for sensitive fields) |
| `output` | object | Output data (redacted for sensitive fields) |
| `latency_ms` | number | Execution time in milliseconds |
| `status` | string | Call status: `success`, `error`, `timeout` |
| `error` | string (optional) | Error message if status is `error` |

### LLM Call Fields

Additional fields for LLM calls:

| Field | Type | Description |
|-------|------|-------------|
| `model` | string | LLM model name (e.g., `gemini-1.5-pro`) |
| `provider` | string | Service provider (e.g., `gemini`, `openai`) |
| `operation` | string | Operation type (e.g., `judge`, `embed`) |

### MCP Call Fields

Additional fields for MCP calls:

| Field | Type | Description |
|-------|------|-------------|
| `provider` | string | MCP provider/server name |
| `input.tool` | string | Tool name called |

## Example Log Entries

### LLM Call Example

```json
{
  "timestamp": "2026-10-29T14:35:43.078499Z",
  "level": "INFO",
  "logger": "llm_calls",
  "message": "LLM call",
  "type": "llm_call",
  "request_id": "e3e3f2df-e3d8-4e38-a7be-4f595747ef18",
  "input": {
    "clause_text": "Payment terms shall be net 30 days...",
    "evidence_count": 3
  },
  "output": {
    "judgment": "risk_level: low",
    "confidence": 0.95
  },
  "latency_ms": 1234.5,
  "status": "success",
  "model": "gemini-1.5-pro",
  "provider": "gemini",
  "operation": "judge"
}
```

### MCP Call Example

```json
{
  "timestamp": "2026-10-29T14:35:43.079533Z",
  "level": "INFO",
  "logger": "mcp_calls",
  "message": "MCP tool call",
  "type": "mcp_call",
  "request_id": "e3e3f2df-e3d8-4e38-a7be-4f595747ef18",
  "input": {
    "tool": "search_knowledge",
    "query": "payment terms",
    "limit": 10
  },
  "output": {
    "results_count": 5,
    "status": "success"
  },
  "latency_ms": 567.8,
  "status": "success",
  "provider": "legal_knowledge_api"
}
```

### Error Example

```json
{
  "timestamp": "2026-10-29T14:35:43.080540Z",
  "level": "WARNING",
  "logger": "llm_calls",
  "message": "LLM call",
  "type": "llm_call",
  "request_id": "e3e3f2df-e3d8-4e38-a7be-4f595747ef18",
  "input": { "clause": "test" },
  "output": null,
  "latency_ms": 100,
  "status": "error",
  "error": "Rate limit exceeded",
  "model": "gemini-1.5-pro",
  "provider": "gemini"
}
```

## Sensitive Data Handling

All logs are automatically redacted to prevent exposure of sensitive information:

### Fields Always Redacted
- `api_key`, `apikey`, `api-key`
- `secret`, `password`
- `token`, `access_token`, `refresh_token`
- `authorization`, `x-api-key`
- `credentials`, `private_key`
- Personal data (email, phone, SSN, etc.)

### Redaction Format
Sensitive values are replaced with `[REDACTED]` in logs:

```json
{
  "input": {
    "query": "find clauses",
    "api_key": "[REDACTED]",
    "password": "[REDACTED]"
  }
}
```

### Security Note
- API keys are never logged; they only appear in HTTP headers
- Authorization headers are never logged
- Full request/response bodies are summarized in logs
- No personally identifiable information (PII) is logged

For details, see: `LOGGING_SECURITY_AUDIT.md`

## Parsing and Analyzing Logs

### Using Python

```python
import json
from pathlib import Path

# Read LLM calls log
log_file = Path("logs/llm_calls.log")
for line in log_file.read_text().strip().split("\n"):
    entry = json.loads(line)
    print(f"{entry['timestamp']} - {entry['operation']}: {entry['status']}")
    print(f"  Latency: {entry['latency_ms']}ms")
    print(f"  Request ID: {entry['request_id']}")
```

### Using Command Line (jq)

```bash
# Filter by status
cat logs/llm_calls.log | jq 'select(.status == "error")'

# Extract request IDs
cat logs/llm_calls.log | jq -r '.request_id' | sort | uniq

# Calculate average latency by operation
cat logs/llm_calls.log | jq '.latency_ms' | awk '{sum+=$1; count++} END {print sum/count}'

# Find all errors with messages
cat logs/llm_calls.log | jq 'select(.status == "error") | {timestamp, error, request_id}'
```

### Using grep and awk

```bash
# Count entries by status
grep '"status"' logs/llm_calls.log | grep -o '"status":"[^"]*"' | sort | uniq -c

# Find slow calls (> 5000ms)
jq 'select(.latency_ms > 5000)' logs/llm_calls.log

# Extract request traces
grep '"request_id":"<uuid>"' logs/llm_calls.log
```

## Performance Considerations

### Log File Size

- **LLM Calls:** ~400-600 bytes per entry
- **MCP Calls:** ~300-500 bytes per entry
- **Daily Estimate:** 500-1000 calls/day × 500 bytes = 250-500 KB/day
- **Monthly Storage:** ~8-15 MB

### Rotation Policy

Logs are rotated automatically:
- **Trigger:** When file reaches 10 MB
- **Retention:** 5 backup files kept
- **Impact:** No performance degradation during rotation

### Performance Impact

- Logging operations are non-blocking
- <1ms added to call latency
- Async-safe using contextvars
- Errors in logging don't crash the application

## Retention Policy (Recommended)

For production deployments:

| Environment | Retention | Archive | Notes |
|-------------|-----------|---------|-------|
| Development | 7 days | Not archived | Local debugging |
| Staging | 30 days | AWS S3 after 7 days | Trend analysis |
| Production | 90 days | AWS S3 after 30 days | Compliance, audit trail |

### Archival Steps

```bash
# Archive logs older than 30 days
find logs -name "*.log.*" -mtime +30 -exec gzip {} \;
aws s3 cp logs/llm_calls.log.*.gz s3://legal-app-logs/archived/

# Delete local backup after archival
find logs -name "*.log.*" -mtime +30 -delete
```

## Troubleshooting

### Logs not being created

1. Check if `logs/` directory exists:
   ```bash
   mkdir -p d:\Kiro\legal\backend\logs
   ```

2. Verify file permissions:
   ```bash
   # Windows
   icacls "d:\Kiro\legal\backend\logs" /grant:r "%USERNAME%:(OI)(CI)F"
   ```

3. Check if logger is initialized:
   ```python
   from app.services.logging_utils import get_llm_logger, get_mcp_logger
   llm_logger = get_llm_logger()
   mcp_logger = get_mcp_logger()
   ```

### Log file too large

1. Manual rotation:
   ```bash
   mv logs/llm_calls.log logs/llm_calls.log.1
   gzip logs/llm_calls.log.1
   ```

2. Check rotation settings in `logging_utils.py`:
   - Max file size: 10 MB
   - Backup count: 5 files
   - Format: `llm_calls.log.1`, `llm_calls.log.2`, etc.

### Sensitive data appearing in logs

1. Check the redaction list in `logging_utils.py`:
   - Key: Add to `SENSITIVE_KEYS` set
   - Pattern: Add to `PERSONAL_DATA_PATTERNS` set

2. Verify data is being redacted before logging:
   ```python
   from app.services.logging_utils import _redact_sensitive_data
   safe_data = _redact_sensitive_data(unsafe_data)
   ```

## Related Files

- **Implementation:** `app/services/logging_utils.py`
- **LLM Integration:** `app/services/gemini_connector.py`
- **MCP Integration:** `app/services/mcp_http_transport.py`
- **Security Audit:** `LOGGING_SECURITY_AUDIT.md`
- **Tests:** `tests/test_logging_security.py`, `tests/test_logging_integration.py`

## Questions and Support

For questions about the logging implementation:

1. **Configuration:** Edit `app/services/logging_utils.py`
2. **Integration:** Check how LLM/MCP services call `log_llm_call()` and `log_mcp_call()`
3. **Security:** Review `LOGGING_SECURITY_AUDIT.md` for redaction details
4. **Testing:** Run `pytest tests/test_logging_*.py` to verify functionality

---

**Last Updated:** 2026-10-29  
**Version:** 1.0  
**Status:** Production Ready
