"""Legal_Knowledge_API Integration — configuration & validation (Kebutuhan 3.1).

Implements the Task 7.1 slice of the *Legal_Knowledge_API Integration* component
(design.md §3 "Legal_Knowledge_API Integration — Aturan.org MCP"): validate and
persist the configuration the System uses to call the external legal-knowledge
service. In the default implementation that service is the **Aturan.org MCP**
server (MCP over Streamable HTTP at ``https://mcp.aturan.org/mcp``, authenticated
with an API Key sent as ``Authorization: Bearer <API_KEY>``).

Scope (Task 7.1 only)
---------------------
This module covers **configuration & validation** exclusively:

- Validate that ``endpoint`` is a *well-formed* http/https URL (default
  ``https://mcp.aturan.org/mcp``) and that ``api_key`` is *non-empty*.
- On success: persist a :class:`~app.models.legal_knowledge_api_config.LegalKnowledgeApiConfig`
  and return a confirmation carrying the configuration id and endpoint — **never
  the API Key** — plus one Audit_Log entry (without the API Key value).
- On failure: **reject without persisting anything** with a 422 and an error
  that identifies the invalid part (endpoint vs. api_key) (Kebutuhan 3.1).

The MCP transport client + five MCP_Tool wrappers are Task 7.2; result storage /
dedup / the sync cycle is Task 7.3 — neither is implemented here.

Security note
-------------
``api_key`` is treated as a **secret reference**, not a plaintext secret. In a
production deployment this should be a handle into a secret manager / vault
(e.g. a vault path or KMS key id); the MVP stores a string column, but this
service never logs the API Key value and never returns it in a response or an
Audit_Log entry (Kebutuhan 3.1, 3.2). See
:class:`LegalKnowledgeApiConfig` for the column-level note.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from urllib.parse import urlsplit

from sqlalchemy.orm import Session

from app.auth.authorization import AuthenticatedUser
from app.models.enums import LkaAuthMethod, UserRole
from app.models.legal_knowledge_api_config import (
    DEFAULT_AUTH_METHOD,
    DEFAULT_BATCH_MAX_ITEMS,
    DEFAULT_ENDPOINT,
    DEFAULT_MAX_RETRIES,
    DEFAULT_RATE_LIMIT_PER_SEC,
    DEFAULT_TIMEOUT_SECONDS,
    MAX_BATCH_MAX_ITEMS,
    LegalKnowledgeApiConfig,
)
from app.services.audit_log import Actor, AuditLogEntry, append

# The URL schemes accepted for a Legal_Knowledge_API endpoint. The Aturan.org
# MCP server is reached over Streamable HTTP, so only http/https are well-formed.
_ALLOWED_SCHEMES: frozenset[str] = frozenset({"http", "https"})

# Audit event emitted when a configuration is saved (Kebutuhan 3.1). The entry
# records the endpoint and resilience knobs only — never the API Key value.
_CONFIG_SAVED_EVENT = "legal_knowledge_api.config_saved"


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class LegalKnowledgeApiConfigError(Exception):
    """Base class for Legal_Knowledge_API configuration failures."""


class InvalidEndpointError(LegalKnowledgeApiConfigError):
    """Raised when the endpoint is not a well-formed http/https URL (Kebutuhan 3.1).

    Carries the offending value so the API layer can return a message that
    identifies the invalid part (the endpoint) without persisting anything. The
    message names *which* part is invalid, per the requirement.
    """

    def __init__(self, value: str, detail: str) -> None:
        self.value = value
        self.detail = detail
        super().__init__(
            f"Endpoint tidak valid: {detail} "
            "(harus berupa URL http/https yang well-formed dengan host yang valid)."
        )


class IncompleteApiKeyError(LegalKnowledgeApiConfigError):
    """Raised when the API Key is missing or empty (Kebutuhan 3.1).

    The System rejects the configuration without persisting it and identifies
    the invalid part (the API Key) in the message.
    """

    def __init__(self) -> None:
        super().__init__(
            "API Key tidak lengkap: API Key wajib diisi (tidak boleh kosong)."
        )


class InvalidClientSettingError(LegalKnowledgeApiConfigError):
    """Raised when an optional client knob is outside its allowed range.

    The model enforces CHECK constraints (0 < rate_limit_per_sec ≤ 1;
    0 < timeout ≤ 30; 0 ≤ max_retries ≤ 3; 0 < batch_max_items ≤ 20). Validating
    here lets the API return a precise message and guarantees no record is
    written for an out-of-range value, rather than surfacing a database
    integrity error.
    """

    def __init__(self, field_name: str, detail: str) -> None:
        self.field_name = field_name
        self.detail = detail
        super().__init__(f"Nilai {field_name} tidak valid: {detail}.")


# ---------------------------------------------------------------------------
# Input / output DTOs
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class LegalKnowledgeApiConfigInput:
    """Configuration supplied when saving the Legal_Knowledge_API config.

    - ``endpoint`` — the Aturan.org MCP URL; must be a well-formed http/https
      URL with a valid host. When omitted the default
      (``https://mcp.aturan.org/mcp``) applies (Kebutuhan 3.1).
    - ``api_key`` — a **secret reference** (not a plaintext key); must be
      non-empty (Kebutuhan 3.1, 3.2).
    - ``rate_limit_per_sec`` / ``timeout_seconds`` / ``max_retries`` /
      ``batch_max_items`` — optional client knobs; when omitted the model
      defaults apply (≤1 call/sec → 1.0, 30 s timeout, 3 retries, 20 batch
      items).
    """

    endpoint: str | None = None
    api_key: str | None = None
    rate_limit_per_sec: float | None = None
    timeout_seconds: int | None = None
    max_retries: int | None = None
    batch_max_items: int | None = None


@dataclass(frozen=True, slots=True)
class LegalKnowledgeApiConfigResult:
    """Confirmation returned after saving the configuration (Kebutuhan 3.1).

    Carries the stored configuration id, the normalised endpoint, and the
    effective client knobs. It deliberately does **not** include the API Key
    value — the API Key is never returned.
    """

    config_id: uuid.UUID
    endpoint: str
    auth_method: LkaAuthMethod
    rate_limit_per_sec: float
    timeout_seconds: int
    max_retries: int
    batch_max_items: int


# ---------------------------------------------------------------------------
# Validation helpers
# ---------------------------------------------------------------------------


def validate_endpoint(raw: str | None) -> str:
    """Validate and normalise a Legal_Knowledge_API endpoint URL (Kebutuhan 3.1).

    A well-formed endpoint must:

    - use the ``http`` or ``https`` scheme, and
    - carry a non-empty host.

    When ``raw`` is ``None`` or blank the default Aturan.org MCP endpoint
    (``https://mcp.aturan.org/mcp``) is substituted and returned. Returns the
    trimmed URL on success. Raises :class:`InvalidEndpointError` (identifying the
    endpoint as the invalid part) for a non-blank but malformed value — the
    caller then rejects the configuration without persisting anything.
    """
    if raw is None or not raw.strip():
        return DEFAULT_ENDPOINT
    value = raw.strip()

    try:
        parts = urlsplit(value)
    except ValueError as exc:  # pragma: no cover - urlsplit rarely raises
        raise InvalidEndpointError(value, f"URL tidak dapat diparse: {exc}") from exc

    scheme = parts.scheme.lower()
    if scheme not in _ALLOWED_SCHEMES:
        raise InvalidEndpointError(
            value,
            f"skema {scheme or 'kosong'!r} tidak didukung "
            f"(gunakan {', '.join(sorted(_ALLOWED_SCHEMES))})",
        )

    # ``hostname`` is None/empty when the authority is missing (e.g.
    # "http:///path" or "http://:8080"). A valid endpoint needs a real host.
    if not parts.hostname:
        raise InvalidEndpointError(value, "host tidak ada")

    return value


def validate_api_key(raw: str | None) -> str:
    """Validate the API Key is non-empty (Kebutuhan 3.1, 3.2).

    Returns the trimmed API Key reference on success. Raises
    :class:`IncompleteApiKeyError` when missing/empty — the caller then rejects
    the configuration without persisting anything. The value itself is never
    logged.
    """
    if raw is None or not raw.strip():
        raise IncompleteApiKeyError()
    return raw.strip()


def _resolve_rate_limit(raw: float | None) -> float:
    if raw is None:
        return DEFAULT_RATE_LIMIT_PER_SEC
    if raw <= 0 or raw > 1:
        raise InvalidClientSettingError(
            "rate_limit_per_sec", "harus di antara >0 dan 1 pemanggilan per detik"
        )
    return float(raw)


def _resolve_timeout(raw: int | None) -> int:
    if raw is None:
        return DEFAULT_TIMEOUT_SECONDS
    if raw <= 0 or raw > 30:
        raise InvalidClientSettingError(
            "timeout_seconds", "harus di antara 1 dan 30 detik"
        )
    return int(raw)


def _resolve_max_retries(raw: int | None) -> int:
    if raw is None:
        return DEFAULT_MAX_RETRIES
    if raw < 0 or raw > 3:
        raise InvalidClientSettingError("max_retries", "harus di antara 0 dan 3")
    return int(raw)


def _resolve_batch_max_items(raw: int | None) -> int:
    if raw is None:
        return DEFAULT_BATCH_MAX_ITEMS
    if raw <= 0 or raw > MAX_BATCH_MAX_ITEMS:
        raise InvalidClientSettingError(
            "batch_max_items", f"harus di antara 1 dan {MAX_BATCH_MAX_ITEMS}"
        )
    return int(raw)


def _actor_for(user: AuthenticatedUser | None) -> Actor:
    """Build an Audit_Log :class:`Actor` from the acting user.

    Mirrors the Ingestion_Engine helper: uses the user's id (when it parses as a
    UUID) and first held role, falling back to a component actor so the
    configuration event is always attributable.
    """
    if user is None:
        return Actor(component="Legal_Knowledge_API")

    user_uuid: uuid.UUID | None = None
    if user.user_id is not None:
        try:
            user_uuid = uuid.UUID(str(user.user_id))
        except (ValueError, TypeError):
            user_uuid = None

    role: UserRole | None = next(iter(user.roles), None)
    if user_uuid is None and role is None:
        return Actor(component="Legal_Knowledge_API")
    return Actor(user_id=user_uuid, role=role)


# ---------------------------------------------------------------------------
# Service entry point
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class LegalKnowledgeApiConfigView:
    """Read-only view of the stored configuration (Kebutuhan 3.1, 3.2).

    Carries the endpoint and non-secret client knobs plus a ``configured`` flag
    and whether an API key is present (``has_api_key``) — but NEVER the API key
    value itself (Kebutuhan 3.2).
    """

    configured: bool
    config_id: uuid.UUID | None = None
    endpoint: str | None = None
    auth_method: str | None = None
    has_api_key: bool = False
    rate_limit_per_sec: float | None = None
    timeout_seconds: int | None = None
    max_retries: int | None = None
    batch_max_items: int | None = None


def get_active_config(session: Session) -> LegalKnowledgeApiConfigView:
    """Return a read-only view of the stored Legal_Knowledge_API config.

    Returns ``configured=False`` when none is stored yet. The API key value is
    never included — only ``has_api_key`` (Kebutuhan 3.2).
    """
    record = (
        session.query(LegalKnowledgeApiConfig)
        .order_by(LegalKnowledgeApiConfig.id)
        .first()
    )
    if record is None:
        return LegalKnowledgeApiConfigView(configured=False)
    return LegalKnowledgeApiConfigView(
        configured=True,
        config_id=record.id,
        endpoint=record.endpoint,
        auth_method=(
            record.auth_method.value
            if hasattr(record.auth_method, "value")
            else str(record.auth_method)
        ),
        has_api_key=bool(record.api_key),
        rate_limit_per_sec=float(record.rate_limit_per_sec),
        timeout_seconds=int(record.timeout_seconds),
        max_retries=int(record.max_retries),
        batch_max_items=int(record.batch_max_items),
    )


def save_config(
    session: Session,
    *,
    config: LegalKnowledgeApiConfigInput,
    user: AuthenticatedUser | None = None,
) -> LegalKnowledgeApiConfigResult:
    """Validate and persist a Legal_Knowledge_API configuration (Kebutuhan 3.1).

    Steps, in order:

    1. Validate the endpoint is a well-formed http/https URL with a valid host
       (defaulting to the Aturan.org MCP endpoint when omitted) and that the
       API Key is non-empty. Any failure raises *before* any write, so **no
       record is persisted** and the error identifies the invalid part (endpoint
       vs. api_key) (Kebutuhan 3.1).
    2. Resolve the optional client knobs (rate_limit_per_sec / timeout_seconds /
       max_retries / batch_max_items), applying the model defaults and
       range-validating them so an out-of-range value is rejected cleanly before
       any write.
    3. Persist the :class:`LegalKnowledgeApiConfig` (API Key stored as a secret
       reference, ``auth_method`` = api_key) and append one Audit_Log entry that
       records the endpoint and knobs — **never the API Key** — in the same
       transaction, committing both atomically. If the audit write fails the
       transaction is rolled back and nothing is persisted.

    Returns a :class:`LegalKnowledgeApiConfigResult` carrying the stored id and
    endpoint; the API Key is never returned.
    """
    # 1. Validate first — reject without persisting anything on any failure.
    endpoint = validate_endpoint(config.endpoint)
    api_key = validate_api_key(config.api_key)

    # 2. Resolve + range-validate the optional client knobs.
    rate_limit_per_sec = _resolve_rate_limit(config.rate_limit_per_sec)
    timeout_seconds = _resolve_timeout(config.timeout_seconds)
    max_retries = _resolve_max_retries(config.max_retries)
    batch_max_items = _resolve_batch_max_items(config.batch_max_items)

    # 3. Persist the record and record the event atomically. There is exactly
    #    one active configuration: saving overwrites it (and removes any older
    #    duplicates). Readers pick "the first row by id"; with several rows that
    #    is an arbitrary UUID order, so a newly saved API key could be ignored.
    existing = session.query(LegalKnowledgeApiConfig).all()
    if existing:
        record = existing[0]
        for stale in existing[1:]:
            session.delete(stale)
        record.endpoint = endpoint
        record.auth_method = DEFAULT_AUTH_METHOD
        record.api_key = api_key  # secret reference — never logged/returned
        record.rate_limit_per_sec = rate_limit_per_sec
        record.timeout_seconds = timeout_seconds
        record.max_retries = max_retries
        record.batch_max_items = batch_max_items
    else:
        record = LegalKnowledgeApiConfig(
            endpoint=endpoint,
            auth_method=DEFAULT_AUTH_METHOD,
            api_key=api_key,  # secret reference — never logged/returned
            rate_limit_per_sec=rate_limit_per_sec,
            timeout_seconds=timeout_seconds,
            max_retries=max_retries,
            batch_max_items=batch_max_items,
        )
        session.add(record)
    session.flush()  # obtain the server-generated id

    # The audit entry intentionally omits the API Key value (Kebutuhan 3.1,
    # 3.2, 22). Only the endpoint and non-secret knobs are recorded.
    append(
        session,
        AuditLogEntry(
            event_type=_CONFIG_SAVED_EVENT,
            actor=_actor_for(user),
            resource_ref=f"legal_knowledge_api_config:{record.id}",
            new_value={
                "endpoint": endpoint,
                "auth_method": DEFAULT_AUTH_METHOD.value,
                "rate_limit_per_sec": float(rate_limit_per_sec),
                "timeout_seconds": timeout_seconds,
                "max_retries": max_retries,
                "batch_max_items": batch_max_items,
            },
        ),
    )
    session.commit()

    return LegalKnowledgeApiConfigResult(
        config_id=record.id,
        endpoint=endpoint,
        auth_method=DEFAULT_AUTH_METHOD,
        rate_limit_per_sec=float(rate_limit_per_sec),
        timeout_seconds=timeout_seconds,
        max_retries=max_retries,
        batch_max_items=batch_max_items,
    )


def seed_config_if_empty(session: Session, *, config: LegalKnowledgeApiConfigInput) -> bool:
    """Save ``config`` only when no Legal_Knowledge_API config exists yet.

    Used at startup to load the ``.env`` settings into a fresh database. Once a
    row exists (saved on the Configuration page or seeded earlier), this does
    nothing, so the stored row keeps precedence over ``.env``. Returns True when
    a row was written.
    """
    if session.query(LegalKnowledgeApiConfig.id).first() is not None:
        return False
    save_config(session, config=config)
    return True


__all__ = [
    "IncompleteApiKeyError",
    "InvalidClientSettingError",
    "InvalidEndpointError",
    "LegalKnowledgeApiConfigError",
    "LegalKnowledgeApiConfigInput",
    "LegalKnowledgeApiConfigResult",
    "LegalKnowledgeApiConfigView",
    "get_active_config",
    "save_config",
    "seed_config_if_empty",
    "validate_api_key",
    "validate_endpoint",
]
