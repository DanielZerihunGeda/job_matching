"""Version 1 route composition."""

from fastapi import APIRouter

from job_matching.api.v1.ingestions import health_router
from job_matching.api.v1.ingestions import router as ingestions_router
from job_matching.api.v1.matches import router as matches_router

v1_router = APIRouter(prefix="/v1")
v1_router.include_router(ingestions_router)
v1_router.include_router(health_router)
v1_router.include_router(matches_router)

__all__ = ["v1_router"]
