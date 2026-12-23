"""Provider-independent bounded structured resume parsing."""

from __future__ import annotations

import json
from contextlib import nullcontext
from copy import deepcopy
from dataclasses import dataclass
from typing import Any, Protocol
from uuid import UUID

import httpx

from job_matching.core.config import LLMSettings
from job_matching.domain import ErrorCode, IngestionError
from job_matching.schemas import ParsedProfile
from job_matching.schemas.extraction import CVExtraction, to_parsed_profile
from job_matching.services.cv_validation import CVValidator, envelope_errors
from job_matching.services.structured_errors import check_provider_response
from job_matching.tracing import (
    DocumentText,
    Stage,
    current_stage,
    register_name,
    set_trace,
    stage,
)


def openai_structured_output_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Normalize Pydantic JSON Schema for OpenAI strict structured outputs."""
    provider_schema = deepcopy(schema)

    def visit(value: Any) -> None:
        if isinstance(value, dict):
            value.pop("default", None)
            value.pop("discriminator", None)
            if "oneOf" in value:
                value["anyOf"] = value.pop("oneOf")
            if value.get("format") == "uri":
                value.pop("format")
            # Strict outputs require a bare reference. Inline annotated fields
            # so their descriptions survive without becoming siblings of $ref.
            ref = value.get("$ref")
            if isinstance(ref, str) and ref.startswith("#/$defs/") and len(value) > 1:
                definition = provider_schema["$defs"][ref.removeprefix("#/$defs/")]
                value.pop("$ref")
                value.update({**deepcopy(definition), **value})
            properties = value.get("properties")
            if isinstance(properties, dict):
                value["required"] = list(properties)
                value["additionalProperties"] = False
            for child in value.values():
                visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)

    visit(provider_schema)
    return provider_schema


@dataclass(frozen=True, slots=True)
class LLMResult:
    payload: dict[str, Any]
    provider_request_id: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None


@dataclass(frozen=True, slots=True)
class ParsedResult:
    profile: ParsedProfile
    provider_request_id: str | None
    input_tokens: int | None
    output_tokens: int | None
    validation_retries: int
    validation_warnings: tuple[str, ...] = ()


class StructuredResumeLLM(Protocol):
    async def parse(
        self,
        trusted_text: str,
        schema: dict[str, Any],
        validation_categories: tuple[str, ...],
    ) -> LLMResult: ...


class HTTPStructuredResumeLLM:
    """OpenAI-compatible JSON-schema adapter; provider details stay behind this port."""

    def __init__(
        self, settings: LLMSettings, client: httpx.AsyncClient | None = None
    ) -> None:
        self.settings = settings
        self._structured_client = OpenAIStructuredOutputClient(settings, client)

    async def parse(
        self,
        trusted_text: str,
        schema: dict[str, Any],
        validation_categories: tuple[str, ...],
    ) -> LLMResult:
        system_prompt = (
            "Extract what the trusted CV text states. Skills may also be inferred "
            "when the work described clearly implies them. Projects are shared between "
            "people: read each piece of work from the CV, then write its name and "
            "description as the general capability behind it, so the same words fit "
            "someone who did this work for another company, industry or product. "
            "Tool and product names go in that project's skills. Results and figures "
            "stay in the CV. Use standard names, follow "
            f"each field's description and set schema_version to {self.settings.schema_version}."
        )
        if validation_categories:
            system_prompt += (
                " Correct the previous output using this feedback: "
                + ", ".join(validation_categories)
                + "."
            )
        return await self._structured_client.complete(
            system_prompt=system_prompt,
            user_text=trusted_text,
            schema_name="candidate_profile",
            schema=schema,
            span_name="llm.structured_parse",
        )

    async def ready(self) -> bool:
        return bool(
            self.settings.endpoint
            and self.settings.model
            and self.settings.api_key.get_secret_value()
        )


class OpenAIStructuredOutputClient:
    """Shared bounded OpenAI-compatible strict JSON Schema transport."""

    def __init__(
        self, settings: LLMSettings, client: httpx.AsyncClient | None = None
    ) -> None:
        self.settings = settings
        self._client = client

    async def complete(
        self,
        *,
        system_prompt: str,
        user_text: str,
        schema_name: str,
        schema: dict[str, Any],
        span_name: str,
    ) -> LLMResult:
        owned = self._client is None
        client = self._client or httpx.AsyncClient(
            timeout=self.settings.timeout_seconds
        )
        try:
            messages = [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": DocumentText(user_text)},
            ]
            parameters = {
                "temperature": 0,
                "max_completion_tokens": self.settings.max_output_tokens,
            }
            # Pipeline generations enclose validation. Preserve the offline
            # alias client's transport-only span without capturing its prompt.
            offline = span_name == "llm.alias_enrichment"
            with (
                stage(span_name, model=self.settings.model)
                if offline
                else nullcontext(current_stage()) as call
            ):
                if not offline:
                    call.input(messages)
                    call.parameters(parameters)
                response = await client.post(
                    self.settings.endpoint,
                    headers={
                        "Authorization": f"Bearer {self.settings.api_key.get_secret_value()}"
                    },
                    json={
                        "model": self.settings.model,
                        "messages": messages,
                        **parameters,
                        "response_format": {
                            "type": "json_schema",
                            "json_schema": {
                                "name": schema_name,
                                "strict": True,
                                "schema": openai_structured_output_schema(schema),
                            },
                        },
                    },
                )
                check_provider_response(response, call, schema_name, schema)
            data = response.json()
            content = data["choices"][0]["message"]["content"]
            payload = json.loads(content) if isinstance(content, str) else content
            usage = data.get("usage", {})
            return LLMResult(
                payload,
                response.headers.get("x-request-id"),
                usage.get("prompt_tokens"),
                usage.get("completion_tokens"),
            )
        except IngestionError:
            raise
        except httpx.TimeoutException as exc:
            raise IngestionError(
                ErrorCode.LLM_TIMEOUT, True, type(exc).__name__
            ) from exc
        except (
            httpx.HTTPError,
            KeyError,
            IndexError,
            TypeError,
            json.JSONDecodeError,
        ) as exc:
            raise IngestionError(
                ErrorCode.LLM_UNAVAILABLE, True, type(exc).__name__
            ) from exc
        finally:
            if owned:
                await client.aclose()


def record_generation(
    call: Stage, result: LLMResult, errors: tuple[str, ...] = ()
) -> None:
    call.usage(result.input_tokens, result.output_tokens)
    call.metadata(
        raw_response=result.payload, provider_request_id=result.provider_request_id
    )
    if errors:
        call.output(result.payload)
        call.metadata(validation_errors=errors)
        call.outcome("invalid", "LLM_INVALID_OUTPUT")


class ResumeParsingService:
    def __init__(self, settings: LLMSettings, provider: StructuredResumeLLM) -> None:
        self.settings = settings
        self.provider = provider

    async def parse(
        self,
        *,
        trusted_text: str,
        candidate_id: UUID,
        telegram_id: int,
        document_id: UUID,
    ) -> ParsedResult:
        if (
            not trusted_text
            or len(trusted_text) > self.settings.max_trusted_text_characters
        ):
            raise IngestionError(ErrorCode.DOCUMENT_RESOURCE_LIMIT, False)
        categories: tuple[str, ...] = ()
        last_result: LLMResult | None = None
        for attempt in range(self.settings.validation_retries + 1):
            with stage(
                "llm.structured_parse", kind="generation", model=self.settings.model
            ) as call:
                set_trace(
                    llm_model=self.settings.model,
                    parse_prompt_version=self.settings.prompt_version,
                    profile_schema_version=self.settings.schema_version,
                )
                call.counts(validationAttempt=attempt + 1)
                last_result = await self.provider.parse(
                    trusted_text, CVExtraction.model_json_schema(), categories
                )
                categories = envelope_errors(
                    last_result.payload, self.settings.schema_version
                )
                if not categories:
                    validator = CVValidator()
                    extraction = validator.validate(last_result.payload)
                    profile = to_parsed_profile(
                        extraction,
                        candidate_id=candidate_id,
                        telegram_id=telegram_id,
                        document_id=document_id,
                    )
                    register_name(extraction.candidate.full_name)
                    record_generation(call, last_result)
                    call.counts(droppedItems=validator.dropped)
                    call.metadata(validation_warnings=validator.warnings)
                    call.outcome(
                        "success_with_warnings" if validator.warnings else "success"
                    )
                    call.output(profile)
                    return ParsedResult(
                        profile,
                        last_result.provider_request_id,
                        last_result.input_tokens,
                        last_result.output_tokens,
                        attempt,
                        tuple(validator.warnings),
                    )
                call.counts(droppedItems=0)
                # Even a rejected profile can repeat a known name in free text.
                match last_result.payload:
                    case {"candidate": {"full_name": str(name)}}:
                        register_name(name)
                record_generation(call, last_result, categories)
        raise IngestionError(
            ErrorCode.LLM_INVALID_OUTPUT, False, ",".join(categories)[:512]
        )


__all__ = [
    "HTTPStructuredResumeLLM",
    "LLMResult",
    "OpenAIStructuredOutputClient",
    "ParsedResult",
    "ResumeParsingService",
    "StructuredResumeLLM",
    "openai_structured_output_schema",
]
