"""LLM boundary and bounded validation-retry tests."""

import json
from uuid import uuid4

import httpx
import pytest
from pydantic import ValidationError

from job_matching.core.config import LLMSettings
from job_matching.domain import ErrorCode, IngestionError
from job_matching.schemas import LLMProfile
from job_matching.services.parsing import (
    HTTPStructuredResumeLLM,
    LLMResult,
    ResumeParsingService,
)
from tests.test_profile_schema import minimal_payload


class SequenceProvider:
    def __init__(self, payloads: list[dict]) -> None:
        self.payloads = payloads
        self.feedback: list[tuple[str, ...]] = []

    async def parse(
        self, trusted_text: str, schema: dict, validation_categories: tuple[str, ...]
    ) -> LLMResult:
        self.feedback.append(validation_categories)
        return LLMResult(self.payloads.pop(0), "safe-provider-id", 10, 20)


@pytest.mark.asyncio
async def test_http_provider_sends_openai_compatible_structured_schema() -> None:
    captured: dict = {}

    async def handler(request: httpx.Request) -> httpx.Response:
        captured.update(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "choices": [
                    {"message": {"content": json.dumps(minimal_payload())}}
                ],
                "usage": {"prompt_tokens": 10, "completion_tokens": 20},
            },
            headers={"x-request-id": "provider-request-id"},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = HTTPStructuredResumeLLM(
            LLMSettings(
                endpoint="https://api.openai.test/v1/chat/completions",
                api_key="test-key",
                model="gpt-5",
                max_output_tokens=8000,
            ),
            client,
        )
        await provider.parse(
            "Synthetic resume",
            LLMProfile.model_json_schema(),
            ("validation_error",),
        )

    request_schema = captured["response_format"]["json_schema"]["schema"]
    formats: set[str] = set()
    object_count = 0

    def collect_formats(value: object) -> None:
        nonlocal object_count
        if isinstance(value, dict):
            assert "default" not in value
            properties = value.get("properties")
            if isinstance(properties, dict):
                object_count += 1
                assert value["required"] == list(properties)
                assert value["additionalProperties"] is False
            if isinstance(value.get("format"), str):
                formats.add(value["format"])
            for child in value.values():
                collect_formats(child)
        elif isinstance(value, list):
            for child in value:
                collect_formats(child)

    collect_formats(request_schema)
    assert "uri" not in formats
    assert {"date", "uuid"} <= formats
    assert object_count > 1
    assert captured["max_completion_tokens"] == 8000
    assert "max_tokens" not in captured
    assert "validation_categories" not in captured
    assert "validation_error" in captured["messages"][0]["content"]
    assert "candidate-profile-v1" in captured["messages"][0]["content"]
    assert "relationship reference" in captured["messages"][0]["content"]


@pytest.mark.asyncio
async def test_invalid_then_valid_output_uses_safe_bounded_feedback() -> None:
    invalid = minimal_payload()
    invalid["candidate_skills"][0]["skill_ref"] = "missing"
    provider = SequenceProvider([invalid, minimal_payload()])
    service = ResumeParsingService(LLMSettings(validation_retries=1), provider)
    result = await service.parse(
        trusted_text="Synthetic resume",
        candidate_id=uuid4(),
        telegram_id=123,
        document_id=uuid4(),
    )
    assert result.validation_retries == 1
    assert provider.feedback[0] == ()
    assert all("missing" not in category for category in provider.feedback[1])


@pytest.mark.asyncio
async def test_validation_exhaustion_is_terminal() -> None:
    invalid = {"schema_version": "candidate-profile-v1"}
    service = ResumeParsingService(
        LLMSettings(validation_retries=1), SequenceProvider([invalid, invalid])
    )
    with pytest.raises(IngestionError) as captured:
        await service.parse(
            trusted_text="Synthetic",
            candidate_id=uuid4(),
            telegram_id=1,
            document_id=uuid4(),
        )
    assert captured.value.code == ErrorCode.LLM_INVALID_OUTPUT
    assert captured.value.retryable is False


@pytest.mark.asyncio
async def test_schema_version_mismatch_produces_actionable_retry_feedback() -> None:
    invalid = minimal_payload()
    invalid["schema_version"] = "unexpected-version"
    provider = SequenceProvider([invalid, minimal_payload()])
    service = ResumeParsingService(LLMSettings(validation_retries=1), provider)

    await service.parse(
        trusted_text="Synthetic",
        candidate_id=uuid4(),
        telegram_id=1,
        document_id=uuid4(),
    )

    assert provider.feedback == [(), ("schema_version_mismatch",)]


def test_reference_validation_feedback_is_specific_but_contains_no_values() -> None:
    invalid = minimal_payload()
    invalid["candidate_skills"][0]["skill_ref"] = "sensitive-missing-value"

    with pytest.raises(ValidationError) as captured:
        LLMProfile.model_validate(invalid)

    categories = ResumeParsingService._safe_categories(captured.value)
    assert "dangling" in categories
    assert all("sensitive-missing-value" not in category for category in categories)


def test_llm_domain_schema_exposes_canonical_observed_and_confidence_fields() -> None:
    schema = LLMProfile.model_json_schema()
    skill = schema["$defs"]["Skill"]["properties"]
    assert {"canonicalName", "observedValue", "extractionConfidence"} <= set(skill)
