"""Regulation_Document status router (Kebutuhan 2.4).

Exposes the Status version-control endpoint of the Ingestion_Engine component
(design §2):

- ``PATCH /regulations/{id}/status`` — change a Regulation_Document's Status,
  validating the new value against {Aktif, Diubah, Dicabut} (Kebutuhan 2.2) and
  recording the acting User, previous Status, new Status, and timestamp to the
  append-only Audit_Log (Kebutuhan 2.4).

Authorization
-------------
Updating a regulation's Status is a knowledge-curation action. Consistent with
the manual-ingestion endpoints (see ``app.api.ingestion``), it is gated by role
to the curation roles — Legal Officer, Legal Counsel, and Legal — via
:func:`require_roles`. An unauthenticated request is rejected with **401** and
an authenticated-but-unauthorized one with **403**, neither revealing record
content (Kebutuhan 21.4, 21.5).
"""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth import AuthenticatedUser, require_roles
from app.db import get_db
from app.models.enums import UserRole
from app.models.regulation_document import RegulationDocument
from app.services.ingestion import (
    InvalidStatusError,
    RegulationNotFoundError,
    update_regulation_status,
)

router = APIRouter(prefix="/regulations", tags=["regulations"])

# Roles permitted to curate the Knowledge_Base, incl. Status version control.
_curation_roles = require_roles(
    UserRole.LEGAL_OFFICER,
    UserRole.LEGAL_COUNSEL,
    UserRole.LEGAL_REVIEWER,
)


class StatusUpdateRequest(BaseModel):
    """Body for a Status change (Kebutuhan 2.2, 2.4)."""

    status: str = Field(
        ...,
        description="New Status; one of {Aktif, Diubah, Dicabut} (Kebutuhan 2.2).",
    )


class StatusUpdateResponse(BaseModel):
    """Confirmation of a Status change (Kebutuhan 2.4)."""

    regulation_id: str
    previous_status: str
    new_status: str


class RegulationListItem(BaseModel):
    """A regulation in the monitoring list."""

    regulation_id: str
    jenis_peraturan: str
    nomor: str
    tahun: int
    judul: str
    status: str
    tanggal_berlaku: str | None
    metadata_incomplete: bool
    missing_fields: list[str]


@router.patch(
    "/{regulation_id}/status",
    response_model=StatusUpdateResponse,
    summary="Update a Regulation_Document's Status (version control)",
)
def update_status_endpoint(
    body: StatusUpdateRequest,
    regulation_id: Annotated[uuid.UUID, Path(description="Regulation_Document id")],
    user: AuthenticatedUser = Depends(_curation_roles),
    db: Session = Depends(get_db),
) -> StatusUpdateResponse:
    """Change Status and record the change to the Audit_Log (Kebutuhan 2.2, 2.4).

    - Invalid Status → **422** naming the allowed values (Kebutuhan 2.2).
    - Unknown regulation → **404**.
    - Otherwise the Status is updated and one Audit_Log entry records the acting
      User, previous Status, new Status, and timestamp (Kebutuhan 2.4).
    """
    try:
        result = update_regulation_status(
            db,
            regulation_id=regulation_id,
            new_status=body.status,
            user=user,
        )
    except InvalidStatusError as exc:
        # Use the numeric 422 literal to stay version-agnostic across Starlette
        # releases (UNPROCESSABLE_ENTITY → UNPROCESSABLE_CONTENT).
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except RegulationNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc

    return StatusUpdateResponse(
        regulation_id=str(result.regulation_id),
        previous_status=result.previous_status,
        new_status=result.new_status,
    )


__all__ = ["router"]
