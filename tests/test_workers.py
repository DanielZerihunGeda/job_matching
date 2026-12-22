"""Durable worker policy tests independent of process-local queues."""

import asyncio
from datetime import UTC, datetime
from uuid import uuid4

import pytest

from job_matching.core.config import Settings, WorkerSettings
from job_matching.domain import ErrorCode, IngestionError, JobStage, JobState
from job_matching.repositories import ClaimedJob
from job_matching.repositories.processing import StoredExtraction
from job_matching.schemas import ParsedProfile, ProfileFacts
from job_matching.services.parsing import ParsedResult
from job_matching.workers import ParsingWorker, retry_delay
from tests.test_profile_schema import minimal_payload


def test_retry_delay_is_bounded_exponential_and_deterministic() -> None:
    first = retry_delay("job", 1, 2, 30)
    second = retry_delay("job", 2, 2, 30)
    assert first == retry_delay("job", 1, 2, 30)
    assert 1.5 <= first <= 2.5
    assert 3 <= second <= 5
    assert retry_delay("job", 100, 2, 30) <= 30


def test_worker_implementation_uses_durable_claims_not_background_tasks() -> None:
    source = open("src/job_matching/workers.py", encoding="utf-8").read()
    assert "claim_jobs" in source
    assert "claim_outbox" in source
    assert "BackgroundTasks" not in source


class FailingPersistenceJobs:
    def __init__(self, claim: ClaimedJob) -> None:
        self.claim = claim
        self.claimed = False
        self.failure_recorded = asyncio.Event()

    async def claim_jobs(self, _owner: str, _batch: int, _lease: float):
        if self.claimed:
            return []
        self.claimed = True
        return [self.claim]

    async def retry_or_fail(self, *_args, **_kwargs) -> bool:
        self.failure_recorded.set()
        raise RuntimeError("synthetic persistence failure")

    async def heartbeat(self, *_args, **_kwargs) -> bool:
        return True


class ParsingFailureProcessing:
    async def get_extraction(self, _job_id):
        return StoredExtraction("Synthetic resume", "test", "1")

    async def operational_metrics(self) -> dict[str, float]:
        return {}


class UnavailableParser:
    async def parse(self, **_kwargs):
        raise IngestionError(ErrorCode.LLM_UNAVAILABLE, True, "ConnectError")


class UnusedEmbeddingService:
    async def enrich(self, _parsed):
        raise AssertionError("embedding enrichment should not be called")


@pytest.mark.asyncio
async def test_parsing_worker_stays_ready_when_failure_persistence_raises() -> None:
    claim = ClaimedJob(
        job_id=uuid4(),
        document_id=uuid4(),
        candidate_id=uuid4(),
        telegram_id=1,
        state=JobState.PARSING,
        stage=JobStage.PARSING,
        attempt_number=2,
        lease_owner="worker",
        lease_version=1,
        lease_expires_at=datetime.now(UTC),
        request_id="request",
        trace_id="trace",
    )
    jobs = FailingPersistenceJobs(claim)
    worker = ParsingWorker(
        Settings(
            environment="testing",
            worker=WorkerSettings(
                poll_interval_seconds=0.01,
                lease_seconds=2,
                heartbeat_seconds=0.4,
                stage_timeout_seconds=1,
            ),
        ),
        jobs,
        ParsingFailureProcessing(),
        UnavailableParser(),
        UnusedEmbeddingService(),
        "worker",
    )
    task = asyncio.create_task(worker.run_forever(), name="parsing-worker-test")
    try:
        await asyncio.wait_for(jobs.failure_recorded.wait(), timeout=1)
        await asyncio.sleep(0.05)
        assert not task.done()
    finally:
        worker.drain()
        await asyncio.gather(task, return_exceptions=True)


class RecordingJobs:
    def __init__(self, claim: ClaimedJob) -> None:
        self.claim = claim
        self.claimed = False
        self.failures: list[tuple] = []

    async def claim_jobs(self, _owner: str, _batch: int, _lease: float):
        if self.claimed:
            return []
        self.claimed = True
        return [self.claim]

    async def retry_or_fail(self, *args) -> bool:
        self.failures.append(args)
        return True

    async def heartbeat(self, *_args) -> bool:
        return True


class SuccessfulParser:
    async def parse(self, **kwargs) -> ParsedResult:
        profile = ParsedProfile.from_facts(
            ProfileFacts.model_validate(minimal_payload()),
            candidate_id=kwargs["candidate_id"],
            telegram_id=kwargs["telegram_id"],
            document_id=kwargs["document_id"],
        )
        return ParsedResult(profile, "provider", 1, 2, 0)


