"""One bounded strict-output LLM boundary for job-description intent."""

from __future__ import annotations

from typing import Protocol

from pydantic import ValidationError

from job_matching.core.config import LLMSettings
from job_matching.domain import ErrorCode, IngestionError
from job_matching.schemas.matching import RawSearchIntent
from job_matching.services.parsing import (
    LLMResult,
    OpenAIStructuredOutputClient,
    record_generation,
)
from job_matching.tracing import set_trace, stage

SEARCH_INTENT_SCHEMA_VERSION = "candidate-search-intent-v1"


class StructuredSearchLLM(Protocol):
    async def extract(
        self,
        job_description: str,
        schema: dict,
        validation_categories: tuple[str, ...],
    ) -> LLMResult: ...


class HTTPStructuredSearchLLM:
    def __init__(self, settings: LLMSettings, client=None) -> None:
        self.settings = settings
        self.client = OpenAIStructuredOutputClient(settings, client)

    async def extract(
        self,
        job_description: str,
        schema: dict,
        validation_categories: tuple[str, ...],
    ) -> LLMResult:
        prompt = (
            "Extract only recruiting requirements supported by the supplied job description. "
            f"Set schemaVersion exactly to {SEARCH_INTENT_SCHEMA_VERSION}. Preserve a short "
            "supporting sourceText for each item. Mark requirements "
            "with canonicalName and preserve the JD spelling in observedValue. Mark requirements "
            "mandatory only when the text explicitly requires them. Use location for structured "
            "city/country combinations and experience for numeric years. Put descriptions "
            "of the work to be done into semanticRequirements, worded as general capabilities. Put requirements outside the schema into "
            "unsupportedRequirements. Never output Cypher, database labels, relationship names, "
            "property names, index names, candidate scores, or query instructions."
        )
        if validation_categories:
            prompt += (
                " Correct only these validation categories: "
                + ", ".join(validation_categories)
                + "."
            )
        return await self.client.complete(
            system_prompt=prompt,
            user_text=job_description,
            schema_name="candidate_search_intent",
            schema=schema,
            span_name="llm.search_intent",
        )


class SearchIntentExtractionService:
    def __init__(self, settings: LLMSettings, provider: StructuredSearchLLM) -> None:
        self.settings = settings
        self.provider = provider

    async def extract(self, job_description: str) -> RawSearchIntent:
        if (
            not job_description
            or len(job_description) > self.settings.max_trusted_text_characters
        ):
            raise IngestionError(ErrorCode.DOCUMENT_RESOURCE_LIMIT, False)
        categories: tuple[str, ...] = ()
        for attempt in range(self.settings.validation_retries + 1):
            with stage(
                "llm.search_intent", kind="generation", model=self.settings.model
            ) as call:
                set_trace(
                    intent_schema_version=SEARCH_INTENT_SCHEMA_VERSION,
                    intent_prompt_version=SEARCH_INTENT_SCHEMA_VERSION,
                    llm_model=self.settings.model,
                )
                call.counts(validationAttempt=attempt + 1)
                result = await self.provider.extract(
                    job_description, RawSearchIntent.model_json_schema(), categories
                )
                try:
                    intent = RawSearchIntent.model_validate(result.payload)
                    if intent.schema_version == SEARCH_INTENT_SCHEMA_VERSION:
                        record_generation(call, result)
                        call.output(intent)
                        return intent
                    categories = ("schema_version_mismatch",)
                except ValidationError as exc:
                    categories = self._safe_categories(exc)
                record_generation(call, result, categories)
        raise IngestionError(
            ErrorCode.LLM_INVALID_OUTPUT, False, ",".join(categories)[:512]
        )

    @staticmethod
    def _safe_categories(exc: ValidationError) -> tuple[str, ...]:
        return tuple(
            sorted(
                {
                    (
                        "_".join(str(part) for part in item.get("loc", ())[:2])
                        + "_"
                        + str(item["type"])
                    )[:128]
                    for item in exc.errors(include_input=False)
                }
            )
        )


__all__ = [
    "HTTPStructuredSearchLLM",
    "SEARCH_INTENT_SCHEMA_VERSION",
    "SearchIntentExtractionService",
    "StructuredSearchLLM",
]
