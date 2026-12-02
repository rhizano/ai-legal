"""Application configuration module.

Centralizes environment-driven configuration for the Legal Document Review
system. Deployment is cloud-only (Requirement 21):

- LLM, embedding and multimodal parsing all use Google Vertex AI.
- Contract content transmission to these providers is gated by Zero-Data
  Retention (ZDR) confirmation (Requirement 21.1/21.2).
- Legal knowledge API uses Aturan.org MCP exclusively (Requirement 3).

The enforcement of these guarantees lives in the LLM connector (Task 19); this
module only models the configuration and exposes convenience accessors.
"""

from __future__ import annotations

from enum import StrEnum
from functools import lru_cache
from typing import Literal

from pydantic import Field, PostgresDsn, computed_field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Environment(StrEnum):
    """Runtime environment."""

    DEVELOPMENT = "development"
    TESTING = "testing"
    STAGING = "staging"
    PRODUCTION = "production"


class DatabaseSettings(BaseSettings):
    """PostgreSQL connection settings (shared DB hosts pgvector + relational data)."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_prefix="DB_",
        extra="ignore",
    )

    host: str = "localhost"
    port: int = 5432
    user: str = "postgres"
    password: str = "postgres"
    name: str = "legal_review"
    # SQLAlchemy driver; psycopg (v3) by default.
    driver: str = "postgresql+psycopg"
    echo: bool = False
    pool_size: int = 5
    max_overflow: int = 10

    @computed_field  # type: ignore[prop-decorator]
    @property
    def url(self) -> str:
        """Full SQLAlchemy connection URL."""
        return str(
            PostgresDsn.build(
                scheme=self.driver,
                username=self.user,
                password=self.password,
                host=self.host,
                port=self.port,
                path=self.name,
            )
        )


class LLMSettings(BaseSettings):
    """Vertex AI (LLM + embedding), parsing and Aturan.org MCP configuration."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_prefix="LLM_",
        extra="ignore",
    )

    # --- Vertex AI (managed GCP; cloud) -----------------------------------
    # LLM judgement/amendment (generateContent) and embeddings (predict).
    cloud_project: str | None = None
    # "global" serves the current Gemini models; a regional location
    # (e.g. "us-central1") uses the regional endpoint instead.
    cloud_location: str = "global"
    cloud_model: str = "gemini-3.5-flash-lite"
    # Multilingual model (contracts and regulations are in Bahasa Indonesia).
    # Changing it requires re-indexing: stored vectors must come from the same
    # model as query vectors.
    cloud_embedding_model: str = "gemini-embedding-001"
    # Service-account JSON key. When unset, Application Default Credentials are
    # used (GOOGLE_APPLICATION_CREDENTIALS). Keep the key file out of git.
    cloud_credentials_file: str | None = None
    # Multimodal model used for layout-aware parsing + OCR of Contract_Document
    # pages (Kebutuhan 8.1–8.4). Only used when multimodal_parser_enabled=true.
    cloud_parser_model: str = "gemini-3.5-flash-lite"

    # --- Vertex AI thinking (reasoning) mode ------------------------------
    # Applied to every generateContent call (judge + amendment). Thinking
    # tokens are billed as output and counted in the Dashboard output total.
    # - disabled: thinking is explicitly turned off (Gemini 3+: level MINIMAL,
    #   Gemini 2.5: budget 0), because model defaults differ (e.g.
    #   gemini-3-flash-preview defaults to HIGH).
    # - enabled: uses cloud_thinking_budget if set, else cloud_thinking_level,
    #   else MEDIUM (Gemini 3+) / dynamic budget -1 (Gemini 2.5).
    cloud_thinking_enabled: bool = False
    # Thinking token budget: -1 = dynamic, or 1..32768. Google deprecates the
    # budget for Gemini 3+ in favour of the level and warns it can cause
    # intermittent HTTP 400; it works on gemini-3.1-flash-lite but is ignored by
    # gemini-3.5-flash-lite (0 thought tokens), so use the level there.
    cloud_thinking_budget: int | None = None
    # Thinking level for Gemini 3+: MINIMAL | LOW | MEDIUM | HIGH. Cannot be
    # combined with cloud_thinking_budget (Vertex rejects both together).
    cloud_thinking_level: Literal["MINIMAL", "LOW", "MEDIUM", "HIGH"] | None = None

    @field_validator("cloud_thinking_budget", "cloud_thinking_level", mode="before")
    @classmethod
    def _blank_is_none(cls, value: object) -> object:
        """Treat an empty env value (``LLM_CLOUD_THINKING_BUDGET=``) as unset."""
        if isinstance(value, str):
            value = value.strip()
            if not value:
                return None
        return value

    @field_validator("cloud_thinking_level", mode="before")
    @classmethod
    def _upper_level(cls, value: object) -> object:
        return value.upper() if isinstance(value, str) else value

    @model_validator(mode="after")
    def _check_thinking(self) -> LLMSettings:
        budget = self.cloud_thinking_budget
        if budget is not None and budget != -1 and not 1 <= budget <= 32768:
            raise ValueError(
                "LLM_CLOUD_THINKING_BUDGET must be -1 (dynamic) or 1..32768; "
                "to turn thinking off set LLM_CLOUD_THINKING_ENABLED=false"
            )
        if budget is not None and self.cloud_thinking_level is not None:
            raise ValueError(
                "Set either LLM_CLOUD_THINKING_BUDGET or LLM_CLOUD_THINKING_LEVEL, "
                "not both (Vertex AI rejects them together)"
            )
        return self

    # Dense-embedding dimensionality for the Hybrid_Search_Index pgvector
    # column (Requirement 5.5). Sent to Vertex as outputDimensionality; must
    # match the stored vectors.
    embedding_dim: int = 768

    # Whether Vertex AI Zero-Data Retention has been confirmed. Contract
    # content is never sent while this is False (Requirement 21.1/21.2).
    zero_data_retention_confirmed: bool = False

    # Contract parsing / OCR tuning (Kebutuhan 8.1–8.4).
    # Target parsing deadline per Contract_Document; the design permits ≤60 s.
    parse_timeout_seconds: int = 60
    # OCR confidence threshold (percent). A parsed page whose OCR confidence is
    # strictly below this is flagged low-confidence (Kebutuhan 8.4).
    ocr_confidence_threshold: float = 80.0
    # When True, parsing uses the cloud multimodal provider (Vertex AI) for
    # layout-aware parsing + OCR. When False (default), parsing reads the
    # embedded text layer locally (pypdf / python-docx) with no network call.
    multimodal_parser_enabled: bool = False

    # Legal_Knowledge_API — Aturan.org MCP only (Requirement 3) ---------------
    # Aturan.org MCP server (Streamable HTTP). The API Key is a secret sent as
    # ``Authorization: Bearer <API_KEY>`` (Kebutuhan 3.2) and is never logged.
    # Rate limit: ≤1 call/sec per account (Kebutuhan 3.8).
    legal_knowledge_api_endpoint: str = "https://mcp.aturan.org/mcp"
    legal_knowledge_api_key: str | None = None
    legal_knowledge_api_rate_limit_per_sec: float = 1.0
    legal_knowledge_api_timeout_seconds: int = 30
    legal_knowledge_api_max_retries: int = 3
    legal_knowledge_api_batch_max_items: int = 20

    # READ cache TTL in hours for the Legal_Knowledge_API grounding READ step
    # (``baca_isi_pasal_batch``). A successful read of a Pasal is cached for
    # this many hours so a repeat "Run Analysis" within the window reuses it
    # instead of re-spending MCP account credit.
    # Default: 720 = 30 days. Use ≤0 to disable (always read live).
    mcp_read_cache_ttl_hours: float = 720.0

    # --- Per-clause MCP discovery / read budget ----------------------------
    # Candidates requested from cari_pasal_terkait for the clause query
    # (server bounds 8..20). Out-of-region Perda and unsupported regulation
    # types are dropped before reading, so a larger pool leaves more
    # applicable candidates. Changing it changes the discovery cache key.
    mcp_discovery_top_k: int = Field(default=20, ge=8, le=20)
    # Pasal read + indexed per clause from that discovery.
    mcp_max_reads_per_clause: int = Field(default=5, ge=1, le=20)
    # Extra discovery per clause prefixed with the parties' domicile region
    # ("Peraturan Daerah Provinsi DKI Jakarta ..."), keeping only applicable
    # regional regulations. Skipped when the domicile is unknown.
    mcp_regional_discovery_enabled: bool = True
    mcp_regional_top_k: int = Field(default=10, ge=8, le=20)
    mcp_regional_max_reads_per_clause: int = Field(default=3, ge=1, le=20)

    # --- Currency of Aturan.org data ---------------------------------------
    # A cached discovery older than this is discarded so newly published
    # regulations are found (<=0 = never expires). Default 168 = 7 days.
    mcp_discovery_cache_ttl_hours: float = 168.0
    # A stored Aturan.org Pasal older than this is re-read when it is
    # discovered again, so a later amendment or repeal updates its status
    # (<=0 = never re-read). Default 168 = 7 days.
    mcp_kb_refresh_hours: float = 168.0