class FailingEmbeddingService:
    def __init__(self, error: IngestionError) -> None:
        self.error = error

    async def enrich(self, _parsed):
        raise self.error


class SuccessfulEmbeddingService:
    def __init__(self, events: list[str]) -> None:
        self.events = events

    async def enrich(self, parsed: ParsedResult) -> ParsedResult:
        self.events.append("embed")
        profile = parsed.profile.model_copy(
            update={
                "roles": [
                    item.model_copy(
                        update={"embedding": [0.1, 0.2], "embedding_model": "owned"}
                    )
                    for item in parsed.profile.roles
                ],
                "projects": [
                    item.model_copy(
                        update={"embedding": [0.3, 0.4], "embedding_model": "owned"}
                    )
                    for item in parsed.profile.projects
                ],
            }
        )
        return ParsedResult(
            profile,
            parsed.provider_request_id,
            parsed.input_tokens,
            parsed.output_tokens,
            parsed.validation_retries,
        )


class SuccessfulProcessing(ParsingFailureProcessing):
    def __init__(self, events: list[str]) -> None:
        self.events = events
        self.saved: ParsedResult | None = None

    async def save_parsed(self, _claim, parsed: ParsedResult, **_kwargs):
        self.events.append("persist")
        self.saved = parsed
        return uuid4()


class OrderedParser(SuccessfulParser):
    def __init__(self, events: list[str]) -> None:
        self.events = events

    async def parse(self, **kwargs) -> ParsedResult:
        self.events.append("parse")
        return await super().parse(**kwargs)


@pytest.mark.asyncio
async def test_successful_worker_embeds_before_persistence() -> None:
    claim = ClaimedJob(
        job_id=uuid4(),
        document_id=uuid4(),
        candidate_id=uuid4(),
        telegram_id=1,
        state=JobState.PARSING,
        stage=JobStage.PARSING,
        attempt_number=1,
        lease_owner="worker",
        lease_version=1,
        lease_expires_at=datetime.now(UTC),
        request_id="request",
        trace_id="trace",
    )
    events: list[str] = []
    jobs = RecordingJobs(claim)
    processing = SuccessfulProcessing(events)
    worker = ParsingWorker(
        Settings(
            environment="testing",
            embedding={"dimensions": 2},
            worker=WorkerSettings(
                lease_seconds=2,
                heartbeat_seconds=0.4,
                stage_timeout_seconds=1,
            ),
        ),
        jobs,
        processing,
        OrderedParser(events),
        SuccessfulEmbeddingService(events),
        "worker",
    )

    assert await worker.run_once() == 1
    assert events == ["parse", "embed", "persist"]
    assert processing.saved is not None
    assert processing.saved.profile.roles[0].embedding == [0.1, 0.2]
    assert processing.saved.profile.projects[0].embedding == [0.3, 0.4]
    assert jobs.failures == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error", "expected_retryable"),
    [
        (IngestionError(ErrorCode.EMBEDDING_RATE_LIMITED, True), True),
        (IngestionError(ErrorCode.EMBEDDING_CONFIGURATION_INVALID, False), False),
    ],
)
async def test_embedding_failure_uses_existing_durable_failure_path(
    error: IngestionError, expected_retryable: bool
) -> None:
    claim = ClaimedJob(
        job_id=uuid4(),
        document_id=uuid4(),
        candidate_id=uuid4(),
        telegram_id=1,
        state=JobState.PARSING,
        stage=JobStage.PARSING,
        attempt_number=2,
        lease_owner="worker",
        lease_version=1,
        lease_expires_at=datetime.now(UTC),
        request_id="request",
        trace_id="trace",
    )
    jobs = RecordingJobs(claim)
    worker = ParsingWorker(
        Settings(
            environment="testing",
            worker=WorkerSettings(
                lease_seconds=2,
                heartbeat_seconds=0.4,
                stage_timeout_seconds=1,
            ),
        ),
        jobs,
        ParsingFailureProcessing(),
        SuccessfulParser(),
        FailingEmbeddingService(error),
        "worker",
    )

    assert await worker.run_once() == 1

    assert len(jobs.failures) == 1
    _claim, code, retryable, delay, diagnostic = jobs.failures[0]
    assert code == error.code
    assert retryable is expected_retryable
    assert (delay > 0) is expected_retryable
    assert diagnostic == error.diagnostic
@pytest.mark.asyncio
async def test_typed_ingestion_error_survives_async_timeout_boundary() -> None:
    with pytest.raises(IngestionError) as captured:
        async with asyncio.timeout(1):
            await asyncio.sleep(0)
            raise IngestionError(ErrorCode.DOCUMENT_EMPTY, False)

    assert captured.value.code == ErrorCode.DOCUMENT_EMPTY
