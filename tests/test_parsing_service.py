"""LLM boundary and bounded validation-retry tests."""

import json
from uuid import uuid4

import httpx
import pytest

from job_matching.core.config import LLMSettings
from job_matching.domain import ErrorCode, IngestionError
from job_matching.schemas.extraction import CVExtraction
from job_matching.services.parsing import (
    HTTPStructuredResumeLLM,
    LLMResult,
    ResumeParsingService,
)
from tests.test_profile_schema import nested_cv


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
                "choices": [{"message": {"content": json.dumps(nested_cv())}}],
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
            CVExtraction.model_json_schema(),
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
    assert "date" in formats and "uuid" not in formats
    assert object_count > 1
    assert captured["max_completion_tokens"] == 8000
    assert "max_tokens" not in captured
    assert "validation_categories" not in captured
    assert "validation_error" in captured["messages"][0]["content"]
    assert "candidate-profile-v2" in captured["messages"][0]["content"]
    assert all(
        term not in captured["messages"][0]["content"]
        for term in ("MUST", "CRITICAL", "Do not", "25", "relationship reference")
    )


@pytest.mark.asyncio
async def test_invalid_then_valid_output_uses_safe_bounded_feedback() -> None:
    invalid = nested_cv()
    del invalid["candidate"]["full_name"]
    provider = SequenceProvider([invalid, nested_cv()])
    service = ResumeParsingService(LLMSettings(validation_retries=1), provider)
    result = await service.parse(
        trusted_text="Synthetic resume",
        candidate_id=uuid4(),
        telegram_id=123,
        document_id=uuid4(),
    )
    assert result.validation_retries == 1
    assert provider.feedback[0] == ()
    assert "candidate.full_name: Field required" in provider.feedback[1]


@pytest.mark.asyncio
async def test_validation_exhaustion_is_terminal() -> None:
    invalid = {"schema_version": "candidate-profile-v2"}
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
    invalid = nested_cv()
    invalid["schema_version"] = "unexpected-version"
    provider = SequenceProvider([invalid, nested_cv()])
    service = ResumeParsingService(LLMSettings(validation_retries=1), provider)

    await service.parse(
        trusted_text="Synthetic",
        candidate_id=uuid4(),
        telegram_id=1,
        document_id=uuid4(),
    )

    assert provider.feedback == [(), ("schema_version: expected candidate-profile-v2",)]


async def test_item_validation_feedback_is_specific_but_contains_no_values():
    invalid = nested_cv()
    invalid["roles"][0]["periods"] += [
        {"from": "2023-01-01", "to": "2020-01-01"},
        {"from": "private@example.org"},
    ]
    invalid["roles"][0]["periods"][0]["seniority"] = "L5"
    invalid["location"] = {"city": "Remote", "country": "UTC+3"}
    result = await ResumeParsingService(
        LLMSettings(), SequenceProvider([invalid])
    ).parse(
        trusted_text="Resume", candidate_id=uuid4(), telegram_id=1, document_id=uuid4()
    )
    assert not result.validation_retries and len(result.profile.candidate_roles) == 1
    assert not result.profile.locations
    feedback = str(result.validation_warnings)
    assert "private" not in feedback and "L5" not in feedback
    assert (
        "roles[0].periods[1]" in feedback
        and "location" in feedback
        and "seniority" in feedback
    )


def test_llm_domain_schema_exposes_definitions_and_enums():
    schema = CVExtraction.model_json_schema()
    for definition in [schema, *schema["$defs"].values()]:
        for field in definition.get("properties", {}).values():
            assert field["description"] and "do not" not in field["description"].lower()
    for name in (
        "Seniority",
        "Proficiency",
        "EngagementType",
        "ProjectType",
        "SkillCategory",
    ):
        assert schema["$defs"][name]["enum"]


@pytest.mark.parametrize(
    ("country", "expected"),
    [
        ("ET", "Ethiopia"),
        ("Federal Democratic Republic of Ethiopia", "Ethiopia"),
        ("not a country", None),
    ],
)
async def test_location_in_snapshot_requires_resolvable_country(country, expected):
    payload = nested_cv()
    payload["location"] = {"city": "Addis Ababa", "country": country}
    result = await ResumeParsingService(
        LLMSettings(), SequenceProvider([payload])
    ).parse(trusted_text="CV", candidate_id=uuid4(), telegram_id=1, document_id=uuid4())
    assert [location.country for location in result.profile.locations] == (
        [expected] if expected else []
    )
    assert bool(result.validation_warnings) == (expected is None)
