"""Validation Workflow Multi-Tim router (Task 22.1, Kebutuhan 18.2–18.8).

Exposes the *write* endpoints of the *Validation Workflow Multi-Tim* component
(design.md §16, Kebutuhan 18):

- ``POST /findings/{id}/validation`` — a Legal/Finance/Tax User sets a Finding's
  validation status to exactly one of ``accepted`` / ``rejected`` /
  ``needs-revision`` with an optional ``reason`` ≤2000 chars; the parent
  Contract_Document's aggregate ``validation_status`` ({menunggu, sebagian,
  penuh}) is recomputed and the action is audited (Kebutuhan 18.2, 18.5, 18.6).
- ``POST /redlines/{id}/decision`` — set a Redline's decision to exactly one of
  ``accepted`` / ``rejected``; audited (Kebutuhan 18.3, 18.5).
- ``POST /findings/{id}/feedback`` — persist textual ``feedback`` ≤5000 chars on
  a Finding so it is available as input for review-quality improvement; audited
  (Kebutuhan 18.4, 18.5).

Every status transition is triggered only by a User action here; the
Analysis_Engine never sets a validation status automatically (Kebutuhan 18.8) —
there is no non-User path into these endpoints.

Authorization (Kebutuhan 18.1, 18.7)
------------------------------------
Each endpoint is gated by a scoped ``require_authorization`` dependency that
derives the concrete resource reference from the ``{id}`` path param:

- ``VALIDATE_FINDING`` / ``SUBMIT_FEEDBACK`` on ``ResourceType.FINDING`` →
  ``finding:<id>``;
- ``DECIDE_REDLINE`` on ``ResourceType.REDLINE`` → ``redline:<id>``.

Beyond the global role matrix, these actions additionally require the acting
User's Legal/Finance/Tax role to be assigned to that specific
Contract_Document / Finding (Kebutuhan 18.1). A request fails authorization
when the caller is:

- unauthenticated → **401 "autentikasi diperlukan"**;
- authenticated but lacking the action or the scoped assignment → **403
  "otorisasi tidak mencukupi"**.

Because the authorization dependency rejects *before* the handler runs, a denied
request never reaches the service, so the Finding/Redline validation state is
left unchanged and no audit write occurs — satisfying Kebutuhan 18.7's "tolak
tanpa mengubah state". Neither rejection reveals resource content.

Error mapping
-------------
- unknown Finding / Redline → **404** (:class:`FindingNotFoundError` /
  :class:`RedlineNotFoundError`); no state changes (Kebutuhan 18.7);
- invalid status/decision value, or an over-length reason/feedback, or blank
  feedback → **422** (:class:`InvalidValidationStatusError`,
  :class:`InvalidRedlineDecisionError`, :class:`ReasonTooLongError`,
  :class:`FeedbackTooLongError`, blank-feedback :class:`ValidationWorkflowError`).

Each rejection happens before (404) or instead of (422) any commit, so no
partial state is persisted.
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
from app.models.finding import FEEDBACK_MAX_LEN, VALIDATION_REASON_MAX_LEN
from app.services.validation_workflow import (
    DomainNotPermittedError,
    FeedbackTooLongError,
    FindingNotFoundError,
    InvalidRedlineDecisionError,
    InvalidValidationStatusError,
    ReasonTooLongError,
    RedlineNotFoundError,
    ValidationWorkflowError,
    decide_redline,
    submit_feedback,
    validate_finding,
)

# Two routers are exported because the validation action targets Findings while
# the decision action targets Redlines; each carries its own resource prefix so
# the scoped authorization derives the right ``<type>:<id>`` reference.
findings_router = APIRouter(prefix="/findings", tags=["validation"])
redlines_router = APIRouter(prefix="/redlines", tags=["validation"])

# Scoped authorization dependencies (Kebutuhan 18.1, 18.7). The concrete
# ``finding:<id>`` / ``redline:<id>`` reference is derived from the ``{id}`` path
# param by the dependency, so per-resource assignment is enforced.
_require_validate = require_authorization(
    Action.VALIDATE_FINDING,
    ResourceType.FINDING,
)
_require_feedback = require_authorization(
    Action.SUBMIT_FEEDBACK,
    ResourceType.FINDING,
)
_require_decide = require_authorization(
    Action.DECIDE_REDLINE,
    ResourceType.REDLINE,
)


# ---------------------------------------------------------------------------
# Request / response models
# ---------------------------------------------------------------------------


class FindingValidationRequest(BaseModel):
    """Body for ``POST /findings/{id}/validation`` (Kebutuhan 18.2).

    ``status`` must be exactly one of ``accepted`` / ``rejected`` /
    ``needs-revision``; ``reason`` is an optional textual rationale ≤2000 chars.
    The service rejects any other ``status`` value or an over-length ``reason``
    with **422**.
    """

    status: str = Field(
        ...,
        description="Exactly one of accepted/rejected/needs-revision (Kebutuhan 18.2).",
    )
    reason: str | None = Field(
        default=None,
        max_length=VALIDATION_REASON_MAX_LEN,
        description=f"Optional rationale, ≤{VALIDATION_REASON_MAX_LEN} chars (Kebutuhan 18.2).",
    )


class FindingValidationResponse(BaseModel):
    """Confirmation for a Finding validation (Kebutuhan 18.2, 18.6)."""

    finding_id: str
    contract_id: str | None = None
    previous_status: str
    validation_status: str
    validation_reason: str | None = None
    document_validation_status: str | None = Field(
        default=None,
        description="Aggregate doc status {menunggu, sebagian, penuh} (Kebutuhan 18.6).",
    )


class RedlineDecisionRequest(BaseModel):
    """Body for ``POST /redlines/{id}/decision`` (Kebutuhan 18.3).

    ``decision`` must be exactly one of ``accepted`` / ``rejected``; any other
    value is rejected with **422**.
    """

    decision: str = Field(
        ...,
        description="Exactly one of accepted/rejected (Kebutuhan 18.3).",
    )


class RedlineDecisionResponse(BaseModel):
    """Confirmation for a Redline decision (Kebutuhan 18.3)."""

    redline_id: str
    previous_decision: str
    decision: str


class FeedbackRequest(BaseModel):
    """Body for ``POST /findings/{id}/feedback`` (Kebutuhan 18.4).

    ``text`` is the feedback to persist, ≤5000 chars; a blank or over-length
    value is rejected with **422**.
    """

    text: str = Field(
        ...,
        max_length=FEEDBACK_MAX_LEN,
        description=f"Feedback text, ≤{FEEDBACK_MAX_LEN} chars (Kebutuhan 18.4).",
    )


class FeedbackResponse(BaseModel):
    """Confirmation for submitted feedback (Kebutuhan 18.4)."""

    finding_id: str
    feedback: str


# ---------------------------------------------------------------------------
# Error mapping
# ---------------------------------------------------------------------------


def _not_found(exc: Exception) -> HTTPException:
    """Map a missing-resource error to **404** (Kebutuhan 18.7 — state unchanged)."""
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))


def _forbidden_domain(exc: Exception) -> HTTPException:
    """Map a validation outside the caller's team domain to **403** (no write)."""
    return HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))


