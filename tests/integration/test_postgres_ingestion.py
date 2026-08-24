"""PostgreSQL migration, idempotency, lease, and authority integration tests."""

from __future__ import annotations

import asyncio
import os
from datetime import UTC, datetime
from pathlib import Path

import asyncpg
import pytest

from job_matching.core.config import PostgresSettings
from job_matching.db import MigrationRunner, PostgresConnector
from job_matching.domain import ErrorCode, JobState
from job_matching.repositories import (
    AcceptanceCommand,
    PostgresIngestionRepository,
    ValidatedDocument,
)
from job_matching.repositories.processing import PostgresProcessingRepository
from job_matching.schemas import LLMProfile, ParsedProfile
from job_matching.services.extraction import ExtractionResult
from job_matching.services.parsing import ParsedResult
from tests.test_profile_schema import minimal_payload

DSN = os.getenv("TEST_POSTGRES_DSN")
pytestmark = pytest.mark.skipif(not DSN, reason="TEST_POSTGRES_DSN is not configured")


@pytest.fixture
async def postgres() -> PostgresConnector:
    connector = PostgresConnector(
        PostgresSettings(dsn=DSN, min_pool_size=1, max_pool_size=5)
    )
    await connector.start()
    await connector.pool.execute("DROP SCHEMA IF EXISTS candidate_ingestion CASCADE")
    await MigrationRunner(connector, Path("migrations/candidate_ingestion")).apply()
    yield connector
    await connector.close()


def command() -> AcceptanceCommand:
    return AcceptanceCommand(
        caller_id="integration-caller",
        source_message_id="synthetic-message",
        idempotency_key="synthetic-delivery",
        telegram_id=9223372036854770000,
        request_id="request",
        trace_id="trace",
        retention_days=30,
        document=ValidatedDocument(
            "resume.pdf",
            "PDF",
            "application/pdf",
            b"%PDF-synthetic",
            b"x" * 32,
            "test",
            "1",
            "synthetic",
            datetime.now(UTC),
        ),
    )


@pytest.mark.integration
async def test_migration_is_repeatable_and_duplicate_acceptance_is_atomic(
    postgres: PostgresConnector,
) -> None:
    assert (
        await MigrationRunner(postgres, Path("migrations/candidate_ingestion")).apply()
        == []
    )
    repository = PostgresIngestionRepository(postgres.pool)
    results = await asyncio.gather(*(repository.accept(command()) for _ in range(5)))
    assert len({result.job_id for result in results}) == 1
    assert (
        await postgres.pool.fetchval("SELECT count(*) FROM candidate_ingestion.jobs")
        == 1
    )
    assert (
        await postgres.pool.fetchval(
            "SELECT count(*) FROM candidate_ingestion.documents"
        )
        == 1
    )


@pytest.mark.integration
async def test_skip_locked_claim_has_one_live_owner_and_expired_lease_is_reclaimable(
    postgres: PostgresConnector,
) -> None:
    repository = PostgresIngestionRepository(postgres.pool)
    await repository.accept(command())
    first, second = await asyncio.gather(
        repository.claim_jobs("worker-a", 1, 120),
        repository.claim_jobs("worker-b", 1, 120),
    )
    assert sum(map(len, (first, second))) == 1
    claim = (first or second)[0]
    await postgres.pool.execute(
        "UPDATE candidate_ingestion.jobs SET lease_expires_at=clock_timestamp()-interval '1 second' WHERE job_id=$1",
        claim.job_id,
    )
    reclaimed = await repository.claim_jobs("worker-c", 1, 120)
    assert len(reclaimed) == 1
    assert reclaimed[0].lease_version > claim.lease_version
    assert not await repository.heartbeat(claim, 120)


@pytest.mark.integration
async def test_retryable_failure_is_persisted_and_clears_the_lease(
    postgres: PostgresConnector,
) -> None:
    repository = PostgresIngestionRepository(postgres.pool)
    accepted = await repository.accept(command())
    claim = (await repository.claim_jobs("worker-a", 1, 120))[0]

    assert await repository.retry_or_fail(
        claim,
        ErrorCode.LLM_UNAVAILABLE,
        retryable=True,
        delay_seconds=2,
        diagnostic="ConnectError",
    )

    job = await postgres.pool.fetchrow(
        "SELECT state,completed_at,lease_owner,lease_expires_at,lease_heartbeat_at "
        "FROM candidate_ingestion.jobs WHERE job_id=$1",
        accepted.job_id,
    )
    attempt = await postgres.pool.fetchrow(
        "SELECT completed_at,outcome,error_code,retryable "
        "FROM candidate_ingestion.job_attempts WHERE job_id=$1 AND attempt_number=$2",
        accepted.job_id,
        claim.attempt_number,
    )
    assert job["state"] == JobState.RETRY_SCHEDULED.value
    assert job["completed_at"] is None
    assert job["lease_owner"] is None
    assert job["lease_expires_at"] is None
    assert job["lease_heartbeat_at"] is None
    assert attempt["completed_at"] is not None
    assert attempt["outcome"] == "retry"
    assert attempt["error_code"] == ErrorCode.LLM_UNAVAILABLE.value
    assert attempt["retryable"] is True


