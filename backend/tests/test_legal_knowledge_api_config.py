"""Tests for the Legal_Knowledge_API configuration Task 7.1 slice.

Covers the service logic (``app.services.legal_knowledge_api``) and the HTTP
endpoint (``app.api.legal_knowledge_api``) for saving and validating the
Legal_Knowledge_API configuration. The default implementation targets the
**Aturan.org MCP** server (endpoint ``https://mcp.aturan.org/mcp``, API Key
Bearer authentication).

Requirements under test (Task 7.1 → Kebutuhan 3.1, 3.2)
-------------------------------------------------------
- A configuration with a well-formed endpoint + non-empty API Key is stored and
  a confirmation is returned that identifies the stored record WITHOUT echoing
  the API Key.
- An omitted endpoint defaults to ``https://mcp.aturan.org/mcp``.
- A non-well-formed endpoint is rejected without creating any record, with a
  message identifying the endpoint as the invalid part.
- An empty/missing API Key is rejected without creating any record, with a
  message identifying the API Key as the invalid part.
- Neither the response body nor the Audit_Log entry leaks the API Key value.
- Authorization: an unauthenticated request is 401; an authenticated but
  unauthorized role is 403 — and no record is created in either case.

Environment note
----------------
These tests do NOT require a live PostgreSQL instance. The config model uses
PostgreSQL-specific column types (UUID, Numeric) that SQLite cannot host, so the
service is exercised with a lightweight fake ``Session`` that records
add/flush/commit and simulates the server-generated UUID primary key on flush
(the same approach used by ``tests/test_ingestion.py``). The endpoint is driven
with ``TestClient`` using FastAPI dependency overrides for the DB session and the
auth backend, so no database is contacted.
"""

from __future__ import annotations

import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.legal_knowledge_api import router as lka_router
from app.auth import AUTH_REQUIRED_MESSAGE, get_auth_backend
from app.auth.dependencies import StaticTokenAuthBackend, build_authenticated_user
from app.db import get_db
from app.models.audit_log import AuditLog
from app.models.enums import LkaAuthMethod, UserRole
from app.models.legal_knowledge_api_config import (
    DEFAULT_AUTH_METHOD,
    DEFAULT_BATCH_MAX_ITEMS,
    DEFAULT_ENDPOINT,
    DEFAULT_MAX_RETRIES,
    DEFAULT_RATE_LIMIT_PER_SEC,
    DEFAULT_TIMEOUT_SECONDS,
    LegalKnowledgeApiConfig,
)
from app.services.legal_knowledge_api import (
    IncompleteApiKeyError,
    InvalidClientSettingError,
    InvalidEndpointError,
    LegalKnowledgeApiConfigInput,
    save_config,
    validate_api_key,
    validate_endpoint,
)

# An API Key reference value reused across tests; must never appear in a
# response body or an Audit_Log entry.
_SECRET = "vault://legal-knowledge-api/prod#api-key"

# A well-formed custom endpoint used where we want to assert a non-default value.
_CUSTOM_ENDPOINT = "https://api.legal.example.com/v1"


# ---------------------------------------------------------------------------
# Test double
# ---------------------------------------------------------------------------


class _FakeSession:
    """Records add/flush/commit and simulates server-generated UUID ids."""

    def __init__(self, *, fail_on_flush: bool = False) -> None:
        self.added: list[object] = []
        self.flushed = 0
        self.committed = 0
        self.rolled_back = 0
        self._fail_on_flush = fail_on_flush

    def add(self, obj: object) -> None:
        self.added.append(obj)

    def flush(self) -> None:
        self.flushed += 1
        if self._fail_on_flush:
            raise RuntimeError("simulated write failure")
        for obj in self.added:
            if getattr(obj, "id", None) is None:
                obj.id = uuid.uuid4()

    def commit(self) -> None:
        self.committed += 1

    def rollback(self) -> None:
        self.rolled_back += 1

    def records_of(self, cls: type) -> list[object]:
        return [o for o in self.added if isinstance(o, cls)]

    def query(self, cls: type):
        rows = [o for o in self.added if isinstance(o, cls)]
        return type("_Q", (), {"all": lambda _self: list(rows)})()

    def delete(self, obj: object) -> None:
        self.added.remove(obj)

    @property
    def audit_entries(self) -> list[AuditLog]:
        return [o for o in self.added if isinstance(o, AuditLog)]


def _config_records(session: _FakeSession) -> list[LegalKnowledgeApiConfig]:
    return session.records_of(LegalKnowledgeApiConfig)  # type: ignore[return-value]


