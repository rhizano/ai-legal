"""Vertex AI connector - live LLM judgement, completion and embeddings.

Wires Google Vertex AI (GCP project + service account) into the three provider
seams the pipeline uses:

- the risk-judgement step (``RiskJudgmentProvider.judge``),
- the redline amendment step (JSON-mode ``complete``),
- the embedding step (``EmbeddingProvider.embed``).

Generation uses the Vertex ``generateContent`` REST endpoint, whose request and
response shape matches the Gemini API, so the prompt, evidence formatting and
judgement parser are shared with :mod:`app.services.gemini_connector`. That keeps
every cloud judge on the same instructions and the same "no provision -> no
conflict" parsing rule. Embeddings use the publisher-model ``predict`` endpoint.

Authentication
--------------
A service-account OAuth token (scope ``cloud-platform``) is obtained with
``google-auth``. The key file comes from ``LLM_CLOUD_CREDENTIALS_FILE`` when set,
otherwise from Application Default Credentials (``GOOGLE_APPLICATION_CREDENTIALS``).
Credentials are cached per process and refreshed only when expired. The token is
sent only as a Bearer header and is never logged.

Every call that transmits Contract_Document content goes through the Zero-Data
Retention guard (:class:`app.services.llm_connector.LLMConnector`), so an
unconfirmed ZDR raises before any request (Kebutuhan 21.1, 21.2).

The HTTP call is hidden behind :class:`VertexTransport` so the logic is
unit-testable offline with a fake.
"""

from __future__ import annotations

import re
import threading
import time
from collections.abc import Mapping
from typing import Any, Protocol, runtime_checkable

from app.config import Settings, get_settings
from app.services import token_usage
from app.services.embeddings import EmbeddingError
from app.services.gemini_connector import (
    _build_judge_payload,
    _extract_text,
    _parse_judgment,
    _require_https,
)
from app.services.llm_connector import LLMConnector, ZDRError, get_llm_connector
from app.services.language import clause_language
from app.services.logging_utils import get_or_create_request_id, log_llm_call
from app.services.reranking import RankedCandidate
from app.services.risk_classification import RiskClassificationError, RiskJudgment

_SCOPES = ("https://www.googleapis.com/auth/cloud-platform",)
_GENERATE_TIMEOUT = 90.0
_EMBED_TIMEOUT = 60.0
#: HTTP statuses worth retrying (quota / transient server errors).
_RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
_MAX_RETRIES = 2
_PROVIDER = "vertex_ai"


