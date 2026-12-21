"""Deterministic profile embedding documents and provider-owned enrichment."""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import replace
from math import hypot, isfinite
from typing import Any, Protocol

import httpx

from job_matching.core.config import EmbeddingSettings
from job_matching.domain import ErrorCode, IngestionError
from job_matching.observability import metrics
from job_matching.schemas import ParsedProfile
from job_matching.services.parsing import ParsedResult
from job_matching.tracing import Stage, current_stage, set_trace, stage

MAX_EMBEDDING_TEXT_CHARACTERS = 20_000


class EmbeddingProvider(Protocol):
    async def embed(self, texts: list[str]) -> list[list[float]]: ...


class OpenAICompatibleEmbeddingProvider:
    """OpenAI-compatible batch adapter with a PII-safe error surface."""

    def __init__(
        self,
        settings: EmbeddingSettings,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.settings = settings
        self._client = client

    async def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        owned = self._client is None
        client = self._client or httpx.AsyncClient(
            timeout=self.settings.timeout_seconds
        )
        try:
            response = await client.post(
                self.settings.endpoint,
                headers={
                    "Authorization": (
                        f"Bearer {self.settings.api_key.get_secret_value()}"
                    )
                },
                json={
                    "model": self.settings.model,
                    "input": texts,
                    "dimensions": self.settings.dimensions,
                },
            )
            if response.status_code == 429:
                raise IngestionError(ErrorCode.EMBEDDING_RATE_LIMITED, True)
            if response.status_code >= 500:
                raise IngestionError(ErrorCode.EMBEDDING_UNAVAILABLE, True)
            if response.status_code in {401, 403}:
                raise IngestionError(ErrorCode.EMBEDDING_AUTHENTICATION_FAILED, False)
            if response.status_code >= 400:
                raise IngestionError(
                    ErrorCode.EMBEDDING_CONFIGURATION_INVALID,
                    False,
                    f"http_{response.status_code}",
                )
            payload = response.json()
            vectors = self._parse_vectors(payload, len(texts))
            usage = payload.get("usage")
            if isinstance(usage, dict):
                current_stage().usage(
                    usage.get("prompt_tokens", usage.get("total_tokens"))
                )
            return vectors
        except IngestionError:
            raise
        except httpx.TimeoutException as exc:
            raise IngestionError(
                ErrorCode.EMBEDDING_TIMEOUT, True, type(exc).__name__
            ) from exc
        except (httpx.NetworkError, httpx.RemoteProtocolError) as exc:
            raise IngestionError(
                ErrorCode.EMBEDDING_UNAVAILABLE, True, type(exc).__name__
            ) from exc
        except (ValueError, KeyError, TypeError) as exc:
            raise IngestionError(
                ErrorCode.EMBEDDING_INVALID_RESPONSE, True, type(exc).__name__
            ) from exc
        finally:
            if owned:
                await client.aclose()

    def _parse_vectors(self, payload: Any, expected_count: int) -> list[list[float]]:
        if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
            raise IngestionError(ErrorCode.EMBEDDING_INVALID_RESPONSE, True, "shape")
        by_index: dict[int, list[float]] = {}
        for item in payload["data"]:
            if not isinstance(item, dict):
                raise IngestionError(
                    ErrorCode.EMBEDDING_INVALID_RESPONSE, True, "item_shape"
                )
            index, raw_vector = item.get("index"), item.get("embedding")
            if (
                not isinstance(index, int)
                or isinstance(index, bool)
                or index < 0
                or index >= expected_count
                or index in by_index
            ):
                raise IngestionError(
                    ErrorCode.EMBEDDING_INVALID_RESPONSE, True, "result_index"
                )
            if not isinstance(raw_vector, list):
                raise IngestionError(
                    ErrorCode.EMBEDDING_INVALID_RESPONSE, True, "vector_shape"
                )
            if len(raw_vector) != self.settings.dimensions:
                raise IngestionError(
                    ErrorCode.EMBEDDING_CONFIGURATION_INVALID,
                    False,
                    "dimension_mismatch",
                )
            vector: list[float] = []
            for value in raw_vector:
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    raise IngestionError(
                        ErrorCode.EMBEDDING_INVALID_RESPONSE, True, "vector_value"
                    )
                numeric = float(value)
                if not isfinite(numeric):
                    raise IngestionError(
                        ErrorCode.EMBEDDING_INVALID_RESPONSE, True, "vector_value"
                    )
                vector.append(numeric)
            by_index[index] = vector
        if len(by_index) != expected_count:
            raise IngestionError(
                ErrorCode.EMBEDDING_INVALID_RESPONSE, True, "missing_result_index"
            )
        return [by_index[index] for index in range(expected_count)]


def embedding_input(call: Stage, settings: EmbeddingSettings, texts: list[str]) -> None:
    set_trace(embedding_model=settings.model, embedding_dimensions=settings.dimensions)
    call.counts(dimensions=settings.dimensions, batchSize=len(texts))
    call.parameters({"dimensions": settings.dimensions})
    call.input(texts)


def embedding_output(call: Stage, vectors: list[list[float]]) -> None:
    if call.capturing:
        call.output(
            [
                {
                    "sha256": hashlib.sha256(
                        json.dumps(vector, separators=(",", ":")).encode()
                    ).hexdigest(),
                    "norm": hypot(*vector),
                }
                for vector in vectors
            ]
        )


class EmbeddingEnrichmentService:
    def __init__(
        self, settings: EmbeddingSettings, provider: EmbeddingProvider
    ) -> None:
        self.settings = settings
        self.provider = provider

    async def enrich(self, parsed: ParsedResult) -> ParsedResult:
        started = time.perf_counter()
        profile = parsed.profile
        documents = [
            role_embedding_text(profile, item.local_id) for item in profile.roles
        ] + [
            project_embedding_text(profile, item.local_id) for item in profile.projects
        ]
        vectors: list[list[float]] = []
        try:
            for offset in range(0, len(documents), self.settings.batch_size):
                batch = documents[offset : offset + self.settings.batch_size]
                with stage(
                    "embedding.enrich_profile",
                    kind="generation",
                    model=self.settings.model,
                ) as call:
                    embedding_input(call, self.settings, batch)
                    try:
                        result = await self.provider.embed(batch)
                    except IngestionError:
                        metrics.increment("embedding_batches_total", outcome="error")
                        raise
                    else:
                        metrics.increment("embedding_batches_total", outcome="success")
                    if len(result) != len(batch):
                        raise IngestionError(
                            ErrorCode.EMBEDDING_INVALID_RESPONSE,
                            True,
                            "batch_result_count",
                        )
                    vectors.extend(self._validated_vector(vector) for vector in result)
                    embedding_output(call, result)
        except IngestionError as exc:
            metrics.increment(
                "embedding_provider_failures_total", error_code=exc.code.value
            )
            raise
        finally:
            metrics.observe("embedding_duration_seconds", time.perf_counter() - started)

        role_count = len(profile.roles)
        enriched_profile = profile.model_copy(
            update={
                "roles": [
                    item.model_copy(
                        update={
                            "embedding": vectors[index],
                            "embedding_model": self.settings.model,
                        }
                    )
                    for index, item in enumerate(profile.roles)
                ],
                "projects": [
                    item.model_copy(
                        update={
                            "embedding": vectors[role_count + index],
                            "embedding_model": self.settings.model,
                        }
                    )
                    for index, item in enumerate(profile.projects)
                ],
            },
            deep=True,
        )
        for _item in enriched_profile.roles:
            metrics.increment("embedded_entities_total", role="role")
        for _item in enriched_profile.projects:
            metrics.increment("embedded_entities_total", role="project")
        return replace(parsed, profile=enriched_profile)

    def _validated_vector(self, vector: Any) -> list[float]:
        if not isinstance(vector, list) or len(vector) != self.settings.dimensions:
            raise IngestionError(
                ErrorCode.EMBEDDING_CONFIGURATION_INVALID,
                False,
                "dimension_mismatch",
            )
        values: list[float] = []
        for value in vector:
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise IngestionError(
                    ErrorCode.EMBEDDING_INVALID_RESPONSE, True, "vector_value"
                )
            numeric = float(value)
            if not isfinite(numeric):
                raise IngestionError(
                    ErrorCode.EMBEDDING_INVALID_RESPONSE, True, "vector_value"
                )
            values.append(numeric)
        return values


def _normalize(value: str) -> str:
    return " ".join(value.split())


def _ordered(values: list[str]) -> list[str]:
    normalized = [_normalize(value) for value in values if value.strip()]
    return sorted(normalized, key=lambda value: (value.casefold(), value))


def role_embedding_text(profile: ParsedProfile, role_ref: str) -> str:
    role = next(item for item in profile.roles if item.local_id == role_ref)
    organization_refs = {
        item.organization_ref
        for item in profile.role_organizations
        if item.role_ref == role_ref
    }
    skill_refs = {
        item.skill_ref for item in profile.role_skills if item.role_ref == role_ref
    }
    organizations = _ordered(
        [
            item.name
            for item in profile.organizations
            if item.local_id in organization_refs
        ]
    )
    skills = _ordered(
        [item.name for item in profile.skills if item.local_id in skill_refs]
    )
    fields: tuple[tuple[str, str | None], ...] = (
        ("title", role.title),
        ("employment_type", role.employment_type),
        ("description", role.description),
        ("organizations", " | ".join(organizations) or None),
        ("skills", " | ".join(skills) or None),
    )
    text = "\n".join(
        f"{name}: {_normalize(value)}"
        for name, value in fields
        if value and value.strip()
    )
    return text[:MAX_EMBEDDING_TEXT_CHARACTERS]


def project_embedding_text(profile: ParsedProfile, project_ref: str) -> str:
    project = next(item for item in profile.projects if item.local_id == project_ref)
    skill_refs = {
        item.skill_ref
        for item in profile.project_skills
        if item.project_ref == project_ref
    }
    skills = _ordered(
        [item.name for item in profile.skills if item.local_id in skill_refs]
    )
    fields: tuple[tuple[str, str | None], ...] = (
        ("name", project.name),
        ("project_type", project.project_type),
        ("description", project.description),
        ("skills", " | ".join(skills) or None),
    )
    text = "\n".join(
        f"{name}: {_normalize(value)}"
        for name, value in fields
        if value and value.strip()
    )
    return text[:MAX_EMBEDDING_TEXT_CHARACTERS]


__all__ = [
    "EmbeddingEnrichmentService",
    "EmbeddingProvider",
    "MAX_EMBEDDING_TEXT_CHARACTERS",
    "OpenAICompatibleEmbeddingProvider",
    "project_embedding_text",
    "role_embedding_text",
]