class Settings(BaseSettings):
    """Top-level application settings."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_prefix="APP_",
        extra="ignore",
    )

    app_name: str = "Legal Document Review & Compliance Checker"
    environment: Environment = Environment.DEVELOPMENT
    debug: bool = False
    # Jurisdiction grounding is restricted to Indonesia (Requirement 23.4/23.5).
    jurisdiction: str = "ID"
    max_upload_mb: int = 50
    audit_log_retention_days: int = 2555
    # Retention of the troubleshooting call logs (logs/llm_calls.log,
    # logs/mcp_calls.log; they quote contract text). Rotated daily; 0 disables.
    call_log_retention_days: int = Field(default=7, ge=0)

    # Directory for durable object storage of original uploaded files. When set,
    # the app installs a filesystem-backed ObjectStorage at startup so uploaded
    # bytes survive a server restart (needed for upload → later analyze). When
    # unset (None), the process-local in-memory store is used (bytes lost on
    # restart). A relative path is resolved against the backend working dir.
    object_storage_dir: str | None = "var/object_storage"

    database: DatabaseSettings = Field(default_factory=DatabaseSettings)
    llm: LLMSettings = Field(default_factory=LLMSettings)

    # --- Development auth seed (NOT for production) -----------------------
    # When ``environment`` is ``development`` the app registers a few static
    # bearer tokens so the UI and manual testing can exercise the authenticated
    # endpoints without an external identity provider (the default AuthBackend
    # is otherwise empty). These are ignored in any non-development environment.
    # Override the token values via APP_DEV_* env vars; keep them out of prod.
    # One token per role, offered in the UI role picker (prototype testing).
    dev_token_compliance: str = "dev-compliance-token"
    dev_token_legal_counsel: str = "dev-legal-counsel-token"
    dev_token_legal: str = "dev-legal-token"
    dev_token_finance: str = "dev-finance-token"
    dev_token_tax: str = "dev-tax-token"
    dev_token_procurement: str = "dev-procurement-token"

    @property
    def is_development(self) -> bool:
        """True when running in the development environment."""
        return self.environment is Environment.DEVELOPMENT

    @property
    def external_llm_allowed(self) -> bool:
        """Whether contract content may be sent to an external LLM service.

        Zero-Data Retention (ZDR) must be confirmed before contract content is
        transmitted to Vertex AI. Requirement 21.1/21.2.
        """
        return self.llm.zero_data_retention_confirmed


@lru_cache
def get_settings() -> Settings:
    """Return a cached Settings instance.

    Cached so configuration is parsed once per process. Call
    ``get_settings.cache_clear()`` in tests when overriding environment.
    """
    return Settings()
