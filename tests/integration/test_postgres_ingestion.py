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
from job_matching.schemas import ParsedProfile, ProfileFacts
from job_matching.services.extraction import ExtractionResult
from job_matching.services.parsing import ParsedResult
from tests.test_profile_schema import minimal_payload, nested_cv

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
    processing = PostgresProcessingRepository(postgres.pool, embedding_dimensions=2)
    await jobs.accept(command())
    extraction_claim = (await jobs.claim_jobs("worker-a", 1, 120))[0]
    assert await processing.save_extraction(
        extraction_claim,
        ExtractionResult("Synthetic resume", "test", "1", 1),
    )
    parsing_claim = (await jobs.claim_jobs("worker-a", 1, 120))[0]
    payload = minimal_payload()
    payload["candidate_roles"].append(
        {
            "role_ref": "role-1",
            "from_date": "2020-03-01",
            "seniority": "senior",
            "engagement_type": "contract",
        }
    )
    payload["role_projects"] = [{"role_ref": "role-1", "project_ref": "project-1"}]
    payload["skills"][0]["aliases"] = ["py"]
    payload["candidate_skills"][0]["evidence"] = "inferred"
    profile = ParsedProfile.from_facts(
        ProfileFacts.model_validate(payload),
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
        ParsedResult(profile, "safe-provider-id", 10, 20, 0, ("location: invalid",)),
        prompt_version="resume-parse-v2",
        model_id="structured-model",
        projection_version="candidate-profile-v2",
    )

    assert snapshot_id is not None
    assert await processing.load_snapshot(snapshot_id) == profile
    assert (
        await postgres.pool.fetchval(
            "SELECT envelope->'validation_warnings'->>0 FROM candidate_ingestion.parsed_snapshots"
        )
        == "location: invalid"
    )
    assert (
        await postgres.pool.fetchval(
            "SELECT count(*) FROM candidate_ingestion.candidate_role"
        )
        == 2
    )
    assert (
        await postgres.pool.fetchval(
            "SELECT count(*) FROM candidate_ingestion.role_project"
        )
        == 1
    )
    for statement in (
        "UPDATE candidate_ingestion.candidate_role SET seniority='bogus'",
        "UPDATE candidate_ingestion.candidate_role SET engagement_type='bogus'",
    ):
        with pytest.raises(asyncpg.CheckViolationError):
            await postgres.pool.execute(statement)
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


