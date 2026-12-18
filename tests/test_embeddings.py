"""Application-owned canonical embedding and provider boundary tests."""

from uuid import uuid4

import httpx
import pytest

from job_matching.core.config import EmbeddingSettings
from job_matching.domain import ErrorCode, IngestionError
from job_matching.repositories.processing import PostgresProcessingRepository
from job_matching.schemas import LLMProfile, ParsedProfile
from job_matching.services.embeddings import (
    EmbeddingEnrichmentService,
    OpenAICompatibleEmbeddingProvider,
    project_embedding_text,
    role_embedding_text,
)
from job_matching.services.parsing import ParsedResult
from tests.test_profile_schema import minimal_payload


def parsed_profile(payload: dict | None = None) -> ParsedProfile:
    return ParsedProfile.from_llm(
        LLMProfile.model_validate(payload or minimal_payload()),
        candidate_id=uuid4(),
        telegram_id=123,
        document_id=uuid4(),
    )


def test_role_embedding_text_is_canonical_and_relationship_aware() -> None:
    payload = minimal_payload()
    payload["roles"][0].update(
        title="  Senior\n Engineer  ",
        employment_type=" Full   time ",
        description="Built\t reliable systems.",
    )
    payload["organizations"] = [
        {"local_id": "org-z", "name": " Zebra  Labs "},
        {"local_id": "org-a", "name": "alpha labs"},
    ]
    payload["role_organizations"] = [
        {"role_ref": "role-1", "organization_ref": "org-z"},
        {"role_ref": "role-1", "organization_ref": "org-a"},
    ]

    text = role_embedding_text(parsed_profile(payload), "role-1")

    assert text == (
        "title: Senior Engineer\n"
        "employment_type: Full time\n"
        "description: Built reliable systems.\n"
        "organizations: alpha labs | Zebra Labs\n"
        "skills: Python"
    )


def test_project_embedding_text_omits_empty_fields_and_sorts_skills() -> None:
    payload = minimal_payload()
    payload["projects"][0].update(
        name=" Graph\n Search ", project_type=None, description="  "
    )
    payload["skills"] = [
        {"local_id": "skill-z", "name": "Zig"},
        {"local_id": "skill-a", "name": "async   Python"},
    ]
    payload["candidate_skills"] = []
    payload["role_skills"] = []
    payload["project_skills"] = [
        {"project_ref": "project-1", "skill_ref": "skill-z"},
        {"project_ref": "project-1", "skill_ref": "skill-a"},
    ]

    text = project_embedding_text(parsed_profile(payload), "project-1")

    assert text == "name: Graph Search\nskills: async Python | Zig"
    assert "project_type" not in text
    assert "description" not in text


@pytest.mark.asyncio
async def test_provider_maps_batch_results_by_index() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        assert request.url == httpx.URL("https://embed.example/v1/embeddings")
        return httpx.Response(
            200,
            json={
                "data": [
                    {"index": 1, "embedding": [0.3, 0.4]},
                    {"index": 0, "embedding": [0.1, 0.2]},
                ]
            },
        )

    settings = EmbeddingSettings(
        endpoint="https://embed.example/v1/embeddings",
        api_key="synthetic-secret",
        model="embed-model",
        dimensions=2,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        vectors = await OpenAICompatibleEmbeddingProvider(settings, client).embed(
            ["first", "second"]
        )

    assert vectors == [[0.1, 0.2], [0.3, 0.4]]


def provider_settings() -> EmbeddingSettings:
    return EmbeddingSettings(
        endpoint="https://embed.example/v1/embeddings",
        api_key="synthetic-secret",
        model="embed-model",
        dimensions=2,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "code", "retryable"),
    [
        (429, ErrorCode.EMBEDDING_RATE_LIMITED, True),
        (503, ErrorCode.EMBEDDING_UNAVAILABLE, True),
        (401, ErrorCode.EMBEDDING_AUTHENTICATION_FAILED, False),
        (400, ErrorCode.EMBEDDING_CONFIGURATION_INVALID, False),
    ],
)
async def test_provider_classifies_http_failures_without_body_leakage(
    status: int, code: ErrorCode, retryable: bool
) -> None:
    sentinel = "provider-body-must-not-leak"

    async def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, text=sentinel)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = OpenAICompatibleEmbeddingProvider(provider_settings(), client)
        with pytest.raises(IngestionError) as captured:
            await provider.embed(["source-text-must-not-leak"])

    assert captured.value.code == code
    assert captured.value.retryable is retryable
    assert sentinel not in repr(captured.value)
    assert "source-text-must-not-leak" not in repr(captured.value)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("failure", "code"),
    [
        (httpx.ReadTimeout("timed out"), ErrorCode.EMBEDDING_TIMEOUT),
        (httpx.ConnectError("offline"), ErrorCode.EMBEDDING_UNAVAILABLE),
    ],
)
async def test_provider_network_failures_are_retryable(
    failure: Exception, code: ErrorCode
) -> None:
    async def handler(_request: httpx.Request) -> httpx.Response:
        raise failure

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(IngestionError) as captured:
            await OpenAICompatibleEmbeddingProvider(
                provider_settings(), client
            ).embed(["safe synthetic input"])

    assert captured.value.code == code
    assert captured.value.retryable is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("data", "code"),
    [
        ([{"index": 0, "embedding": [0.1]}], ErrorCode.EMBEDDING_CONFIGURATION_INVALID),
        ([{"index": 0, "embedding": [float("nan"), 0.2]}], ErrorCode.EMBEDDING_INVALID_RESPONSE),
        ([{"index": 0, "embedding": [float("inf"), 0.2]}], ErrorCode.EMBEDDING_INVALID_RESPONSE),
        ([{"index": 0, "embedding": ["bad", 0.2]}], ErrorCode.EMBEDDING_INVALID_RESPONSE),
        ([{"index": 1, "embedding": [0.1, 0.2]}], ErrorCode.EMBEDDING_INVALID_RESPONSE),
        (
            [
                {"index": 0, "embedding": [0.1, 0.2]},
                {"index": 0, "embedding": [0.3, 0.4]},
            ],
            ErrorCode.EMBEDDING_INVALID_RESPONSE,
        ),
    ],
)
async def test_provider_rejects_invalid_vectors_and_indexes(
    data: list[dict], code: ErrorCode
) -> None:
    async def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": data})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(IngestionError) as captured:
            await OpenAICompatibleEmbeddingProvider(
                provider_settings(), client
            ).embed(["safe synthetic input"])

    assert captured.value.code == code