@pytest.mark.integration
async def test_terminal_failure_is_persisted_with_failed_outcome(
    postgres: PostgresConnector,
) -> None:
    repository = PostgresIngestionRepository(postgres.pool)
    accepted = await repository.accept(command())
    claim = (await repository.claim_jobs("worker-a", 1, 120))[0]

    assert await repository.retry_or_fail(
        claim,
        ErrorCode.LLM_INVALID_OUTPUT,
        retryable=False,
        delay_seconds=0,
        diagnostic="validation_error",
    )

    job = await postgres.pool.fetchrow(
        "SELECT state,completed_at,lease_owner,lease_expires_at,lease_heartbeat_at "
        "FROM candidate_ingestion.jobs WHERE job_id=$1",
        accepted.job_id,
    )
    attempt = await postgres.pool.fetchrow(
        "SELECT completed_at,outcome,error_code,retryable "
        "FROM candidate_ingestion.job_attempts WHERE job_id=$1 AND attempt_number=$2",
        accepted.job_id,
        claim.attempt_number,
    )
    assert job["state"] == JobState.FAILED.value
    assert job["completed_at"] is not None
    assert job["lease_owner"] is None
    assert job["lease_expires_at"] is None
    assert job["lease_heartbeat_at"] is None
    assert attempt["completed_at"] is not None
    assert attempt["outcome"] == "failed"
    assert attempt["error_code"] == ErrorCode.LLM_INVALID_OUTPUT.value
    assert attempt["retryable"] is False


@pytest.mark.integration
async def test_api_role_cannot_read_document_body(postgres: PostgresConnector) -> None:
    await PostgresIngestionRepository(postgres.pool).accept(command())
    async with postgres.pool.acquire() as connection, connection.transaction():
        await connection.execute("SET LOCAL ROLE candidate_ingestion_api")
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await connection.fetchval(
                "SELECT body FROM candidate_ingestion.documents LIMIT 1"
            )


@pytest.mark.integration
async def test_parsed_snapshot_stores_role_and_project_embeddings_atomically(
    postgres: PostgresConnector,
) -> None:
    jobs = PostgresIngestionRepository(postgres.pool)
    processing = PostgresProcessingRepository(
        postgres.pool, embedding_dimensions=2
    )
    await jobs.accept(command())
    extraction_claim = (await jobs.claim_jobs("worker-a", 1, 120))[0]
    assert await processing.save_extraction(
        extraction_claim,
        ExtractionResult("Synthetic resume", "test", "1", 1),
    )
    parsing_claim = (await jobs.claim_jobs("worker-a", 1, 120))[0]
    profile = ParsedProfile.from_llm(
        LLMProfile.model_validate(minimal_payload()),
        candidate_id=parsing_claim.candidate_id,
        telegram_id=parsing_claim.telegram_id,
        document_id=parsing_claim.document_id,
    )
    profile = profile.model_copy(
        update={
            "roles": [
                item.model_copy(
                    update={"embedding": [0.1, 0.2], "embedding_model": "owned-model"}
                )
                for item in profile.roles
            ],
            "projects": [
                item.model_copy(
                    update={"embedding": [0.3, 0.4], "embedding_model": "owned-model"}
                )
                for item in profile.projects
            ],
        }
    )

    snapshot_id = await processing.save_parsed(
        parsing_claim,
        ParsedResult(profile, "safe-provider-id", 10, 20, 0),
        prompt_version="resume-parse-v1",
        model_id="structured-model",
        projection_version="candidate-profile-v1",
    )

    assert snapshot_id is not None
    role = await postgres.pool.fetchrow(
        "SELECT embedding,embedding_model,embedding_dimension FROM candidate_ingestion.roles WHERE snapshot_id=$1",
        snapshot_id,
    )
    project = await postgres.pool.fetchrow(
        "SELECT embedding,embedding_model,embedding_dimension FROM candidate_ingestion.projects WHERE snapshot_id=$1",
        snapshot_id,
    )
    assert list(role["embedding"]) == [0.1, 0.2]
    assert role["embedding_model"] == "owned-model"
    assert role["embedding_dimension"] == 2
    assert list(project["embedding"]) == [0.3, 0.4]
    assert project["embedding_model"] == "owned-model"
    assert project["embedding_dimension"] == 2
    assert (
        await postgres.pool.fetchval(
            "SELECT count(*) FROM candidate_ingestion.graph_outbox WHERE snapshot_id=$1",
            snapshot_id,
        )
        == 1
    )
