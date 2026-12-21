"""Authenticated candidate-match endpoint."""

from fastapi import APIRouter, Request

from job_matching.api.dependencies import CandidateMatchingServiceDep
from job_matching.observability import enrich_event
from job_matching.schemas.matching import CandidateMatchRequest, CandidateMatchResponse
from job_matching.security.auth import ServiceIdentityDep
from job_matching.tracing import DocumentText, current_stage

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
        root = current_stage()
        root.input(
            {
                "jobDescription": DocumentText(payload.job_description),
                "scoreThreshold": payload.score_threshold,
                "resultLimit": payload.result_limit,
            }
        )
        result = await service.match(payload)
        if root.capturing and isinstance(result, CandidateMatchResponse):
            root.output(
                {
                    "provisional": result.provisional,
                    "matches": [
                        {
                            "candidateId": match.candidate_id,
                            "finalScore": match.final_score,
                        }
                        for match in result.matches
                    ],
                }
            )
        return result
    except Exception as exc:
        code = getattr(getattr(exc, "code", None), "value", "INTERNAL_ERROR")
        enrich_event(outcome="error", errorCode=code)
        raise


__all__ = ["router"]