@pytest.mark.integration
@pytest.mark.parametrize("capture", [True, False])
async def test_traceparent_connects_request_retries_and_projection(
    capture, postgres, tmp_path, capsys
):
    import json

    import httpx
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
        InMemorySpanExporter,
    )

    from job_matching.main import create_app
    from job_matching.services.embeddings import (
        EmbeddingEnrichmentService,
        OpenAICompatibleEmbeddingProvider,
    )
    from job_matching.services.parsing import (
        HTTPStructuredResumeLLM,
        ResumeParsingService,
    )
    from job_matching.services.projection import ProjectionResult
    from job_matching.tracing import Tracing
    from job_matching.workers import GraphProjectorWorker, ParsingWorker
    from tests.test_tracing import settings
    from tests.test_upload_api import FakeScanner

    config = settings(capture)
    config.upload.temp_directory = tmp_path
    config.embedding.dimensions = 2
    config.embedding.endpoint = "https://provider.test/embed"
    config.llm.endpoint = "https://provider.test/chat"
    jobs = PostgresIngestionRepository(postgres.pool)
    processing = PostgresProcessingRepository(postgres.pool, embedding_dimensions=2)
    payload = nested_cv()
    payload["location"] = {"city": "Remote", "country": "UTC+3"}
    payload["roles"][0]["description"] = "Synthetic Person led the team"
    invalid = {
        "candidate": {
            "full_name": "Synthetic Person",
            "summary": "Synthetic Person led the team",
        },
    }
    replies = iter([None, invalid, payload])

    def provider(request):
        if request.url.path == "/embed":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"index": i, "embedding": [0.12345, 0.6789]} for i in range(2)
                    ],
                    "usage": {"prompt_tokens": 7},
                },
            )
        reply = next(replies)
        if reply is None:
            return httpx.Response(503)
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": json.dumps(reply)}}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 20},
            },
            headers={"x-request-id": "req-test"},
        )

    class Graph:
        async def project(self, *args, **kwargs):
            return ProjectionResult({}, 0, 0)

    spans = InMemorySpanExporter()
    with Tracing(config, spans):
        app = create_app(config, ingestion_repository=jobs, clamav_client=FakeScanner())
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.post(
                "/api/v1/candidate-ingestions",
                headers={
                    "Authorization": f"Bearer {config.service_credential.get_secret_value()}",
                    "Idempotency-Key": "delivery",
                },
                data={"telegramId": "123456789", "sourceMessageId": "test-message"},
                files={
                    "document": (
                        "Never Record.pdf",
                        Path(
                            "tests/fixtures/candidate_ingestion/valid/kitchen-sink.pdf"
                        ).read_bytes(),
                        "application/pdf",
                    )
                },
            )
            assert response.status_code == 202, response.text
        async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as client:
            worker = ParsingWorker(
                config,
                jobs,
                processing,
                ResumeParsingService(
                    config.llm, HTTPStructuredResumeLLM(config.llm, client)
                ),
                EmbeddingEnrichmentService(
                    config.embedding,
                    OpenAICompatibleEmbeddingProvider(config.embedding, client),
                ),
                "worker",
            )
            assert await worker.run_once() == 1
            assert await worker.run_once() == 1
            await postgres.pool.execute(
                "UPDATE candidate_ingestion.jobs SET available_at=clock_timestamp()"
            )
            assert await worker.run_once() == 1
        assert (
            await GraphProjectorWorker(config, processing, Graph(), "graph").run_once()
            == 1
        )
    finished = spans.get_finished_spans()
    by_name = {s.name: s.attributes for s in finished}
    assert {
        "upload.validate",
        "clamav.scan",
        "postgresql.accept",
        "document.extract",
        "llm.structured_parse",
        "embedding.enrich_profile",
        "postgresql.save_parsed",
    } <= by_name.keys()
    generations = [s.attributes for s in finished if s.name == "llm.structured_parse"]
    assert len(generations) == 3
    assert generations[1]["outcome"] == "invalid"
    assert generations[2]["gen_ai.usage.input_tokens"] == 100
    assert generations[2]["outcome"] == "success_with_warnings"
    assert generations[2]["droppedItems"] == 1
    if capture:
        assert (
            "location"
            in generations[2]["langfuse.observation.metadata.validation_warnings"]
        )
        assert "periods" in generations[2]["langfuse.observation.metadata.raw_response"]
        assert "candidate_roles" in generations[2]["langfuse.observation.output"]
    assert by_name["embedding.enrich_profile"]["gen_ai.usage.input_tokens"] == 7
    assert by_name["postgresql.save_parsed"]["roles"] == 1
    assert all(
        t not in str(by_name)
        for t in (
            "Never Record",
            "Synthetic Person",
            "123456789",
            "alex.kitchen@example.test",
            "202-555-0199",
            "0.12345",
        )
    )
    if capture:

        def output(name):
            return json.loads(by_name[name]["langfuse.observation.output"])

        root_name = "POST /api/v1/candidate-ingestions"
        assert (
            json.loads(by_name[root_name]["langfuse.observation.input"])["size"] == 3576
        )
        assert (
            output(root_name)["jobId"]
            == by_name[root_name]["langfuse.trace.metadata.jobId"]
        )
        assert output(root_name)["status"] == "QUEUED"
        failed = json.loads(generations[1]["langfuse.observation.output"])
        assert failed["candidate"]["full_name"].startswith("[NAME_")
        assert failed["candidate"]["full_name"] in failed["candidate"]["summary"]
        assert output("graph.projection")["outcome"] == "success"
        assert output("ingestion.attempt")["snapshotId"]
        assert by_name["ingestion.attempt"]["langfuse.observation.type"] == "chain"
        assert output("upload.validate")["size"] == 3576
        assert output("clamav.scan")["verdict"] == "clean"
        assert output("postgresql.accept")["documentId"]
        assert "truncated 2000" in output("document.extract")["trusted_text"]
        messages = json.loads(generations[2]["langfuse.observation.input"])
        assert "truncated" not in messages[0]["content"]
        assert "truncated 2000" in messages[1]["content"]
        assert "validation_errors" in str(generations[1])
        assert "req-test" in str(generations[2])
        assert output("llm.structured_parse")["candidate"]["full_name"].startswith(
            "[NAME_"
        )
        assert output("embedding.enrich_profile")[0]["norm"] > 0
        assert output("postgresql.save_parsed")["outboxId"]
    else:
        assert not any(
            "langfuse.observation." + k in str(by_name)
            for k in ("input", "output", "metadata", "model.parameters")
        )

    root = next(s for s in finished if s.name.startswith("POST"))
    attempts = [s for s in finished if s.name == "ingestion.attempt"]
    assert [s.attributes["outcome"] for s in attempts] == [
        "success",
        "retry",
        "success",
    ]
    projection = next(s for s in finished if s.name == "graph.projection")
    assert all(
        s.parent.span_id == root.context.span_id for s in [*attempts, projection]
    )
    assert all(s.context.trace_id == root.context.trace_id for s in finished)
    assert all(
        s.attributes["langfuse.trace.metadata.jobId"] == response.json()["jobId"]
        for s in finished
    )
    events = [
        json.loads(line)
        for line in capsys.readouterr().err.splitlines()
        if line.startswith("{")
    ]
    assert {e["traceId"] for e in events if "traceId" in e} == {
        format(root.context.trace_id, "032x")
    }
    assert (
        await postgres.pool.fetchval(
            "SELECT count(*) FROM candidate_ingestion.schema_migrations WHERE version LIKE '0002%'"
        )
        == 1
    )