def _unprocessable(exc: Exception) -> HTTPException:
    """Map an invalid-value / over-length error to **422**.

    Uses the numeric literal rather than a Starlette constant whose name changed
    across versions (``HTTP_422_UNPROCESSABLE_ENTITY`` →
    ``HTTP_422_UNPROCESSABLE_CONTENT``) to stay version-agnostic — mirroring the
    413 handling in :mod:`app.api.contracts`.
    """
    return HTTPException(status_code=422, detail=str(exc))


# ---------------------------------------------------------------------------
# POST /findings/{id}/validation — validate a Finding (Kebutuhan 18.2, 18.5, 18.6)
# ---------------------------------------------------------------------------


@findings_router.post(
    "/{id}/validation",
    response_model=FindingValidationResponse,
    status_code=status.HTTP_200_OK,
    summary="Validate an AI Finding (accepted/rejected/needs-revision)",
)
def validate_finding_endpoint(
    body: FindingValidationRequest,
    id: Annotated[uuid.UUID, Path(description="Finding id")],
    user: AuthenticatedUser = Depends(_require_validate),
    db: Session = Depends(get_db),
) -> FindingValidationResponse:
    """Set a Finding's validation status, recompute the doc status, and audit it.

    The scoped authorization dependency guarantees an authorised, resource-
    assigned caller; an unauthenticated request → **401** and an unauthorized /
    unassigned one → **403** before any write, leaving the validation state
    unchanged (Kebutuhan 18.7). On success the Finding's ``validation_status`` is
    set to the User-chosen value (Kebutuhan 18.2), the parent Contract_Document's
    aggregate ``validation_status`` is recomputed (Kebutuhan 18.6), and one
    Audit_Log entry records the acting User, role, action, previous value, new
    value, and timestamp (Kebutuhan 18.5). An unknown Finding → **404**; an
    invalid status or over-length reason → **422**.
    """
    try:
        result = validate_finding(
            db,
            finding_id=id,
            status=body.status,
            reason=body.reason,
            user=user,
        )
    except FindingNotFoundError as exc:
        raise _not_found(exc) from exc
    except DomainNotPermittedError as exc:
        raise _forbidden_domain(exc) from exc
    except (InvalidValidationStatusError, ReasonTooLongError) as exc:
        raise _unprocessable(exc) from exc

    return FindingValidationResponse(
        finding_id=str(result.finding_id),
        contract_id=str(result.contract_id) if result.contract_id else None,
        previous_status=result.previous_status,
        validation_status=result.validation_status,
        validation_reason=result.validation_reason,
        document_validation_status=result.document_validation_status,
    )


