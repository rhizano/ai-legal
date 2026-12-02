"""Legal_Knowledge_API Integration HTTP router (Kebutuhan 3.1).

Exposes the Task 7.1 configuration endpoint for the Legal_Knowledge_API, whose
default implementation is the **Aturan.org MCP** server (design §3
"Legal_Knowledge_API Integration — Aturan.org MCP"):

- ``POST /integrations/legal-knowledge-api/config`` — validate and store the
  endpoint (default ``https://mcp.aturan.org/mcp``) + API Key (plus optional
  client knobs) and return a confirmation identifying the stored configuration
  (``config_id`` + ``endpoint``), **never** the API Key (Kebutuhan 3.1).

A well-formed request persists exactly one configuration record and writes one
Audit_Log entry (without the API Key value). An invalid request — a
non-well-formed endpoint or an empty API Key — is rejected with **422** and a
message that identifies the invalid part, *without creating any record*
(Kebutuhan 3.1).

Authorization
-------------
Saving the Legal_Knowledge_API configuration is a knowledge-curation action
(it controls how the Knowledge_Base is populated/updated), so — consistent with
manual ingestion — it is gated by :func:`require_roles` to the curation roles:
Legal Officer, Legal Counsel, and Legal. This mirrors ``app.api.ingestion``
and keeps the authorization surface consistent across the knowledge flow.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.auth import AuthenticatedUser, get_current_user, require_roles
from app.db import get_db
from app.models.enums import UserRole
from app.services.legal_knowledge_api import (
    IncompleteApiKeyError,
    InvalidClientSettingError,
    InvalidEndpointError,
    LegalKnowledgeApiConfigInput,
    get_active_config,
    save_config,
)

router = APIRouter(
    prefix="/integrations/legal-knowledge-api",
    tags=["legal-knowledge-api"],
)

# Roles permitted to curate the Knowledge_Base (consistent with ingestion).
_config_roles = require_roles(
    UserRole.LEGAL_OFFICER,
    UserRole.LEGAL_COUNSEL,
    UserRole.LEGAL_REVIEWER,
)


class LegalKnowledgeApiConfigRequest(BaseModel):
    """Request body for saving the Legal_Knowledge_API configuration (Kebutuhan 3.1).

    ``api_key`` carries a **secret reference** (not a plaintext key). The service
    validates the endpoint is a well-formed http/https URL (defaulting to the
    Aturan.org MCP endpoint when omitted) and the API Key is non-empty; the
    optional knobs default to the model defaults.
    """

    endpoint: str | None = Field(
        default=None,
        description=(
            "Aturan.org MCP endpoint URL (well-formed http/https; "
            "default https://mcp.aturan.org/mcp)."
        ),
    )
    api_key: str | None = Field(
        default=None,
        description="API Key for Aturan.org (non-empty). Stored as a secret, never echoed back.",
    )
    rate_limit_per_sec: float | None = Field(
        default=None,
        description="Calls per second (≤1, default 1.0). Optional.",
    )
    timeout_seconds: int | None = Field(
        default=None,
        description="Request timeout in seconds (1–30, default 30). Optional.",
    )
    max_retries: int | None = Field(
        default=None,
        description="Maximum retries (0–3, default 3). Optional.",
    )
    batch_max_items: int | None = Field(
        default=None,
        description="Max items per baca_isi_pasal_batch (1–20, default 20). Optional.",
    )


class LegalKnowledgeApiConfigResponse(BaseModel):
    """Confirmation for a saved configuration (Kebutuhan 3.1).

    Identifies the stored configuration by id and endpoint and echoes the
    effective client knobs. It deliberately omits the API Key — the secret is
    never returned.
    """

    config_id: str = Field(..., description="Id of the stored configuration.")
    endpoint: str
    auth_method: str
    rate_limit_per_sec: float
    timeout_seconds: int
    max_retries: int
    batch_max_items: int


class LegalKnowledgeApiConfigView(BaseModel):
    """Read-only view of the stored configuration (never the API key)."""

    configured: bool
    config_id: str | None = None
    endpoint: str | None = None
    auth_method: str | None = None
    has_api_key: bool = False
    rate_limit_per_sec: float | None = None
    timeout_seconds: int | None = None
    max_retries: int | None = None
    batch_max_items: int | None = None


@router.get(
    "/config",
    response_model=LegalKnowledgeApiConfigView,
    summary="Get the stored Legal_Knowledge_API configuration (no secret)",
)
def get_config_endpoint(
    user: AuthenticatedUser = Depends(_config_roles),
    db: Session = Depends(get_db),
) -> LegalKnowledgeApiConfigView:
    """Return the stored config view (endpoint + knobs), never the API key.

    ``configured=false`` when none is saved yet. Gated by the same curation
    roles as saving; the API key value is never returned (Kebutuhan 3.2).
    """
    view = get_active_config(db)
    return LegalKnowledgeApiConfigView(
        configured=view.configured,
        config_id=str(view.config_id) if view.config_id else None,
        endpoint=view.endpoint,
        auth_method=view.auth_method,
        has_api_key=view.has_api_key,
        rate_limit_per_sec=view.rate_limit_per_sec,
        timeout_seconds=view.timeout_seconds,
        max_retries=view.max_retries,
        batch_max_items=view.batch_max_items,
    )


@router.post(
    "/config",
    response_model=LegalKnowledgeApiConfigResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Save Legal_Knowledge_API (Aturan.org MCP) configuration",
)
def save_config_endpoint(
    body: LegalKnowledgeApiConfigRequest,
    user: AuthenticatedUser = Depends(_config_roles),
    db: Session = Depends(get_db),
) -> LegalKnowledgeApiConfigResponse:
    """Validate and store the Legal_Knowledge_API configuration (Kebutuhan 3.1).

    A well-formed endpoint + non-empty API Key are persisted and confirmed
    (without the API Key). A non-well-formed endpoint, an empty API Key, or an
    out-of-range client knob is rejected with **422** and a message identifying
    the invalid part, without creating any record.
    """
    try:
        result = save_config(
            db,
            config=LegalKnowledgeApiConfigInput(
                endpoint=body.endpoint,
                api_key=body.api_key,
                rate_limit_per_sec=body.rate_limit_per_sec,
                timeout_seconds=body.timeout_seconds,
                max_retries=body.max_retries,
                batch_max_items=body.batch_max_items,
            ),
            user=user,
        )
    except (
        InvalidEndpointError,
        IncompleteApiKeyError,
        InvalidClientSettingError,
    ) as exc:
        # Validation failure → reject without persisting (Kebutuhan 3.1). Use the
        # numeric 422 literal to stay version-agnostic across Starlette constant
        # renames (UNPROCESSABLE_ENTITY → UNPROCESSABLE_CONTENT).
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    return LegalKnowledgeApiConfigResponse(
        config_id=str(result.config_id),
        endpoint=result.endpoint,
        auth_method=result.auth_method.value,
        rate_limit_per_sec=result.rate_limit_per_sec,
        timeout_seconds=result.timeout_seconds,
        max_retries=result.max_retries,
        batch_max_items=result.batch_max_items,
    )


__all__ = ["router", "get_current_user"]