class VertexError(RuntimeError):
    """A transport/auth/protocol failure talking to Vertex AI."""

    def __init__(self, message: str, *, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


@runtime_checkable
class VertexTransport(Protocol):
    """HTTP seam for Vertex AI (POST JSON -> JSON)."""

    def post_json(
        self,
        url: str,
        payload: Mapping[str, Any],
        headers: Mapping[str, str],
        *,
        timeout: float,
    ) -> Mapping[str, Any]: ...


class RequestsVertexTransport:
    """Default :class:`VertexTransport` backed by ``requests``.

    Surfaces the Vertex error message (never the request body or headers) so a
    404 "model not found" or 403 "permission denied" is diagnosable.
    """

    def post_json(
        self,
        url: str,
        payload: Mapping[str, Any],
        headers: Mapping[str, str],
        *,
        timeout: float,
    ) -> Mapping[str, Any]:
        import requests

        try:
            resp = requests.post(url, json=payload, headers=dict(headers), timeout=timeout)
        except requests.RequestException as exc:  # pragma: no cover - network
            raise VertexError(f"Vertex AI unreachable: {type(exc).__name__}") from exc
        try:
            body = resp.json()
        except ValueError as exc:  # pragma: no cover - network
            raise VertexError(
                f"Vertex AI HTTP {resp.status_code} returned non-JSON", status=resp.status_code
            ) from exc
        if resp.status_code != 200:
            message = ""
            if isinstance(body, Mapping) and isinstance(body.get("error"), Mapping):
                message = str(body["error"].get("message", ""))[:300]
            raise VertexError(
                f"Vertex AI HTTP {resp.status_code}: {message}", status=resp.status_code
            )
        if not isinstance(body, Mapping):
            raise VertexError("Vertex AI returned an unexpected shape")
        return body


# ---------------------------------------------------------------------------
# Credentials (cached per process)
# ---------------------------------------------------------------------------

_creds_lock = threading.Lock()
_creds_cache: dict[str, Any] = {}


def _access_token(settings: Settings) -> str:
    """Return a valid OAuth access token for the configured service account."""
    import google.auth
    import google.auth.transport.requests
    from google.auth.exceptions import GoogleAuthError
    from google.oauth2 import service_account

    key_file = settings.llm.cloud_credentials_file or ""
    with _creds_lock:
        creds = _creds_cache.get(key_file)
        try:
            if creds is None:
                if key_file:
                    creds = service_account.Credentials.from_service_account_file(
                        key_file, scopes=list(_SCOPES)
                    )
                else:
                    creds, _ = google.auth.default(scopes=list(_SCOPES))
                _creds_cache[key_file] = creds
            if not creds.valid:
                creds.refresh(google.auth.transport.requests.Request())
        except (GoogleAuthError, OSError, ValueError) as exc:
            _creds_cache.pop(key_file, None)
            raise VertexError(
                "Vertex AI credentials unavailable: set GOOGLE_APPLICATION_CREDENTIALS "
                f"or LLM_CLOUD_CREDENTIALS_FILE ({type(exc).__name__})"
            ) from exc
        return str(creds.token)


def reset_credentials_cache() -> None:
    """Drop cached credentials (tests / key rotation)."""
    with _creds_lock:
        _creds_cache.clear()


# ---------------------------------------------------------------------------
# Usage extraction
# ---------------------------------------------------------------------------


def generation_usage(response: Mapping[str, Any]) -> tuple[int, int]:
    """Return ``(input_tokens, output_tokens)`` from a ``generateContent`` response.

    Output tokens include ``thoughtsTokenCount`` because Vertex bills thinking
    tokens as output. Missing fields count as zero.
    """
    meta = response.get("usageMetadata")
    if not isinstance(meta, Mapping):
        return 0, 0

    def _int(key: str) -> int:
        value = meta.get(key)
        return int(value) if isinstance(value, (int, float)) else 0

    return _int("promptTokenCount"), _int("candidatesTokenCount") + _int("thoughtsTokenCount")


def _embedding_vectors(response: Mapping[str, Any], expected: int) -> tuple[list[list[float]], int]:
    """Return the vectors and summed input token count from a ``predict`` response."""
    predictions = response.get("predictions")
    if not isinstance(predictions, list) or len(predictions) != expected:
        raise EmbeddingError("Vertex AI embedding response has wrong prediction count")
    vectors: list[list[float]] = []
    tokens = 0
    for item in predictions:
        emb = item.get("embeddings") if isinstance(item, Mapping) else None
        values = emb.get("values") if isinstance(emb, Mapping) else None
        if not isinstance(values, list) or not values:
            raise EmbeddingError("Vertex AI embedding response missing values")
        try:
            vectors.append([float(v) for v in values])
        except (TypeError, ValueError) as exc:
            raise EmbeddingError("Vertex AI embedding had non-numeric values") from exc
        stats = emb.get("statistics")
        if isinstance(stats, Mapping) and isinstance(stats.get("token_count"), (int, float)):
            tokens += int(stats["token_count"])
    return vectors, tokens


def _gemini_major(model: str) -> int | None:
    """Major version of a ``gemini-<major>[.<minor>]-...`` model name, else ``None``."""
    match = re.match(r"gemini-(\d+)", model.strip().lower())
    return int(match.group(1)) if match else None


def thinking_config(settings: Settings, model: str) -> dict[str, Any]:
    """Build the ``generationConfig.thinkingConfig`` for ``model``.

    Never sends both ``thinkingLevel`` and ``thinkingBudget`` (Vertex returns
    400 for that). Gemini 3+ is driven by the level; Gemini 2.5 and earlier
    only understand the budget. Unknown model families (``None`` major) are
    treated as Gemini 3+.
    """
    llm = settings.llm
    legacy = (_gemini_major(model) or 3) < 3
    if not llm.cloud_thinking_enabled:
        return {"thinkingBudget": 0} if legacy else {"thinkingLevel": "MINIMAL"}
    if llm.cloud_thinking_budget is not None:
        return {"thinkingBudget": llm.cloud_thinking_budget}
    if llm.cloud_thinking_level is not None and not legacy:
        return {"thinkingLevel": llm.cloud_thinking_level}
    return {"thinkingBudget": -1} if legacy else {"thinkingLevel": "MEDIUM"}


#: Instances per ``predict`` call. Vertex accepts up to 250 instances, but a
#: request also has a total-token cap, and regulation chunks can be long.
_EMBED_BATCH_SIZE = 25


# ---------------------------------------------------------------------------
# Client
# ---------------------------------------------------------------------------


class VertexAIClient:
    """Thin Vertex AI client for judgement, completion and embedding (ZDR-gated)."""

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        transport: VertexTransport | None = None,
        connector: LLMConnector | None = None,
        token_provider: Any = None,
    ) -> None:
        self._settings = settings if settings is not None else get_settings()
        self._transport = transport or RequestsVertexTransport()
        self._connector = connector or get_llm_connector(self._settings)
        # ``token_provider`` lets tests skip google-auth entirely.
        self._token_provider = token_provider or (lambda: _access_token(self._settings))

    # -- endpoint helpers --------------------------------------------------

    def _model_url(self, model: str, method: str) -> str:
        llm = self._settings.llm
        project = (llm.cloud_project or "").strip()
        if not project:
            raise VertexError("LLM_CLOUD_PROJECT is not configured")
        location = (llm.cloud_location or "global").strip()
        host = (
            "aiplatform.googleapis.com"
            if location == "global"
            else f"{location}-aiplatform.googleapis.com"
        )
        return _require_https(
            f"https://{host}/v1/projects/{project}/locations/{location}"
            f"/publishers/google/models/{model}:{method}"
        )

    def _post(self, url: str, payload: Mapping[str, Any], *, timeout: float) -> Mapping[str, Any]:
        """POST with a fresh token, retrying quota/transient errors with backoff."""
        attempt = 0
        while True:
            headers = {"Authorization": f"Bearer {self._token_provider()}"}
            try:
                return self._transport.post_json(url, payload, headers, timeout=timeout)
            except VertexError as exc:
                if exc.status not in _RETRY_STATUSES or attempt >= _MAX_RETRIES:
                    raise
                attempt += 1
                time.sleep(2.0 * attempt)

    def _log(
        self,
        *,
        request_id: str,
        model: str,
        operation: str,
        input_data: Mapping[str, Any],
        output_data: Mapping[str, Any],
        start: float,
        status: str,
        error: str | None,
        input_tokens: int,
        output_tokens: int,
    ) -> None:
        """Log the call and record its token usage; never raises."""
        if status == "success":
            token_usage.record_llm_usage(
                provider=_PROVIDER,
                model=model,
                operation=operation,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
            )
        try:
            log_llm_call(
                request_id=request_id,
                model=model,
                provider=_PROVIDER,
                operation=operation,
                input_data=dict(input_data),
                # Key names avoid "token": the log redactor masks those.
                output_data={**output_data, "usage": {"input": input_tokens, "output": output_tokens}},
                latency_ms=(time.time() - start) * 1000,
                status=status,
                error=error,
            )
        except Exception:  # noqa: BLE001 - logging never breaks the call
            pass

    # -- generation --------------------------------------------------------

    def _generate(
        self, payload: Mapping[str, Any], *, zdr_payload: str
    ) -> tuple[str, int, int]:
        model = self._settings.llm.cloud_model
        url = self._model_url(model, "generateContent")
        payload = {
            **payload,
            "generationConfig": {
                **payload.get("generationConfig", {}),
                "thinkingConfig": thinking_config(self._settings, model),
            },
        }

        def _send(_payload: object) -> Mapping[str, Any]:
            return self._post(url, payload, timeout=_GENERATE_TIMEOUT)

        response = self._connector.transmit(zdr_payload, _send)
        input_tokens, output_tokens = generation_usage(response)
        return _extract_text(response), input_tokens, output_tokens

    def judge(self, clause_text: str, evidence: list[RankedCandidate]) -> RiskJudgment:
        if not clause_text or not clause_text.strip():
            raise RiskClassificationError("cannot judge an empty clause")
        request_id = get_or_create_request_id()
        model = self._settings.llm.cloud_model
        start = time.time()
        status, error, text = "success", None, ""
        in_tok = out_tok = 0
        try:
            text, in_tok, out_tok = self._generate(
                _build_judge_payload(clause_text, evidence), zdr_payload=clause_text
            )
            judgment = _parse_judgment(text, clause_language(clause_text))
            return judgment
        except (RiskClassificationError, ZDRError) as exc:
            # ZDR blocks stay distinguishable for callers (Kebutuhan 21.2).
            status, error = "error", str(exc)
            raise
        except Exception as exc:
            status, error = "error", str(exc)
            raise RiskClassificationError(f"Vertex AI judgement failed: {exc}") from exc
        finally:
            self._log(
                request_id=request_id,
                model=model,
                operation="judge",
                input_data={"clause_text": clause_text[:200], "evidence_count": len(evidence)},
                output_data={"judgment": text[:200]} if text else {},
                start=start,
                status=status,
                error=error,
                input_tokens=in_tok,
                output_tokens=out_tok,
            )

    def complete(self, system: str, user: str, *, operation: str, zdr_payload: str) -> str:
        """Run one JSON-mode ``generateContent`` call and return the text.

        ``zdr_payload`` is the Contract_Document content the ZDR guard checks
        before transmission (Kebutuhan 21).
        """
        request_id = get_or_create_request_id()
        model = self._settings.llm.cloud_model
        payload = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": user}]}],
            "generationConfig": {"temperature": 0.2, "responseMimeType": "application/json"},
        }
        start = time.time()
        status, error, text = "success", None, ""
        in_tok = out_tok = 0
        try:
            text, in_tok, out_tok = self._generate(payload, zdr_payload=zdr_payload)
            return text
        except Exception as exc:
            status, error = "error", str(exc)
            raise
        finally:
            self._log(
                request_id=request_id,
                model=model,
                operation=operation,
                input_data={"input_length": len(user)},
                output_data={"output_preview": text[:200]} if text else {},
                start=start,
                status=status,
                error=error,
                input_tokens=in_tok,
                output_tokens=out_tok,
            )

    # -- embeddings --------------------------------------------------------

    def embed(self, texts: list[str]) -> list[list[float]]:
        if any(not t or not t.strip() for t in texts):
            raise EmbeddingError("cannot embed empty text")
        model = self._settings.llm.cloud_embedding_model
        dim = int(self._settings.llm.embedding_dim)
        try:
            url = self._model_url(model, "predict")
        except VertexError as exc:
            raise EmbeddingError(f"Vertex AI embedding failed: {exc}") from exc
        size = _EMBED_BATCH_SIZE
        out: list[list[float]] = []
        for offset in range(0, len(texts), size):
            group = texts[offset : offset + size]
            body = {
                "instances": [{"content": t} for t in group],
                "parameters": {"outputDimensionality": dim},
            }

            def _send(_payload: object, _body: dict[str, Any] = body) -> Mapping[str, Any]:
                return self._post(url, _body, timeout=_EMBED_TIMEOUT)

            request_id = get_or_create_request_id()
            start = time.time()
            status, error, tokens = "success", None, 0
            try:
                response = self._connector.transmit("\n".join(group), _send)
                vectors, tokens = _embedding_vectors(response, len(group))
                if any(len(v) != dim for v in vectors):
                    raise EmbeddingError(
                        f"Vertex AI returned vectors that are not {dim}-dimensional"
                    )
            except (EmbeddingError, ZDRError) as exc:
                status, error = "error", str(exc)
                raise
            except Exception as exc:
                status, error = "error", str(exc)
                raise EmbeddingError(f"Vertex AI embedding failed: {exc}") from exc
            finally:
                self._log(
                    request_id=request_id,
                    model=model,
                    operation="embed",
                    input_data={"texts": len(group), "total_chars": sum(map(len, group))},
                    output_data={"embedding_dimension": dim} if status == "success" else {},
                    start=start,
                    status=status,
                    error=error,
                    input_tokens=tokens,
                    output_tokens=0,
                )
            out.extend(vectors)
        return out


__all__ = [
    "RequestsVertexTransport",
    "VertexAIClient",
    "VertexError",
    "VertexTransport",
    "generation_usage",
    "reset_credentials_cache",
    "thinking_config",
]