# ===========================================================================
# Pure validation helpers
# ===========================================================================


@pytest.mark.parametrize(
    "url",
    [
        "https://mcp.aturan.org/mcp",
        "https://api.legal.example.com/v1",
        "http://localhost:8080/legal",
        "https://127.0.0.1/endpoint",
    ],
)
def test_validate_endpoint_accepts_well_formed(url):
    assert validate_endpoint(url) == url


@pytest.mark.parametrize("blank", [None, "", "   "])
def test_validate_endpoint_defaults_when_blank(blank):
    """An omitted/blank endpoint resolves to the Aturan.org MCP default (Kebutuhan 3.1)."""
    assert validate_endpoint(blank) == DEFAULT_ENDPOINT


@pytest.mark.parametrize(
    "url",
    [
        "ftp://api.example.com",  # unsupported scheme
        "api.example.com",  # no scheme
        "https://",  # no host
        "http:///path",  # empty host
        "not a url",
    ],
)
def test_validate_endpoint_rejects_malformed(url):
    with pytest.raises(InvalidEndpointError):
        validate_endpoint(url)


@pytest.mark.parametrize("value", [None, "", "   "])
def test_validate_api_key_rejects_empty(value):
    with pytest.raises(IncompleteApiKeyError):
        validate_api_key(value)


def test_validate_api_key_trims_and_returns():
    assert validate_api_key("  secret-ref  ") == "secret-ref"


# ===========================================================================
# Service-level tests — save_config
# ===========================================================================


def test_save_config_success_stores_and_confirms_without_api_key():
    """Valid config → stored record + confirmation; API Key never returned."""
    session = _FakeSession()

    result = save_config(
        session,
        config=LegalKnowledgeApiConfigInput(
            endpoint=_CUSTOM_ENDPOINT,
            api_key=_SECRET,
        ),
    )

    # Confirmation identifies the stored record and echoes the endpoint + knobs.
    assert isinstance(result.config_id, uuid.UUID)
    assert result.endpoint == _CUSTOM_ENDPOINT
    assert result.auth_method is LkaAuthMethod.API_KEY
    assert result.rate_limit_per_sec == DEFAULT_RATE_LIMIT_PER_SEC
    assert result.timeout_seconds == DEFAULT_TIMEOUT_SECONDS
    assert result.max_retries == DEFAULT_MAX_RETRIES
    assert result.batch_max_items == DEFAULT_BATCH_MAX_ITEMS

    # Exactly one configuration persisted with the secret reference stored.
    configs = _config_records(session)
    assert len(configs) == 1
    assert configs[0].endpoint == _CUSTOM_ENDPOINT
    assert configs[0].auth_method is LkaAuthMethod.API_KEY
    assert configs[0].api_key == _SECRET

    # One Audit_Log entry written and committed in the same transaction.
    assert len(session.audit_entries) == 1
    assert session.audit_entries[0].event_type == "legal_knowledge_api.config_saved"
    assert session.committed == 1


def test_save_config_defaults_endpoint_to_aturan_mcp():
    """Omitting the endpoint persists and confirms the Aturan.org MCP default."""
    session = _FakeSession()
    result = save_config(
        session,
        config=LegalKnowledgeApiConfigInput(api_key=_SECRET),
    )
    assert result.endpoint == DEFAULT_ENDPOINT
    assert _config_records(session)[0].endpoint == DEFAULT_ENDPOINT


def test_save_config_result_does_not_expose_api_key():
    """The result DTO has no attribute carrying the API Key value."""
    session = _FakeSession()
    result = save_config(
        session,
        config=LegalKnowledgeApiConfigInput(endpoint=_CUSTOM_ENDPOINT, api_key=_SECRET),
    )
    # The secret must not appear in any field of the confirmation object.
    assert _SECRET not in repr(result)
    assert not hasattr(result, "api_key")
    assert not hasattr(result, "credentials")


def test_save_config_audit_entry_omits_api_key():
    """The Audit_Log entry records the endpoint/knobs but never the API Key."""
    session = _FakeSession()
    save_config(
        session,
        config=LegalKnowledgeApiConfigInput(endpoint=_CUSTOM_ENDPOINT, api_key=_SECRET),
    )
    entry = session.audit_entries[0]
    # new_value carries only non-secret fields.
    assert entry.new_value == {
        "endpoint": _CUSTOM_ENDPOINT,
        "auth_method": DEFAULT_AUTH_METHOD.value,
        "rate_limit_per_sec": float(DEFAULT_RATE_LIMIT_PER_SEC),
        "timeout_seconds": DEFAULT_TIMEOUT_SECONDS,
        "max_retries": DEFAULT_MAX_RETRIES,
        "batch_max_items": DEFAULT_BATCH_MAX_ITEMS,
    }
    assert _SECRET not in str(entry.new_value)
    assert entry.previous_value is None