@pytest.mark.integration
@pytest.mark.parametrize("parent", [None, "00-" + "1" * 32 + "-" + "2" * 16 + "-00"])
async def test_legacy_and_unsampled_jobs(postgres, parent):
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
        InMemorySpanExporter,
    )

    from job_matching.tracing import Tracing
    from job_matching.workers import ParsingWorker
    from tests.test_tracing import settings

    jobs = PostgresIngestionRepository(postgres.pool)
    accepted = await jobs.accept(command())
    await postgres.pool.execute(
        "UPDATE candidate_ingestion.jobs SET traceparent=$1", parent
    )
    config = settings()
    spans = InMemorySpanExporter()
    with Tracing(config, spans):
        worker = ParsingWorker(
            config,
            jobs,
            PostgresProcessingRepository(postgres.pool),
            None,
            None,
            "worker",
        )
        assert await worker.run_once() == 1
    if parent:
        assert not spans.get_finished_spans()
    else:
        attempt = spans.get_finished_spans()[-1]
        assert attempt.parent is None
        assert attempt.attributes["langfuse.trace.metadata.jobId"] == str(
            accepted.job_id
        )
        assert attempt.attributes["outcome"] == "failed"


@pytest.mark.integration
@pytest.mark.parametrize("terminal", [True, False])
async def test_concurrent_claims_serialize_candidates_across_lease_expiry(
    postgres, terminal
):
    from dataclasses import replace

    jobs = PostgresIngestionRepository(postgres.pool)
    processing = PostgresProcessingRepository(postgres.pool)
    snapshots = []
    for index, telegram in enumerate([111, 111, 222]):
        await jobs.accept(
            replace(
                command(),
                telegram_id=telegram,
                source_message_id=str(index),
                idempotency_key=str(index),
            )
        )
        (claim,) = await jobs.claim_jobs("parser", 1, 60)
        assert await processing.save_extraction(
            claim, ExtractionResult("Synthetic", "test", "1", 1)
        )
        (claim,) = await jobs.claim_jobs("parser", 1, 60)
        profile = ParsedProfile.from_facts(
            ProfileFacts.model_validate(minimal_payload()),
            candidate_id=claim.candidate_id,
            document_id=claim.document_id,
            telegram_id=telegram,
        )
        snapshots.append(
            await processing.save_parsed(
                claim,
                ParsedResult(profile, None, None, None, 0),
                prompt_version="v2",
                model_id="test",
                projection_version="v2",
            )
        )
    batches = await asyncio.gather(
        *(processing.claim_outbox(owner, 1, 60) for owner in ("a", "b"))
    )
    claims = {batch[0].snapshot_id: batch[0] for batch in batches}
    assert set(claims) == {snapshots[0], snapshots[2]}
    assert await processing.claim_outbox("c", 2, 60) == []
    await postgres.pool.execute(
        "UPDATE candidate_ingestion.graph_outbox SET lease_expires_at=clock_timestamp() WHERE snapshot_id=$1",
        snapshots[0],
    )
    (old,) = await processing.claim_outbox("d", 2, 60)
    assert old.snapshot_id == snapshots[0] and old.skipped_for_ordering == 1
    if terminal:
        assert await processing.retry_outbox(
            old,
            error_code="GRAPH_DATA_INVALID",
            retryable=False,
            delay_seconds=0,
            diagnostic="invalid",
        )
    else:
        assert await processing.complete_outbox(old)
    (new,) = await processing.claim_outbox("e", 2, 60)
    assert new.snapshot_id == snapshots[1] and new.older_projected == int(not terminal)