class RecordingEmbeddingProvider:
    def __init__(self, dimensions: int) -> None:
        self.dimensions = dimensions
        self.calls: list[list[str]] = []

    async def embed(self, texts: list[str]) -> list[list[float]]:
        self.calls.append(texts)
        return [
            [float(len(self.calls)), float(index + 1)][: self.dimensions]
            for index, _text in enumerate(texts)
        ]


@pytest.mark.asyncio
async def test_enrichment_batches_all_entities_and_returns_a_new_result() -> None:
    payload = minimal_payload()
    payload["projects"].append(
        {"local_id": "project-2", "name": "Second Project"}
    )
    payload["candidate_projects"].append({"project_ref": "project-2"})
    original_profile = parsed_profile(payload)
    original_profile = original_profile.model_copy(
        update={
            "roles": [
                original_profile.roles[0].model_copy(
                    update={
                        "embedding": [99.0, 99.0],
                        "embedding_model": "untrusted-parser-model",
                    }
                )
            ]
        }
    )
    parsed = ParsedResult(original_profile, "provider-id", 10, 20, 1)
    provider = RecordingEmbeddingProvider(2)
    service = EmbeddingEnrichmentService(
        EmbeddingSettings(model="owned-model", dimensions=2, batch_size=2),
        provider,
    )

    enriched = await service.enrich(parsed)

    assert len(provider.calls) == 2
    assert [len(batch) for batch in provider.calls] == [2, 1]
    assert all(item.embedding for item in enriched.profile.roles)
    assert all(item.embedding for item in enriched.profile.projects)
    assert all(
        item.embedding_model == "owned-model"
        for item in [*enriched.profile.roles, *enriched.profile.projects]
    )
    assert enriched.profile.roles[0].embedding != [99.0, 99.0]
    assert parsed.profile.roles[0].embedding == [99.0, 99.0]
    assert enriched.provider_request_id == "provider-id"
    assert enriched.input_tokens == 10
    assert enriched.profile.role_skills == parsed.profile.role_skills


@pytest.mark.asyncio
async def test_enrichment_with_no_roles_or_projects_skips_provider() -> None:
    payload = minimal_payload()
    payload.update(
        roles=[],
        projects=[],
        candidate_roles=[],
        role_organizations=[],
        role_skills=[],
        candidate_projects=[],
        project_skills=[],
    )
    parsed = ParsedResult(parsed_profile(payload), None, None, None, 0)
    provider = RecordingEmbeddingProvider(2)

    enriched = await EmbeddingEnrichmentService(
        EmbeddingSettings(dimensions=2), provider
    ).enrich(parsed)

    assert provider.calls == []
    assert enriched is not parsed
    assert enriched.profile == parsed.profile


@pytest.mark.asyncio
async def test_persistence_rejects_wrong_dimensions_before_database_access() -> None:
    profile = parsed_profile()
    profile = profile.model_copy(
        update={
            "roles": [
                profile.roles[0].model_copy(
                    update={"embedding": [0.1], "embedding_model": "owned-model"}
                )
            ],
            "projects": [
                profile.projects[0].model_copy(
                    update={"embedding": [0.2], "embedding_model": "owned-model"}
                )
            ],
        }
    )
    parsed = ParsedResult(profile, None, None, None, 0)
    repository = PostgresProcessingRepository(object(), embedding_dimensions=2)

    with pytest.raises(IngestionError) as captured:
        await repository.save_parsed(
            None,
            parsed,
            prompt_version="prompt",
            model_id="parser",
            projection_version="projection",
        )

    assert captured.value.code == ErrorCode.EMBEDDING_CONFIGURATION_INVALID
