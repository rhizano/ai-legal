"""LLM connector with Zero-Data Retention (ZDR) enforcement (Task 19.1).

This module implements the **privacy / confidentiality guard** that every
LLM-backed provider (parsing, embedding, reranking, risk classification) must go
through before Contract_Document content leaves the process toward an *external*
large-language-model service (design.md §Kerahasiaan / ZDR; Property 21).

The guard encodes the Zero-Data Retention rule of Kebutuhan 21 structurally, so
no individual provider has to re-implement it:

- **Kebutuhan 21.1** — content may be transmitted to an external on-cloud service
  (Gemini / Vertex AI) **only** when that service's Zero-Data Retention
  configuration has been *confirmed* before transmission.
- **Kebutuhan 21.2** — if ZDR cannot be confirmed, the transmission is **blocked**:
  the guard raises :class:`ZDRTransmissionBlockedError` *before* the transmit
  callback runs, so the external call never happens and the Contract_Document is
  left in its pre-transmission state (the guard never mutates the payload).
- **Kebutuhan 21.3** — in ``on_prem`` mode the content is processed locally
  (e.g. via Ollama) and is **never** sent to any external service. The guard
  treats on-prem as a local path: it runs the provided *local* processing
  callback and refuses any attempt to route to an external service.

Design: transmit-callback, not transport
-----------------------------------------
The guard does **not** own an HTTP/gRPC client. It wraps the caller's own
transmit/processing callbacks. This keeps the connector transport-agnostic and
trivially testable offline (no live Gemini / Vertex AI / Ollama endpoint, in
line with the other provider abstractions in this package):

    connector = get_llm_connector()                 # mode from settings
    result = connector.transmit(payload, send_fn)   # on_cloud: gated by ZDR
    result = connector.process_local(payload, local_fn)  # on_prem: local only

``send_fn`` is only ever invoked when transmission is permitted; when it is
blocked the callback is not called at all, so a provider that forgets to handle
the error still does not leak content.

The decision itself (``on_cloud AND zdr_confirmed``) mirrors
:attr:`app.config.Settings.external_llm_allowed`; this module adds the *active
guard* around the transmission point and the clear, typed error contract.
"""

from __future__ import annotations

from typing import Protocol, TypeVar, runtime_checkable

from app.config import Settings, get_settings

#: Result type produced by a transmit / local-processing callback.
T = TypeVar("T")


class ZDRError(RuntimeError):
    """Base class for Zero-Data Retention enforcement failures."""


class ZDRTransmissionBlockedError(ZDRError):
    """Raised when Contract_Document transmission to an external LLM is blocked.

    Signals Kebutuhan 21.2: the external service's Zero-Data Retention could not
    be confirmed, so the System did not transmit the content. The connector
    raises this *before* invoking the transmit callback, so the external call
    never happens and the Contract_Document is preserved in its pre-transmission
    state. The message indicates that transmission was blocked.
    """


@runtime_checkable
class TransmitFn(Protocol[T]):
    """A caller-supplied callback that performs the actual external transmission.

    It receives the (unmodified) payload and returns the provider result. The
    connector only invokes it once transmission is permitted (Kebutuhan 21.1).
    """

    def __call__(self, payload: object) -> T:  # pragma: no cover - structural
        ...


@runtime_checkable
class LocalFn(Protocol[T]):
    """A caller-supplied callback that processes the payload locally (on-prem).

    Used for Kebutuhan 21.3: it must process the content without sending it to
    any external service. The connector invokes it for local processing only.
    """

    def __call__(self, payload: object) -> T:  # pragma: no cover - structural
        ...


class LLMConnector:
    """Guards Contract_Document content against non-ZDR external transmission.

    A connector is bound to the active deployment configuration and exposes two
    entry points providers use instead of calling an LLM endpoint directly:

    - :meth:`transmit` — route a payload to an *external* on-cloud service. Only
      proceeds when :attr:`external_transmission_allowed` is true (on-cloud with
      ZDR confirmed); otherwise it raises :class:`ZDRTransmissionBlockedError`
      and never calls the transmit callback (Kebutuhan 21.1, 21.2).
    - :meth:`process_local` — run local processing that never leaves the host
      (Kebutuhan 21.3). Valid in any mode; it never performs external I/O.

    The connector is intentionally stateless with respect to the payload: it
    never mutates or copies the Contract_Document content, so a blocked
    transmission leaves the document exactly as it was pre-transmission.
    """

    def __init__(self, settings: Settings | None = None) -> None:
        self._settings = settings if settings is not None else get_settings()

    @property
    def external_transmission_allowed(self) -> bool:
        """Whether Contract_Document content may be sent to an external service.

        True iff the cloud service's Zero-Data Retention has been confirmed
        (Kebutuhan 21.1). Mirrors
        :attr:`app.config.Settings.external_llm_allowed`.
        """
        return self._settings.external_llm_allowed

    def transmit(self, payload: object, send_fn: TransmitFn[T]) -> T:
        """Transmit Contract_Document ``payload`` to an external LLM, ZDR-gated.

        Enforces Kebutuhan 21.1/21.2 at the transmission point:

        - If :attr:`external_transmission_allowed` is true (on-cloud + ZDR
          confirmed), invoke ``send_fn(payload)`` and return its result — the
          only path on which the content is actually transmitted.
        - Otherwise raise :class:`ZDRTransmissionBlockedError` **without**
          calling ``send_fn``. The external call never happens, so the
          Contract_Document is preserved in its pre-transmission state.

        The payload is passed through untouched; the connector does not inspect,
        copy, or mutate the content.
        """
        if not self.external_transmission_allowed:
            raise ZDRTransmissionBlockedError(self._blocked_reason())
        return send_fn(payload)

    def process_local(self, payload: object, local_fn: LocalFn[T]) -> T:
        """Process ``payload`` locally without any external transmission.

        The on-prem path (Kebutuhan 21.3): runs ``local_fn(payload)`` in-process
        (e.g. an Ollama-served model on the same host) and returns its result.
        It performs no external I/O and is valid in any deployment mode — it is
        the mechanism by which on-prem deployments keep Contract_Document content
        off external services entirely.
        """
        return local_fn(payload)

    def _blocked_reason(self) -> str:
        """Human-readable reason the transmission was blocked (for the error)."""
        return (
            "Transmission blocked: Zero-Data Retention for the external LLM "
            "service could not be confirmed; Contract_Document content was not "
            "transmitted and is preserved in its pre-transmission state "
            "(Kebutuhan 21.2)."
        )


def get_llm_connector(settings: Settings | None = None) -> LLMConnector:
    """Return the ZDR-enforcing LLM connector for the active configuration.

    Dependency getter used by LLM-backed providers before any transmission of
    Contract_Document content. Tests and offline runs override the choice by
    passing an explicit ``settings`` or by constructing :class:`LLMConnector`
    directly, so behaviour is fully deterministic without a live endpoint.
    Mirrors :func:`app.services.embeddings.get_embedding_provider` and
    :func:`app.services.reranking.get_cross_encoder_provider`.
    """
    return LLMConnector(settings if settings is not None else get_settings())