def test_save_config_accepts_optional_knobs():
    session = _FakeSession()
    result = save_config(
        session,
        config=LegalKnowledgeApiConfigInput(
            endpoint=_CUSTOM_ENDPOINT,
            api_key=_SECRET,
            rate_limit_per_sec=0.25,
            timeout_seconds=15,
            max_retries=2,
            batch_max_items=10,
        ),
    )
    assert result.rate_limit_per_sec == 0.25
    assert result.timeout_seconds == 15
    assert result.max_retries == 2
    assert result.batch_max_items == 10


def test_save_config_malformed_endpoint_creates_no_record():
    """Non-well-formed endpoint → raise, no record, no audit, no commit (Kebutuhan 3.1)."""
    session = _FakeSession()
    with pytest.raises(InvalidEndpointError):
        save_config(
            session,
            config=LegalKnowledgeApiConfigInput(endpoint="not-a-url", api_key=_SECRET),
        )
    assert session.added == []
    assert session.committed == 0


def test_save_config_empty_api_key_creates_no_record():
    """Empty API Key → raise, no record, no audit, no commit (Kebutuhan 3.1)."""
    session = _FakeSession()
    with pytest.raises(IncompleteApiKeyError):
        save_config(
            session,
            config=LegalKnowledgeApiConfigInput(endpoint=_CUSTOM_ENDPOINT, api_key="   "),
        )
    assert session.added == []
    assert session.committed == 0


@pytest.mark.parametrize(
    "kwargs",
    [
        {"rate_limit_per_sec": 0},
        {"rate_limit_per_sec": 1.5},
        {"timeout_seconds": 0},
        {"timeout_seconds": 31},
        {"max_retries": -1},
        {"max_retries": 4},
        {"batch_max_items": 0},
        {"batch_max_items": 21},
    ],
)
def test_save_config_out_of_range_knob_creates_no_record(kwargs):
    session = _FakeSession()
    with pytest.raises(InvalidClientSettingError):
        save_config(
            session,
            config=LegalKnowledgeApiConfigInput(
                endpoint=_CUSTOM_ENDPOINT,
                api_key=_SECRET,
                **kwargs,
            ),
        )
    assert session.added == []
    assert session.committed == 0


# ===========================================================================
# Endpoint tests (TestClient + dependency overrides)
# ===========================================================================


@pytest.fixture
def api():
    """A minimal app mounting only the Legal_Knowledge_API router."""
    session = _FakeSession()

    backend = StaticTokenAuthBackend()
    backend.register(
        "co-token",
        build_authenticated_user(
            auth_identity="co@corp",
            roles=[UserRole.LEGAL_OFFICER],
            user_id=str(uuid.uuid4()),
        ),
    )
    backend.register(
        "unauthorized-token",
        build_authenticated_user(
            auth_identity="biz@corp",
            roles=[UserRole.BUSINESS_PROCUREMENT],
        ),
    )

    app = FastAPI()
    app.include_router(lka_router)
    app.dependency_overrides[get_db] = lambda: session
    app.dependency_overrides[get_auth_backend] = lambda: backend

    client = TestClient(app)
    return client, session


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


_CONFIG_PATH = "/integrations/legal-knowledge-api/config"


