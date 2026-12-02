"""Tests for the ZDR-enforcing LLM connector (Task 19.1).

Covers ``app.services.llm_connector``: the Zero-Data Retention guard that gates
transmission of Contract_Document content to the external cloud LLM (Vertex AI).

Requirements under test (Kebutuhan 21):
- 21.1 — content transmitted to an external service only when ZDR confirmed.
- 21.2 — ZDR not confirmed → block transmission, return an error, preserve the
  Contract_Document in its pre-transmission state.

Environment note
----------------
No live LLM endpoint is used. The transmit / local callbacks are fakes that
record whether they were invoked and with what payload, so the guard's gating
logic runs entirely offline.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import pytest

from app.config import LLMSettings, Settings
from app.services.llm_connector import (
    LLMConnector,
    ZDRError,
    ZDRTransmissionBlockedError,
    get_llm_connector,
)


def _settings(zdr: bool) -> Settings:
    return Settings(llm=LLMSettings(zero_data_retention_confirmed=zdr))


@dataclass
class _Recorder:
    """A fake callback that records whether/how it was invoked."""

    called: bool = False
    seen_payloads: list[object] = field(default_factory=list)
    result: object = "OK"

    def __call__(self, payload: object) -> object:
        self.called = True
        self.seen_payloads.append(payload)
        return self.result


# ---------------------------------------------------------------------------
# 21.1 — ZDR confirmed → transmission permitted
# ---------------------------------------------------------------------------


def test_transmit_allowed_when_zdr_confirmed():
    connector = LLMConnector(_settings(zdr=True))
    send = _Recorder(result="model-output")

    out = connector.transmit("contract-text", send)

    assert connector.external_transmission_allowed is True
    assert send.called is True
    assert send.seen_payloads == ["contract-text"]
    assert out == "model-output"


# ---------------------------------------------------------------------------
# 21.2 — ZDR not confirmed → block, error, callback never runs, payload intact
# ---------------------------------------------------------------------------


def test_transmit_blocked_when_zdr_not_confirmed():
    connector = LLMConnector(_settings(zdr=False))
    send = _Recorder()

    with pytest.raises(ZDRTransmissionBlockedError) as exc:
        connector.transmit("contract-text", send)

    # The external call must never have happened (content not transmitted)...
    assert send.called is False
    assert send.seen_payloads == []
    # ...and the error indicates the transmission was blocked.
    assert "blocked" in str(exc.value).lower()
    assert connector.external_transmission_allowed is False


def test_blocked_transmission_preserves_payload_pretransmission():
    # The guard must not mutate the Contract_Document payload when it blocks.
    connector = LLMConnector(_settings(zdr=False))
    payload = {"contract_id": "c-1", "text": "confidential clause"}
    snapshot = dict(payload)
    send = _Recorder()

    with pytest.raises(ZDRTransmissionBlockedError):
        connector.transmit(payload, send)

    assert payload == snapshot  # unchanged, pre-transmission state preserved
    assert send.called is False


def test_blocked_error_is_zdr_error_subclass():
    # Callers may catch the broad ZDRError base class.
    connector = LLMConnector(_settings(zdr=False))
    with pytest.raises(ZDRError):
        connector.transmit("x", _Recorder())


# ---------------------------------------------------------------------------
# Local processing + getter
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("zdr", [True, False])
def test_process_local_runs_callback_without_external_io(zdr: bool):
    # Local processing runs the callback regardless of ZDR and never transmits.
    connector = LLMConnector(_settings(zdr=zdr))
    local = _Recorder(result="local-output")

    out = connector.process_local("contract-text", local)

    assert local.called is True
    assert local.seen_payloads == ["contract-text"]
    assert out == "local-output"


def test_get_llm_connector_reflects_settings():
    assert get_llm_connector(_settings(zdr=True)).external_transmission_allowed is True
    assert get_llm_connector(_settings(zdr=False)).external_transmission_allowed is False
