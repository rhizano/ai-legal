"""Finding modification HTTP router (Task 21.1 — Kebutuhan 16.5, 16.6).

Exposes the Dashboard Finding-modification endpoint of the **Document Review
Side-by-Side** component (design.md §15):

- ``PATCH /findings/{id}`` — modify a single Finding (Risk_Classification,
  validation status, validation reason, feedback). Only the supplied fields are
  changed; the change is recorded to the append-only Audit_Log with the acting
  User, the affected Clause, the previous value, the new value, and a timestamp
  (Kebutuhan 16.5).

Audit-write-failure contract (Kebutuhan 16.6)
---------------------------------------------
The service performs the Finding mutation and the Audit_Log ``append`` atomically
within the request session. If the Audit_Log write fails the modification is
rejected, the prior analysis result is preserved unchanged, and the service
raises :class:`AuditLogWriteError`, which this router maps to **500** with an
error indication. No partial mutation is persisted.

Authorization (Kebutuhan 21.4/21.5)
-----------------------------------
Modifying a Finding is gated by
``require_authorization(Action.REVIEW_DOCUMENT, ResourceType.FINDING)``: an
unauthenticated request → **401 "autentikasi diperlukan"**; an authenticated
but unauthorized request → **403 "otorisasi tidak mencukupi"**. Because the
dependency rejects before the handler runs, a denied request never reaches the
service, so no mutation / audit write occurs and no content is revealed.
"""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.auth import (
    Action,
    AuthenticatedUser,
    ResourceType,
    require_authorization,
)
from app.db import get_db
from app.services.review_service import (
    AuditLogWriteError,
    FindingModification,
    FindingNotFoundError,
    InvalidModificationError,
    modify_finding,
)

router = APIRouter(prefix="/findings", tags=["findings"])

# Authorization dependency for modifying a Finding through the Dashboard
# (Kebutuhan 16.5). Gated by REVIEW_DOCUMENT on the FINDING resource; a denied
# request never reaches the service, so no mutation / audit write occurs.
_require_modify = require_authorization(
    Action.REVIEW_DOCUMENT,
    ResourceType.FINDING,
)


class FindingModificationRequest(BaseModel):
    """Body for ``PATCH /findings/{id}`` (Kebutuhan 16.5).

    Only the supplied (non-``None``) fields are changed. To explicitly clear
    ``validation_reason`` / ``feedback`` pass an empty string; omitting a field
    leaves it unchanged.
    """

    risk_classification: str | None = Field(
        default=None,
        description="New Risk_Classification {Red_Flag, Yellow_Flag, Green_Flag}.",
    )
    validation_status: str | None = Field(
        default=None,
        description="New validation status {none, accepted, rejected, needs-revision}.",
    )
    validation_reason: str | None = Field(
        default=None,
        description="Optional validation reason (≤2000 chars; '' clears it).",
    )
    feedback: str | None = Field(
        default=None,
        description="Optional feedback text (≤5000 chars; '' clears it).",
    )


class FindingModificationResponse(BaseModel):
    """Confirmation of an applied Finding modification (Kebutuhan 16.5)."""

    finding_id: str
    clause_id: str
    risk_classification: str
    validation_status: str
    validation_reason: str | None = None
    feedback: str | None = None


@router.patch(
    "/{finding_id}",
    response_model=FindingModificationResponse,
    status_code=status.HTTP_200_OK,
    summary="Modify a Finding through the Dashboard (audited)",
)
def modify_finding_endpoint(
    body: FindingModificationRequest,
    finding_id: Annotated[uuid.UUID, Path(description="Finding id")],
    user: AuthenticatedUser = Depends(_require_modify),
    db: Session = Depends(get_db),
) -> FindingModificationResponse:
    """Apply a Dashboard modification to a Finding and record it to the Audit_Log.

    The authorization dependency guarantees an authorised caller; an
    unauthenticated request → **401** and an unauthorized one → **403** before
    any write. When the Finding does not exist → **404**; a malformed
    modification (out-of-range Risk_Classification / validation status, or an
    over-length reason/feedback) → **400** before any mutation.

    On success the supplied fields are applied and one Audit_Log entry records
    the acting User, the affected Clause, the previous value, and the new value
    (Kebutuhan 16.5). If the Audit_Log write fails the modification is rejected,
    the prior result is preserved, and the endpoint returns **500** with an
    error indication (Kebutuhan 16.6).
    """
    try:
        result = modify_finding(
            db,
            finding_id=finding_id,
            modification=FindingModification(
                risk_classification=body.risk_classification,
                validation_status=body.validation_status,
                validation_reason=body.validation_reason,
                feedback=body.feedback,
            ),
            user=user,
        )
    except FindingNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except InvalidModificationError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    except AuditLogWriteError as exc:
        # Audit_Log write failed → modification rejected, prior result preserved
        # (Kebutuhan 16.6). Surface an error indication.
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(exc),
        ) from exc

    return FindingModificationResponse(
        finding_id=str(result.finding_id),
        clause_id=str(result.clause_id),
        risk_classification=result.risk_classification,
        validation_status=result.validation_status,
        validation_reason=result.validation_reason,
        feedback=result.feedback,
    )


__all__ = ["router"]
