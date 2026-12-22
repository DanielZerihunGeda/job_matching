"""Classify structured-output HTTP failures without persisting provider text."""

import re
from typing import Any

import httpx

from job_matching.domain import ErrorCode, IngestionError
from job_matching.tracing import Stage

_SCHEMA_CODES = {"invalid_json_schema", "invalid_schema"}
_SCHEMA_PARAMS = {
    "response_format",
    "response_format.json_schema",
    "response_format.json_schema.schema",
}
_SAFE_FIELDS = {
    "type": {"invalid_request_error", "server_error", "rate_limit_error"},
    "code": _SCHEMA_CODES
    | {
        "invalid_api_key",
        "unsupported_value",
        "rate_limit_exceeded",
        "insufficient_quota",
    },
    "param": _SCHEMA_PARAMS | {"model", "temperature", "max_completion_tokens"},
}
_SCHEMA_KEYWORDS = frozenset(
    "$ref required additionalProperties maxItems minItems minLength maxLength "
    "format anyOf oneOf allOf description const enum pattern type".split()
)


def _error_fields(response: httpx.Response) -> dict[str, str]:
    if len(response.content) > 16_384:
        return {}
    try:
        body = response.json()
    except (ValueError, RecursionError):
        return {}
    if not isinstance(body, dict) or not isinstance(body.get("error"), dict):
        return {}
    return {k: v for k, v in body["error"].items() if isinstance(v, str)}


def _classify(status: int, error: dict[str, str]) -> IngestionError:
    if status == 429:
        return IngestionError(ErrorCode.LLM_RATE_LIMITED, True)
    if status == 408:
        return IngestionError(ErrorCode.LLM_TIMEOUT, True)
    if status >= 500 or status == 409:
        return IngestionError(ErrorCode.LLM_UNAVAILABLE, True)
    message = error.get("message", "").lower()
    param = error.get("param")
    if status in (400, 422) and (
        error.get("code") in _SCHEMA_CODES
        or param == "response_format.json_schema.schema"
        or "invalid schema for response_format" in message
        or (param in _SCHEMA_PARAMS and re.search(r"invalid (?:json )?schema", message))
    ):
        return IngestionError(ErrorCode.LLM_SCHEMA_REJECTED, False)
    return IngestionError(ErrorCode.LLM_REQUEST_REJECTED, False)


def _schema_reason(message: str, schema: dict[str, Any]) -> str:
    # Provider messages can echo arbitrary input. Only repeat identifiers from
    # the application-owned schema and a fixed explanation.
    definitions = schema.get("$defs", {})
    names = set(_SCHEMA_KEYWORDS)
    names.update(definitions)
    for node in (schema, *definitions.values()):
        names.update(node.get("properties", {}))
    words = re.findall(r"[$a-zA-Z_][\w$]*", message)
    identifiers = dict.fromkeys(word for word in words if word in names)
    reason = "Invalid response schema"
    message = message.lower()
    for phrase, summary in (
        ("$ref cannot have", "Unexpected sibling of $ref"),
        ("not permitted", "Unsupported schema keyword"),
        ("extra required key", "Extra required key"),
        ("missing", "Missing schema property or constraint"),
        ("required", "Invalid required fields"),
    ):
        if phrase in message:
            reason = summary
            break
    return f"{reason} ({', '.join(identifiers)})" if identifiers else reason


def check_provider_response(
    response: httpx.Response, call: Stage, schema_name: str, schema: dict[str, Any]
) -> None:
    if not response.is_error:
        response.raise_for_status()
        return
    error = _error_fields(response)
    failure = _classify(response.status_code, error)
    reason = None
    if call.capturing:
        details = {
            k: error[k]
            for k, allowed in _SAFE_FIELDS.items()
            if error.get(k) in allowed
        }
        details["schema_name"] = schema_name
        if failure.code == ErrorCode.LLM_SCHEMA_REJECTED:
            reason = _schema_reason(error.get("message", ""), schema)
            details["message"] = reason
        call.metadata(provider_error=details)
        request_id = response.headers.get("x-request-id", "")
        if re.fullmatch(r"req_[a-zA-Z0-9_-]{1,124}|[a-fA-F0-9-]{32,36}", request_id):
            call.metadata(provider_request_id=request_id)
    call.provider_error(
        failure.code.value, response.status_code, failure.retryable, reason
    )
    raise failure
