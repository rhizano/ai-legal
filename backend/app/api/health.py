"""Health-check endpoint.

Reports liveness plus a lightweight view of the active deployment mode so
operators can confirm whether the instance is running on-cloud or on-prem
(Requirement 21.3). Database connectivity is checked best-effort and does not
fail liveness, so the endpoint stays usable before a database is provisioned.
"""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel
from sqlalchemy import text

from app.config import Environment, get_settings
from app.db import get_session_factory

router = APIRouter(tags=["health"])


class HealthResponse(BaseModel):
    """Payload returned by the health-check endpoint."""

    status: Literal["ok"]
    app_name: str
    version: str
    environment: Environment
    external_llm_allowed: bool
    database: Literal["connected", "unavailable", "unchecked"]


def _check_database() -> Literal["connected", "unavailable"]:
    try:
        session = get_session_factory()()
        try:
            session.execute(text("SELECT 1"))
            return "connected"
        finally:
            session.close()
    except Exception:
        return "unavailable"


@router.get("/health", response_model=HealthResponse, summary="Liveness and mode check")
def health() -> HealthResponse:
    from app import __version__

    settings = get_settings()
    return HealthResponse(
        status="ok",
        app_name=settings.app_name,
        version=__version__,
        environment=settings.environment,
        external_llm_allowed=settings.external_llm_allowed,
        database=_check_database(),
    )
