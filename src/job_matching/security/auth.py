"""Replaceable service-credential authentication dependency."""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

service_bearer = HTTPBearer(
    auto_error=False,
    description="Enter the APP_SERVICE_CREDENTIAL value only. Swagger adds Bearer automatically.",
)


@dataclass(frozen=True, slots=True)
class ServiceIdentity:
    caller_id: str


async def require_service_identity(
    request: Request,
    authorization: Annotated[HTTPAuthorizationCredentials | None, Depends(service_bearer)],
) -> ServiceIdentity:
    expected = request.app.state.settings.service_credential.get_secret_value()
    supplied = authorization.credentials if authorization else ""
    if not expected or not secrets.compare_digest(supplied.encode(), expected.encode()):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"code": "AUTHENTICATION_REQUIRED"},
            headers={"WWW-Authenticate": "Bearer"},
        )
    return ServiceIdentity(caller_id=request.app.state.settings.service_identity)


ServiceIdentityDep = Annotated[ServiceIdentity, Depends(require_service_identity)]

__all__ = ["ServiceIdentity", "ServiceIdentityDep", "require_service_identity"]