@pytest.mark.integration
@pytest.mark.skipif(
    not os.getenv("TEST_NEO4J_URI"), reason="TEST_NEO4J_URI is not configured"
)
async def test_ordered_replay_is_resumable_and_traced(postgres):
    from dataclasses import replace
    from uuid import uuid4

    from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
        InMemorySpanExporter,
    )

    from job_matching.core.config import Neo4jSettings
    from job_matching.db import Neo4jConnector
    from job_matching.db.neo4j_schema import CandidateGraphSchema
    from job_matching.services.projection import CandidateGraphProjector
    from job_matching.tracing import Tracing
    from scripts.candidate_graph import replay
    from tests.test_tracing import settings

    config = Neo4jSettings(
        uri=os.getenv("TEST_NEO4J_URI"),
        username=os.getenv("TEST_NEO4J_USERNAME", "neo4j"),
        password=os.getenv("TEST_NEO4J_PASSWORD", ""),
        database=os.getenv("TEST_NEO4J_DATABASE", "neo4j"),
    )
    graph = Neo4jConnector(config, environment="testing")
    await graph.start()
    try:
        await CandidateGraphSchema(graph, 1536).apply()
        jobs = PostgresIngestionRepository(postgres.pool)
        processing = PostgresProcessingRepository(postgres.pool)
        telegram = uuid4().int % 8_000_000_000_000_000_000
        for description in ("Old", "Updated"):
            await jobs.accept(
                replace(
                    command(),
                    telegram_id=telegram,
                    source_message_id=description,
                    idempotency_key=description,
                )
            )
            (claim,) = await jobs.claim_jobs("parser", 1, 60)
            assert await processing.save_extraction(
                claim, ExtractionResult("Synthetic", "test", "1", 1)
            )
            (claim,) = await jobs.claim_jobs("parser", 1, 60)
            data = minimal_payload()
            data["roles"][0]["description"] = description
            profile = ParsedProfile.from_facts(
                ProfileFacts.model_validate(data),
                candidate_id=claim.candidate_id,
                telegram_id=telegram,
                document_id=claim.document_id,
            )
            await processing.save_parsed(
                claim,
                ParsedResult(profile, None, None, None, 0),
                prompt_version="v2",
                model_id="test",
                projection_version=config.schema_version,
            )
        projector = CandidateGraphProjector(graph, config)
        for _ in range(2):
            spans = InMemorySpanExporter()
            with Tracing(settings(), spans):
                assert await replay(postgres, projector) == 2
            roots = [
                s for s in spans.get_finished_spans() if s.name == "replay.project"
            ]
            assert len({s.context.trace_id for s in roots}) == 2
            assert [
                s.attributes["langfuse.trace.metadata.position"] for s in roots
            ] == ["1", "2"]
            result = await graph.execute_read(
                "CYPHER 25 MATCH (:Candidate {telegramId:$id})-[:HAS_EXPERIENCE_IN]->(r:Role) RETURN r.description AS description",
                {"id": telegram},
            )
            assert [r["description"] for r in result.records] == ["Updated"]
    finally:
        await graph.close()
