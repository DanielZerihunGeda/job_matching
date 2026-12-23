"""Stable public error envelopes with no internal exception exposure."""

from fastapi import HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from job_matching.domain import ErrorCode, IngestionError
from job_matching.observability import audit_logger, enrich_event, metrics, safe_event
from job_matching.schemas.ingestion import ErrorDetail, ErrorEnvelope

_MESSAGES = {
    ErrorCode.AUTHENTICATION_REQUIRED: "Service authentication is required.",
    ErrorCode.NOT_FOUND: "The ingestion job was not found.",
    ErrorCode.MALFORMED_METADATA: "Submission metadata is invalid.",
    ErrorCode.FILE_TOO_LARGE: "The document exceeds the accepted size.",
    ErrorCode.UNSUPPORTED_EXTENSION: "Only PDF and DOCX documents are accepted.",
    ErrorCode.INVALID_MIME: "The declared document type is not accepted.",
    ErrorCode.SIGNATURE_MISMATCH: "The document format does not match its declaration.",
    ErrorCode.MALWARE_DETECTED: "The document was rejected by security scanning.",
    ErrorCode.SCANNER_UNAVAILABLE: "Document security scanning is unavailable.",
    ErrorCode.PERSISTENCE_FAILURE: "The submission could not be durably accepted.",
    ErrorCode.LLM_INVALID_OUTPUT: "The job description could not be converted to a valid search intent.",
    ErrorCode.LLM_UNAVAILABLE: "The language model service is unavailable.",
    ErrorCode.LLM_SCHEMA_REJECTED: "The language model service rejected the response schema.",
    ErrorCode.LLM_REQUEST_REJECTED: "The language model service rejected the request.",
    ErrorCode.LLM_TIMEOUT: "The language model service timed out.",
    ErrorCode.EMBEDDING_UNAVAILABLE: "The embedding service is unavailable.",
    ErrorCode.EMBEDDING_TIMEOUT: "The embedding service timed out.",
    ErrorCode.EMBEDDING_CONFIGURATION_INVALID: "The embedding service is incompatible with candidate search.",
    ErrorCode.NEO4J_UNAVAILABLE: "Candidate search storage is unavailable.",
    ErrorCode.NEO4J_TIMEOUT: "Candidate search storage timed out.",
    ErrorCode.VECTOR_INDEX_INCOMPATIBLE: "Candidate semantic indexes are incompatible.",
    ErrorCode.SEARCH_CAPACITY_EXCEEDED: "The candidate pool exceeds the configured search bound.",
    ErrorCode.SEARCH_AGENT_FAILED: "Candidate search could not finish. Please retry.",
    ErrorCode.LLM_RATE_LIMITED: "The language model service is busy. Please retry.",
}


async def ingestion_error_handler(
    request: Request, exc: IngestionError
) -> JSONResponse:
    status = 503 if exc.retryable else 422
    if exc.code == ErrorCode.MALWARE_DETECTED:
        status = 400
    elif exc.code in (ErrorCode.LLM_SCHEMA_REJECTED, ErrorCode.LLM_REQUEST_REJECTED):
        status = 502
    enrich_event(outcome="rejected", errorCode=exc.code.value, retryable=exc.retryable)
    metrics.increment(
        "uploads_total",
        outcome="rejected",
        error_code=exc.code.value,
    )
    if exc.code == ErrorCode.MALWARE_DETECTED:
        metrics.increment("security_malware_total", outcome="detected")
        audit_logger.error(
            safe_event(
                {
                    "eventType": "upload_security_outcome",
                    "telemetryClass": "security_audit",
                    "requestId": getattr(request.state, "request_id", None),
                    "securityOutcome": "malware_detected",
                    "errorCode": exc.code.value,
                }
            )
        )
    body = ErrorEnvelope(
        error=ErrorDetail(
            code=exc.code,
            message=_MESSAGES.get(exc.code, "The request could not be processed."),
            retryable=exc.retryable,
            requestId=getattr(request.state, "request_id", None),
        )
    )
    return JSONResponse(
        status_code=status, content=body.model_dump(by_alias=True, mode="json")
    )


async def http_error_handler(request: Request, exc: HTTPException) -> JSONResponse:
    if exc.status_code in {401, 403}:
        code = ErrorCode.AUTHENTICATION_REQUIRED
    elif exc.status_code == 404:
        code = ErrorCode.NOT_FOUND
    else:
        code = ErrorCode.MALFORMED_METADATA
    enrich_event(outcome="rejected", errorCode=code.value)
    body = ErrorEnvelope(
        error=ErrorDetail(
            code=code,
            message=_MESSAGES.get(code, "The request could not be processed."),
            retryable=False,
            requestId=getattr(request.state, "request_id", None),
        )
    )
    return JSONResponse(
        status_code=exc.status_code,
        content=body.model_dump(by_alias=True, mode="json"),
        headers=exc.headers,
    )


async def validation_error_handler(
    request: Request, exc: RequestValidationError
) -> JSONResponse:
    del exc
    body = ErrorEnvelope(
        error=ErrorDetail(
            code=ErrorCode.MALFORMED_METADATA,
            message=_MESSAGES[ErrorCode.MALFORMED_METADATA],
            retryable=False,
            requestId=getattr(request.state, "request_id", None),
        )
    )
    enrich_event(outcome="rejected", errorCode=ErrorCode.MALFORMED_METADATA.value)
    return JSONResponse(
        status_code=422, content=body.model_dump(by_alias=True, mode="json")
    )


__all__ = ["http_error_handler", "ingestion_error_handler", "validation_error_handler"]
