"""Replaceable service-credential authentication dependency."""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Header, HTTPException, Request, status


@dataclass(frozen=True, slots=True)
class ServiceIdentity:
    caller_id: str


async def require_service_identity(
    request: Request,
    authorization: Annotated[str | None, Header()] = None,
) -> ServiceIdentity:
    expected = request.app.state.settings.service_credential.get_secret_value()
    supplied = ""
    if authorization and authorization.startswith("Bearer "):
        supplied = authorization.removeprefix("Bearer ")
    if not expected or not secrets.compare_digest(supplied.encode(), expected.encode()):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"code": "AUTHENTICATION_REQUIRED"},
        )
    return ServiceIdentity(caller_id=request.app.state.settings.service_identity)


ServiceIdentityDep = Annotated[ServiceIdentity, Depends(require_service_identity)]

__all__ = ["ServiceIdentity", "ServiceIdentityDep", "require_service_identity"]
