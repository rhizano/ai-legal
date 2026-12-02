"""ORM model for Legal_Knowledge_API Config (Kebutuhan 3).

Stored configuration for the Legal_Knowledge_API client, whose default
implementation is served by the **Aturan.org MCP** server (MCP over Streamable
HTTP at ``https://mcp.aturan.org/mcp``, authenticated with an API Key sent as
``Authorization: Bearer <API_KEY>``). See design.md §3 "Legal_Knowledge_API
Integration — Aturan.org MCP" and the "Legal_Knowledge_API Config" data model.

Holds the endpoint URL, the authentication method, a reference to the API Key,
and the client resilience knobs.

Security note: ``api_key`` holds a *reference* to a securely managed secret
(e.g. a secret-manager key / vault path), not a plaintext secret. For the MVP
this is a ``String`` column, but callers MUST populate it with a secret
reference rather than the raw key; plaintext storage is to be avoided. The API
Key value is never echoed back in a response and never written to a log or the
Audit_Log (Kebutuhan 3.1, 3.2).

Defaults follow the design: ``rate_limit_per_sec`` ≤ 1 call per second per
account (default 1.0, where one batch call counts as one slot), ``timeout_seconds``
default 30, ``max_retries`` default 3, ``batch_max_items`` ≤ 20 (default 20).
"""

from __future__ import annotations

from sqlalchemy import CheckConstraint, Integer, Numeric, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.models.enums import LKA_AUTH_METHOD_ENUM, LkaAuthMethod
from app.models.mixins import UUIDPrimaryKeyMixin

#: Default endpoint for the Aturan.org MCP server (Kebutuhan 3.1).
DEFAULT_ENDPOINT = "https://mcp.aturan.org/mcp"
#: Default authentication method — API Key Bearer (Kebutuhan 3.2).
DEFAULT_AUTH_METHOD = LkaAuthMethod.API_KEY
#: Default calls/second (≤ 1 call per second per account, Kebutuhan 3.8).
DEFAULT_RATE_LIMIT_PER_SEC = 1.0
#: Default request timeout in seconds (≤ 30 seconds, Kebutuhan 3.8).
DEFAULT_TIMEOUT_SECONDS = 30
#: Default maximum retries (≤ 3, Kebutuhan 3.10).
DEFAULT_MAX_RETRIES = 3
#: Default / maximum items per ``baca_isi_pasal_batch`` call (≤ 20, Kebutuhan 3.6).
DEFAULT_BATCH_MAX_ITEMS = 20
#: Hard upper bound for ``batch_max_items`` (Aturan.org MCP batch cap, Kebutuhan 3.6).
MAX_BATCH_MAX_ITEMS = 20

#: Backward-compatibility alias for the rate-limit default. The in-progress MCP
#: client slice (Task 7.2) still imports ``DEFAULT_RATE_LIMIT_RPS``; it is kept
#: pointing at :data:`DEFAULT_RATE_LIMIT_PER_SEC` so that module keeps importing
#: until Task 7.2 is re-scoped onto the per-second config. New code should use
#: :data:`DEFAULT_RATE_LIMIT_PER_SEC`.
DEFAULT_RATE_LIMIT_RPS = DEFAULT_RATE_LIMIT_PER_SEC


class LegalKnowledgeApiConfig(UUIDPrimaryKeyMixin, Base):
    """Configuration record for the Legal_Knowledge_API (Aturan.org MCP) client."""

    __tablename__ = "legal_knowledge_api_configs"
    __table_args__ = (
        CheckConstraint(
            "rate_limit_per_sec > 0 AND rate_limit_per_sec <= 1",
            name="ck_lka_config_rate_limit_range",
        ),
        CheckConstraint(
            "timeout_seconds > 0 AND timeout_seconds <= 30",
            name="ck_lka_config_timeout_range",
        ),
        CheckConstraint(
            "max_retries >= 0 AND max_retries <= 3",
            name="ck_lka_config_max_retries_range",
        ),
        CheckConstraint(
            "batch_max_items > 0 AND batch_max_items <= 20",
            name="ck_lka_config_batch_max_items_range",
        ),
    )

    # Well-formed URL (validated at the application layer, Kebutuhan 3.1);
    # defaults to the Aturan.org MCP endpoint.
    endpoint: Mapped[str] = mapped_column(
        String,
        nullable=False,
        default=DEFAULT_ENDPOINT,
        server_default=DEFAULT_ENDPOINT,
    )
    # Authentication method; API Key Bearer is the only supported value today.
    auth_method: Mapped[LkaAuthMethod] = mapped_column(
        LKA_AUTH_METHOD_ENUM,
        nullable=False,
        default=DEFAULT_AUTH_METHOD,
        server_default=DEFAULT_AUTH_METHOD.value,
    )
    # Reference to a securely stored secret — NOT a plaintext API Key. Sent as
    # ``Authorization: Bearer <API_KEY>`` by the client; never logged/returned.
    api_key: Mapped[str] = mapped_column(String, nullable=False)

    rate_limit_per_sec: Mapped[float] = mapped_column(
        Numeric(6, 3),
        nullable=False,
        default=DEFAULT_RATE_LIMIT_PER_SEC,
        server_default=str(DEFAULT_RATE_LIMIT_PER_SEC),
    )
    timeout_seconds: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=DEFAULT_TIMEOUT_SECONDS,
        server_default=str(DEFAULT_TIMEOUT_SECONDS),
    )
    max_retries: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=DEFAULT_MAX_RETRIES,
        server_default=str(DEFAULT_MAX_RETRIES),
    )
    batch_max_items: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=DEFAULT_BATCH_MAX_ITEMS,
        server_default=str(DEFAULT_BATCH_MAX_ITEMS),
    )
