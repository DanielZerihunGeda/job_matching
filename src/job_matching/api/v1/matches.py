"""Authenticated candidate-match endpoint."""

from fastapi import APIRouter, Request

from job_matching.api.dependencies import CandidateMatchingServiceDep
from job_matching.observability import enrich_event
from job_matching.schemas.matching import CandidateMatchRequest, CandidateMatchResponse
from job_matching.security.auth import ServiceIdentityDep

router = APIRouter(prefix="/candidate-matches", tags=["candidate-matches"])


@router.post("", response_model=CandidateMatchResponse)
async def candidate_matches(
    request: Request,
    payload: CandidateMatchRequest,
    identity: ServiceIdentityDep,
    service: CandidateMatchingServiceDep,
) -> CandidateMatchResponse:
    del request, identity
    try:
        return await service.match(payload)
    except Exception as exc:
        code = getattr(getattr(exc, "code", None), "value", "INTERNAL_ERROR")
        enrich_event(outcome="error", errorCode=code)
        raise


__all__ = ["router"]