def test_endpoint_save_config_success_returns_id_no_api_key(api):
    client, session = api
    resp = client.post(
        _CONFIG_PATH,
        headers=_auth("co-token"),
        json={
            "endpoint": _CUSTOM_ENDPOINT,
            "api_key": _SECRET,
        },
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    uuid.UUID(body["config_id"])
    assert body["endpoint"] == _CUSTOM_ENDPOINT
    assert body["auth_method"] == DEFAULT_AUTH_METHOD.value
    assert body["rate_limit_per_sec"] == DEFAULT_RATE_LIMIT_PER_SEC
    assert body["timeout_seconds"] == DEFAULT_TIMEOUT_SECONDS
    assert body["max_retries"] == DEFAULT_MAX_RETRIES
    assert body["batch_max_items"] == DEFAULT_BATCH_MAX_ITEMS

    # API Key must not appear anywhere in the response.
    assert "api_key" not in body
    assert "credentials" not in body
    assert _SECRET not in resp.text

    # Exactly one config persisted.
    assert len(_config_records(session)) == 1


def test_endpoint_save_config_defaults_endpoint(api):
    client, session = api
    resp = client.post(
        _CONFIG_PATH,
        headers=_auth("co-token"),
        json={"api_key": _SECRET},
    )
    assert resp.status_code == 201, resp.text
    assert resp.json()["endpoint"] == DEFAULT_ENDPOINT


def test_endpoint_malformed_endpoint_422_no_record(api):
    client, session = api
    resp = client.post(
        _CONFIG_PATH,
        headers=_auth("co-token"),
        json={"endpoint": "ftp://api.example.com", "api_key": _SECRET},
    )
    assert resp.status_code == 422, resp.text
    # Message identifies the endpoint as the invalid part.
    assert "Endpoint" in resp.json()["detail"]
    assert _config_records(session) == []


def test_endpoint_empty_api_key_422_no_record(api):
    client, session = api
    resp = client.post(
        _CONFIG_PATH,
        headers=_auth("co-token"),
        json={"endpoint": _CUSTOM_ENDPOINT, "api_key": ""},
    )
    assert resp.status_code == 422, resp.text
    assert "API Key" in resp.json()["detail"]
    assert _config_records(session) == []


def test_endpoint_requires_authentication(api):
    client, session = api
    resp = client.post(
        _CONFIG_PATH,
        json={"endpoint": _CUSTOM_ENDPOINT, "api_key": _SECRET},
    )
    assert resp.status_code == 401
    assert resp.json()["detail"] == AUTH_REQUIRED_MESSAGE
    assert _config_records(session) == []


def test_endpoint_rejects_unauthorized_role_403(api):
    client, session = api
    resp = client.post(
        _CONFIG_PATH,
        headers=_auth("unauthorized-token"),
        json={"endpoint": _CUSTOM_ENDPOINT, "api_key": _SECRET},
    )
    assert resp.status_code == 403
    assert _config_records(session) == []


# ===========================================================================
# GET /config — read-only view (never the API key)
# ===========================================================================


def test_endpoint_get_config_when_configured(api, monkeypatch):
    client, _session = api
    import app.api.legal_knowledge_api as endpoint_mod
    from app.services.legal_knowledge_api import LegalKnowledgeApiConfigView

    view = LegalKnowledgeApiConfigView(
        configured=True,
        config_id=uuid.uuid4(),
        endpoint=_CUSTOM_ENDPOINT,
        auth_method="api_key",
        has_api_key=True,
        rate_limit_per_sec=1.0,
        timeout_seconds=30,
        max_retries=3,
        batch_max_items=20,
    )
    monkeypatch.setattr(endpoint_mod, "get_active_config", lambda db: view)

    resp = client.get(_CONFIG_PATH, headers=_auth("co-token"))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["configured"] is True
    assert body["endpoint"] == _CUSTOM_ENDPOINT
    assert body["has_api_key"] is True
    # The secret value must never appear in the view.
    assert "api_key" not in body
    assert _SECRET not in resp.text


def test_endpoint_get_config_when_not_configured(api, monkeypatch):
    client, _session = api
    import app.api.legal_knowledge_api as endpoint_mod
    from app.services.legal_knowledge_api import LegalKnowledgeApiConfigView

    monkeypatch.setattr(
        endpoint_mod,
        "get_active_config",
        lambda db: LegalKnowledgeApiConfigView(configured=False),
    )
    resp = client.get(_CONFIG_PATH, headers=_auth("co-token"))
    assert resp.status_code == 200, resp.text
    assert resp.json()["configured"] is False


def test_endpoint_get_config_requires_authentication(api):
    client, _session = api
    resp = client.get(_CONFIG_PATH)
    assert resp.status_code == 401


def test_endpoint_get_config_forbidden_for_unauthorized_role(api):
    client, _session = api
    resp = client.get(_CONFIG_PATH, headers=_auth("unauthorized-token"))
    assert resp.status_code == 403


def test_saving_again_overwrites_the_single_config_row():
    # Readers take "the first row by id"; with several rows a new API key could
    # be ignored, so a save must keep exactly one row holding the latest key.
    session = _FakeSession()
    save_config(session, config=LegalKnowledgeApiConfigInput(api_key="old-key"))
    save_config(session, config=LegalKnowledgeApiConfigInput(api_key="new-key"))
    rows = session.records_of(LegalKnowledgeApiConfig)
    assert len(rows) == 1
    assert rows[0].api_key == "new-key"