# ---------------------------------------------------------------------------
# POST /findings/{id}/feedback — submit feedback (Kebutuhan 18.4, 18.5)
# ---------------------------------------------------------------------------


@findings_router.post(
    "/{id}/feedback",
    response_model=FeedbackResponse,
    status_code=status.HTTP_200_OK,
    summary="Submit textual feedback on a Finding",
)
def submit_feedback_endpoint(
    body: FeedbackRequest,
    id: Annotated[uuid.UUID, Path(description="Finding id")],
    user: AuthenticatedUser = Depends(_require_feedback),
    db: Session = Depends(get_db),
) -> FeedbackResponse:
    """Persist feedback on a Finding and audit it (Kebutuhan 18.4, 18.5).

    The scoped authorization dependency guarantees an authorised, resource-
    assigned caller; an unauthenticated request → **401** and an unauthorized /
    unassigned one → **403** before any write (Kebutuhan 18.7). On success the
    feedback is persisted so it is available as input for review-quality
    improvement (Kebutuhan 18.4) and one Audit_Log entry records the action
    (Kebutuhan 18.5). An unknown Finding → **404**; blank or over-length feedback
    → **422**.
    """
    try:
        result = submit_feedback(
            db,
            finding_id=id,
            text=body.text,
            user=user,
        )
    except FindingNotFoundError as exc:
        raise _not_found(exc) from exc
    except FeedbackTooLongError as exc:
        raise _unprocessable(exc) from exc
    except ValidationWorkflowError as exc:
        # Blank feedback (and any other workflow guard) → 422; raised before any
        # commit so no state is persisted.
        raise _unprocessable(exc) from exc

    return FeedbackResponse(
        finding_id=str(result.finding_id),
        feedback=result.feedback,
    )


# ---------------------------------------------------------------------------
# POST /redlines/{id}/decision — decide a Redline (Kebutuhan 18.3, 18.5)
# ---------------------------------------------------------------------------


@redlines_router.post(
    "/{id}/decision",
    response_model=RedlineDecisionResponse,
    status_code=status.HTTP_200_OK,
    summary="Accept or reject a proposed Redline",
)
def decide_redline_endpoint(
    body: RedlineDecisionRequest,
    id: Annotated[uuid.UUID, Path(description="Redline id")],
    user: AuthenticatedUser = Depends(_require_decide),
    db: Session = Depends(get_db),
) -> RedlineDecisionResponse:
    """Set a Redline's decision (accepted/rejected) and audit it (18.3, 18.5).

    The scoped authorization dependency guarantees an authorised, resource-
    assigned caller; an unauthenticated request → **401** and an unauthorized /
    unassigned one → **403** before any write, leaving the Redline decision
    unchanged (Kebutuhan 18.7). On success the Redline's ``decision`` is set to
    the User-chosen value (Kebutuhan 18.3) and one Audit_Log entry records the
    acting User, role, action, previous value, new value, and timestamp
    (Kebutuhan 18.5). An unknown Redline → **404**; an invalid decision → **422**.
    """
    try:
        result = decide_redline(
            db,
            redline_id=id,
            decision=body.decision,
            user=user,
        )
    except RedlineNotFoundError as exc:
        raise _not_found(exc) from exc
    except DomainNotPermittedError as exc:
        raise _forbidden_domain(exc) from exc
    except InvalidRedlineDecisionError as exc:
        raise _unprocessable(exc) from exc

    return RedlineDecisionResponse(
        redline_id=str(result.redline_id),
        previous_decision=result.previous_decision,
        decision=result.decision,
    )


__all__ = ["findings_router", "redlines_router"]
