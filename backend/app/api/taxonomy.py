"""Document_Category taxonomy configuration router (Task 13.2, Kebutuhan 10.7).

Exposes the taxonomy-configuration endpoints of the *Document Classification &
Storage Recommendation* component (design.md §13):

- ``POST /taxonomy/categories`` — add a Document_Category.
- ``PATCH /taxonomy/categories/{id}`` — modify an existing Document_Category.
- ``DELETE /taxonomy/categories/{id}`` — remove a Document_Category.

Each change is persisted and recorded to the append-only Audit_Log by the
service layer (``app.services.document_category_service``).

Authorization (Kebutuhan 10.7, 21.4/21.5)
-----------------------------------------
Configuring the taxonomy is restricted to authorised users via
``require_authorization(Action.MANAGE_TAXONOMY, ResourceType.TAXONOMY)``: an
unauthenticated request → **401 "autentikasi diperlukan"**; an authenticated but
unauthorized request → **403 "otorisasi tidak mencukupi"**. Because the
dependency rejects before the handler runs, a denied request never reaches the
service, so no record/audit write occurs. Neither rejection reveals content.

Error mapping
-------------
- unknown category (update/delete) → **404**;
- duplicate ``name`` (create/update) → **409** (the ``name`` column is unique);
- modifying/removing a protected (``editable=False``) category → **409**;
- blank required field on create → **422**.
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
from app.services.document_category_service import (
    CategoryNameConflictError,
    CategoryNotEditableError,
    CategoryNotFoundError,
    DocumentCategoryServiceError,
    create_category,
    delete_category,
    list_categories,
    update_category,
)

router = APIRouter(prefix="/taxonomy", tags=["taxonomy"])

# Only users authorised to manage the taxonomy may configure it (Kebutuhan 10.7).
_require_manage_taxonomy = require_authorization(
    Action.MANAGE_TAXONOMY,
    ResourceType.TAXONOMY,
)


class CategoryCreateRequest(BaseModel):
    """Body to add a Document_Category (Kebutuhan 10.7)."""

    name: str = Field(..., description="Unique category name, e.g. 'NDA'.")
    storage_location_mapping: str = Field(
        ..., description="Library location mapped to the category."
    )
    editable: bool = Field(
        default=True,
        description="Whether authorised users may later modify/remove it.",
    )


class CategoryUpdateRequest(BaseModel):
    """Body to modify a Document_Category (Kebutuhan 10.7).

    Only the supplied (non-null) fields are changed.
    """

    name: str | None = Field(default=None, description="New unique category name.")
    storage_location_mapping: str | None = Field(
        default=None, description="New mapped library location."
    )
    editable: bool | None = Field(
        default=None, description="New editable flag."
    )


class CategoryResponse(BaseModel):
    """A Document_Category as stored in the taxonomy (Kebutuhan 10.7)."""

    category_id: str
    name: str
    storage_location_mapping: str
    editable: bool


def _conflict(exc: Exception) -> HTTPException:
    return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))


@router.get(
    "/categories",
    response_model=list[CategoryResponse],
    summary="List configured Document_Category entries",
)
def list_categories_endpoint(
    user: AuthenticatedUser = Depends(_require_manage_taxonomy),
    db: Session = Depends(get_db),
) -> list[CategoryResponse]:
    """Return all configured Document_Category entries (Kebutuhan 10.7).

    Gated by the same MANAGE_TAXONOMY authorization as the write endpoints; an
    unauthenticated request → **401** and an unauthorized one → **403** before
    any read.
    """
    return [
        CategoryResponse(
            category_id=str(c.category_id),
            name=c.name,
            storage_location_mapping=c.storage_location_mapping,
            editable=c.editable,
        )
        for c in list_categories(db)
    ]


@router.post(
    "/categories",
    response_model=CategoryResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Add a Document_Category to the taxonomy",
)
def create_category_endpoint(
    body: CategoryCreateRequest,
    user: AuthenticatedUser = Depends(_require_manage_taxonomy),
    db: Session = Depends(get_db),
) -> CategoryResponse:
    """Create a Document_Category and record it to the Audit_Log (Kebutuhan 10.7).

    - duplicate ``name`` → **409**;
    - blank required field → **422**;
    - otherwise the category is stored and audited.
    """
    try:
        result = create_category(
            db,
            name=body.name,
            storage_location_mapping=body.storage_location_mapping,
            editable=body.editable,
            user=user,
        )
    except CategoryNameConflictError as exc:
        raise _conflict(exc) from exc
    except DocumentCategoryServiceError as exc:
        # Blank required field (name / storage_location_mapping) → 422.
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    return CategoryResponse(
        category_id=str(result.category_id),
        name=result.name,
        storage_location_mapping=result.storage_location_mapping,
        editable=result.editable,
    )


@router.patch(
    "/categories/{category_id}",
    response_model=CategoryResponse,
    summary="Modify a Document_Category in the taxonomy",
)
def update_category_endpoint(
    body: CategoryUpdateRequest,
    category_id: Annotated[uuid.UUID, Path(description="Document_Category id")],
    user: AuthenticatedUser = Depends(_require_manage_taxonomy),
    db: Session = Depends(get_db),
) -> CategoryResponse:
    """Modify a Document_Category and record the change to the Audit_Log (10.7).

    - unknown category → **404**;
    - protected (``editable=False``) category → **409**;
    - duplicate ``name`` → **409**;
    - otherwise the change is applied and audited.
    """
    try:
        result = update_category(
            db,
            category_id=category_id,
            name=body.name,
            storage_location_mapping=body.storage_location_mapping,
            editable=body.editable,
            user=user,
        )
    except CategoryNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)
        ) from exc
    except (CategoryNotEditableError, CategoryNameConflictError) as exc:
        raise _conflict(exc) from exc

    return CategoryResponse(
        category_id=str(result.category_id),
        name=result.name,
        storage_location_mapping=result.storage_location_mapping,
        editable=result.editable,
    )


@router.delete(
    "/categories/{category_id}",
    response_model=CategoryResponse,
    summary="Remove a Document_Category from the taxonomy",
)
def delete_category_endpoint(
    category_id: Annotated[uuid.UUID, Path(description="Document_Category id")],
    user: AuthenticatedUser = Depends(_require_manage_taxonomy),
    db: Session = Depends(get_db),
) -> CategoryResponse:
    """Remove a Document_Category and record the removal to the Audit_Log (10.7).

    - unknown category → **404**;
    - protected (``editable=False``) category → **409**;
    - otherwise the category is removed and audited.
    """
    try:
        result = delete_category(db, category_id=category_id, user=user)
    except CategoryNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)
        ) from exc
    except CategoryNotEditableError as exc:
        raise _conflict(exc) from exc

    return CategoryResponse(
        category_id=str(result.category_id),
        name=result.name,
        storage_location_mapping=result.storage_location_mapping,
        editable=result.editable,
    )


__all__ = ["router"]
