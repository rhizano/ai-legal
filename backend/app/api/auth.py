"""Who-am-I and the development role picker.

- ``GET /auth/me`` — the caller's identity, roles, and the clause domains they
  may validate (the review page disables controls for other domains).
- ``GET /auth/dev-roles`` — development only: the seeded identity per role with
  its token, so the prototype UI can offer a role drop-down. Returns **404**
  outside development so no token list is ever exposed in other environments.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from app.auth.authorization import AuthenticatedUser, validation_domains
from app.auth.dependencies import get_current_user
from app.auth.dev_seed import dev_role_profiles
from app.config import get_settings

router = APIRouter(prefix="/auth", tags=["auth"])


class MeResponse(BaseModel):
    auth_identity: str
    roles: list[str] = Field(default_factory=list)
    #: Clause domains (Legal / Finance / Tax) whose findings and redlines the
    #: caller may validate.
    validation_domains: list[str] = Field(default_factory=list)


class DevRoleModel(BaseModel):
    role: str
    token: str
    description: str


@router.get("/me", response_model=MeResponse, summary="Current user, roles and domains")
def get_me(user: AuthenticatedUser = Depends(get_current_user)) -> MeResponse:
    return MeResponse(
        auth_identity=user.auth_identity,
        roles=sorted(r.value for r in user.roles),
        validation_domains=validation_domains(user),
    )


@router.get(
    "/dev-roles",
    response_model=list[DevRoleModel],
    summary="Development role picker (development only)",
)
def get_dev_roles() -> list[DevRoleModel]:
    settings = get_settings()
    if not settings.is_development:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not Found")
    return [
        DevRoleModel(role=p.role.value, token=p.token, description=p.description)
        for p in dev_role_profiles(settings)
        if p.listed
    ]


__all__ = ["router"]
