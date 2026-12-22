"""Restart-safe application-owned parsing and graph-projection loops."""

from __future__ import annotations

import asyncio
import hashlib
import time
from contextlib import suppress

from job_matching.core.config import Settings
from job_matching.domain import ErrorCode, IngestionError, JobStage
from job_matching.observability import audit_logger, logger, metrics, safe_event
from job_matching.repositories import (
    ClaimedJob,
    PostgresIngestionRepository,
    PostgresProcessingRepository,
)
from job_matching.services import ResumeParsingService, extractor_for
from job_matching.services.embeddings import EmbeddingEnrichmentService
from job_matching.services.projection import CandidateGraphProjector
from job_matching.tracing import (
    DocumentText,
    Stage,
    register_name,
    set_trace,
    stage,
    trace_id,
    worker_stage,
)


def retry_delay(job_key: str, attempt: int, base: float, maximum: float) -> float:
    exponential = min(maximum, base * (2 ** max(0, attempt - 1)))
    digest = hashlib.sha256(f"{job_key}:{attempt}".encode()).digest()
    jitter = int.from_bytes(digest[:2], "big") / 65535
    return min(maximum, exponential * (0.75 + jitter * 0.5))


def _finish_attempt(attempt: Stage, event: dict[str, object], started: float) -> None:
    event["durationMs"] = round((time.perf_counter() - started) * 1000, 3)
    attempt.outcome(
        str(event.get("outcome", "error")),
        str(event["errorCode"]) if "errorCode" in event else None,
    )
    attempt.output(
        {
            key: event[key]
            for key in ("stage", "outcome", "errorCode", "snapshotId", "createdCounts")
            if key in event
        }
    )
    logger.info(safe_event(event))


class ParsingWorker:
    def __init__(
        self,
        settings: Settings,
        jobs: PostgresIngestionRepository,
        processing: PostgresProcessingRepository,
        parser: ResumeParsingService,
        embedding_service: EmbeddingEnrichmentService,
        owner: str,
    ) -> None:
        (
            self.settings,
            self.jobs,
            self.processing,
            self.parser,
            self.embedding_service,
            self.owner,
        ) = (
            settings,
            jobs,
            processing,
            parser,
            embedding_service,
            owner,
        )
        self._draining = asyncio.Event()
        self._overall_semaphore = asyncio.Semaphore(settings.worker.concurrency)
        self._extraction_semaphore = asyncio.Semaphore(settings.worker.concurrency)
        self._llm_semaphore = asyncio.Semaphore(settings.worker.llm_concurrency)

    async def run_once(self) -> int:
        if self._draining.is_set():
            return 0
        claims = await self.jobs.claim_jobs(
            self.owner,
            self.settings.worker.batch_size,
            self.settings.worker.lease_seconds,
        )

        async def bounded(claim: ClaimedJob) -> None:
            stage_semaphore = (
                self._extraction_semaphore
                if claim.stage == JobStage.EXTRACTION
                else self._llm_semaphore
            )
            async with self._overall_semaphore, stage_semaphore:
                with worker_stage(
                    "ingestion.attempt",
                    claim.traceparent,
                    str(claim.job_id),
                    "parsing-worker",
                    claim.attempt_number,
                ) as attempt:
                    attempt.input({"jobId":str(claim.job_id),"stage":claim.stage})
                    await self._handle(claim, attempt)

        await asyncio.gather(*(bounded(claim) for claim in claims))
        await self._record_operational_metrics()
        return len(claims)

    async def _record_operational_metrics(self) -> None:
        values = await self.processing.operational_metrics()
        for name, value in values.items():
            metrics.gauge(name, value, role="parsing-worker")

    async def _handle(self, claim: ClaimedJob, attempt: Stage) -> None:
        started = time.perf_counter()
        event = self._attempt_event(claim)
        heartbeat = asyncio.create_task(self._heartbeat(claim))
        phase = "extraction" if claim.stage == JobStage.EXTRACTION else "parsing"
        try:
            async with asyncio.timeout(self.settings.worker.stage_timeout_seconds):
                if claim.stage == JobStage.EXTRACTION:
                    document = await self.processing.load_document(claim)
                    audit_logger.info(
                        safe_event(
                            {
                                "eventType": "retained_document_read",
                                "telemetryClass": "security_audit",
                                "requestId": claim.request_id,
                                "traceId": trace_id() or claim.trace_id,
                                "jobId": str(claim.job_id),
                                "documentId": str(document.document_id),
                                "outcome": "authorized_worker_read",
                            }
                        )
                    )
                    extractor = extractor_for(document.format, self.settings.extraction)
                    with stage("document.extract") as extraction_span:
                        mime = (
                            self.settings.upload.accepted_pdf_mime
                            if document.format == "PDF"
                            else self.settings.upload.accepted_docx_mime
                        )
                        extraction_span.input(
                            {"mime": mime, "size": len(document.body)}
                        )
                        if self.settings.environment == "testing":
                            result = extractor.extract(document.body)
                        else:
                            result = await asyncio.to_thread(
                                extractor.extract, document.body
                            )
                        set_trace(
                            extractor=result.extractor,
                            extractor_version=result.extractor_version,
                        )
                        extraction_span.counts(
                            pages=result.page_or_section_count,
                            trustedCharacterCount=len(result.trusted_text),
                            **result.discarded_counts,
                        )
                        extraction_span.output(
                            {
                                "extractor": result.extractor,
                                "version": result.extractor_version,
                                "pages": result.page_or_section_count,
                                "discarded_counts": result.discarded_counts,
                                "trust_metadata": result.trust_metadata,
                                "trusted_text": DocumentText(result.trusted_text),
                            }
                        )
                    if not await self.processing.save_extraction(claim, result):
                        event.update(outcome="stale", errorCode="LEASE_CONFLICT")
                    else:
                        event.update(
                            outcome="success",
                            trustedCharacterCount=len(result.trusted_text),
                            format=document.format,
                        )
                else:
                    extraction = await self.processing.get_extraction(claim.job_id)
                    if extraction is None:
                        raise IngestionError(
                            ErrorCode.DOCUMENT_MALFORMED,
                            False,
                            "extraction artifact missing",
                        )
                    parsed = await self.parser.parse(
                        trusted_text=extraction.trusted_text,
                        candidate_id=claim.candidate_id,
                        telegram_id=claim.telegram_id,
                        document_id=claim.document_id,
                    )
                    register_name(parsed.profile.candidate.full_name)
                    phase = "embedding"
                    enriched = await self.embedding_service.enrich(parsed)
                    event.update(
                        embeddingEntityCount=(
                            len(enriched.profile.roles) + len(enriched.profile.projects)
                        ),
                        embeddingModel=self.settings.embedding.model,
                        embeddingDimensions=self.settings.embedding.dimensions,
                    )
                    phase = "persistence"
                    with stage("postgresql.save_parsed") as persistence:
                        persistence.input(enriched.profile)
                        persistence.counts(
                            **{
                                key: len(value)
                                for key, value in enriched.profile
                                if isinstance(value, list)
                            }
                        )
                        snapshot = await self.processing.save_parsed(
                            claim,
                            enriched,
                            prompt_version=self.settings.llm.prompt_version,
                            model_id=self.settings.llm.model,
                            projection_version=self.settings.neo4j.schema_version,
                        )
                        if not snapshot:
                            persistence.outcome("stale", "LEASE_CONFLICT")
                    event.update(
                        outcome="success" if snapshot else "stale",
                        snapshotId=str(snapshot) if snapshot else None,
                    )
            metrics.increment(
                "worker_attempts_total",
                role="parsing-worker",
                stage=claim.stage.value,
                outcome=str(event["outcome"]),
            )
        except TimeoutError:
            await self._fail(
                claim,
                IngestionError(
                    ErrorCode.EXTRACTION_TIMEOUT
                    if claim.stage == JobStage.EXTRACTION
                    else (
                        ErrorCode.EMBEDDING_TIMEOUT
                        if phase == "embedding"
                        else ErrorCode.LLM_TIMEOUT
                    ),
                    True,
                ),
                event,
            )
        except IngestionError as exc:
            await self._fail(claim, exc, event)
        except Exception as exc:
            await self._fail(
                claim,
                IngestionError(ErrorCode.INTERNAL_ERROR, True, type(exc).__name__),
                event,
            )
        finally:
            heartbeat.cancel()
            with suppress(asyncio.CancelledError):
                await heartbeat
            _finish_attempt(attempt, event, started)

    async def _fail(
        self, claim: ClaimedJob, exc: IngestionError, event: dict[str, object]
    ) -> None:
        retryable = (
            exc.retryable and claim.attempt_number < self.settings.worker.max_attempts
        )
        delay = (
            retry_delay(
                str(claim.job_id),
                claim.attempt_number,
                self.settings.worker.retry_base_seconds,
                self.settings.worker.retry_max_seconds,
            )
            if retryable
            else 0
        )
        await self.jobs.retry_or_fail(claim, exc.code, retryable, delay, exc.diagnostic)
        event.update(
            outcome="retry" if retryable else "failed",
            errorCode=exc.code.value,
            retryable=retryable,
        )
        metrics.increment(
            "worker_attempts_total",
            role="parsing-worker",
            stage=claim.stage.value,
            outcome=str(event["outcome"]),
            error_code=exc.code.value,
        )

    async def _heartbeat(self, claim: ClaimedJob) -> None:
        while True:
            await asyncio.sleep(self.settings.worker.heartbeat_seconds)
            if not await self.jobs.heartbeat(claim, self.settings.worker.lease_seconds):
                return

    async def run_forever(self) -> None:
        while not self._draining.is_set():
            try:
                claimed = await self.run_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.error(
                    safe_event(
                        {
                            "eventType": "worker_iteration_failed",
                            "workerRole": "parsing-worker",
                            "outcome": "error",
                            "errorCode": ErrorCode.INTERNAL_ERROR.value,
                            "exceptionType": type(exc).__name__,
                            "environment": self.settings.environment,
                            "region": self.settings.observability.region,
                            "instanceId": self.settings.observability.instance_id,
                            "serviceVersion": self.settings.version,
                            "commitId": self.settings.observability.commit_id,
                        }
                    )
                )
                metrics.increment(
                    "worker_iteration_errors_total",
                    role="parsing-worker",
                    error_code=ErrorCode.INTERNAL_ERROR.value,
                )
                claimed = 0
            if claimed == 0:
                try:
                    await asyncio.wait_for(
                        self._draining.wait(),
                        self.settings.worker.poll_interval_seconds,
                    )
                except TimeoutError:
                    pass

    def drain(self) -> None:
        self._draining.set()

    def _attempt_event(self, claim: ClaimedJob) -> dict[str, object]:
        return {
            "eventType": "durable_attempt_complete",
            "requestId": claim.request_id,
            "traceId": trace_id() or claim.trace_id,
            "jobId": str(claim.job_id),
            "workerRole": "parsing-worker",
            "stage": claim.stage.value,
            "state": claim.state.value,
            "attemptNumber": claim.attempt_number,
            "leaseDurationMs": round(self.settings.worker.lease_seconds * 1000),
            "environment": self.settings.environment,
            "region": self.settings.observability.region,
            "instanceId": self.settings.observability.instance_id,
            "serviceVersion": self.settings.version,
            "commitId": self.settings.observability.commit_id,
        }


class GraphProjectorWorker:
    def __init__(
        self,
        settings: Settings,
        processing: PostgresProcessingRepository,
        projector: CandidateGraphProjector,
        owner: str,
    ) -> None:
        self.settings, self.processing, self.projector, self.owner = (
            settings,
            processing,
            projector,
            owner,
        )
        self._draining = asyncio.Event()

    async def run_once(self) -> int:
        if self._draining.is_set():
            return 0
        claims = await self.processing.claim_outbox(
            self.owner,
            self.settings.worker.batch_size,
            self.settings.worker.lease_seconds,
        )
        semaphore = asyncio.Semaphore(self.settings.worker.graph_concurrency)

        async def bounded(claim):
            async with semaphore:
                with worker_stage(
                    "graph.projection",
                    claim.traceparent,
                    str(claim.job_id),
                    "graph-projector",
                    claim.job_attempt_number,
                ) as attempt:
                    await self._handle(claim, attempt)

        await asyncio.gather(*(bounded(claim) for claim in claims))
        values = await self.processing.operational_metrics()
        for name, value in values.items():
            metrics.gauge(name, value, role="graph-projector")
        return len(claims)

    async def _handle(self, claim, attempt: Stage) -> None:
        started = time.perf_counter()
        heartbeat = asyncio.create_task(self._heartbeat(claim))
        event = {
            "eventType": "graph_projection_complete",
            "requestId": claim.request_id,
            "traceId": trace_id() or claim.trace_id,
            "jobId": str(claim.job_id),
            "outboxId": str(claim.outbox_id),
            "snapshotId": str(claim.snapshot_id),
            "projectionVersion": claim.projection_version,
            "workerRole": "graph-projector",
            "stage": "GRAPH",
            "attemptNumber": claim.job_attempt_number,
            "retryCount": claim.attempt_number - 1,
            "environment": self.settings.environment,
            "region": self.settings.observability.region,
            "instanceId": self.settings.observability.instance_id,
            "serviceVersion": self.settings.version,
            "commitId": self.settings.observability.commit_id,
        }
        try:
            attempt.input({"snapshotId":str(claim.snapshot_id)})
            attempt.metadata(snapshotId=str(claim.snapshot_id))
            attempt.counts(olderProjected=claim.older_projected,skippedForOrdering=claim.skipped_for_ordering)
            profile = await self.processing.load_snapshot(claim.snapshot_id)
            register_name(profile.candidate.full_name)
            set_trace(projection_version=claim.projection_version)
            result = await self.projector.project(
                profile,
                snapshot_id=claim.snapshot_id,
                projection_version=claim.projection_version,
            )
            completed = await self.processing.complete_outbox(claim)
            event.update(
                outcome="success" if completed else "stale",
                fuzzyDecisions={
                    "reused": result.fuzzy_reused,
                    "created": result.fuzzy_created,
                },
                createdCounts=result.counts,
            )
        except IngestionError as exc:
            retryable = (
                exc.retryable
                and claim.attempt_number < self.settings.worker.max_attempts
            )
            delay = (
                retry_delay(
                    str(claim.outbox_id),
                    claim.attempt_number,
                    self.settings.worker.retry_base_seconds,
                    self.settings.worker.retry_max_seconds,
                )
                if retryable
                else 0
            )
            await self.processing.retry_outbox(
                claim,
                error_code=exc.code.value,
                retryable=retryable,
                delay_seconds=delay,
                diagnostic=exc.diagnostic,
            )
            event.update(
                outcome="retry" if retryable else "failed",
                errorCode=exc.code.value,
                retryable=retryable,
            )
        except Exception as exc:
            retryable = claim.attempt_number < self.settings.worker.max_attempts
            delay = (
                retry_delay(
                    str(claim.outbox_id),
                    claim.attempt_number,
                    self.settings.worker.retry_base_seconds,
                    self.settings.worker.retry_max_seconds,
                )
                if retryable
                else 0
            )
            await self.processing.retry_outbox(
                claim,
                error_code=ErrorCode.INTERNAL_ERROR.value,
                retryable=retryable,
                delay_seconds=delay,
                diagnostic=type(exc).__name__,
            )
            event.update(
                outcome="retry" if retryable else "failed",
                errorCode=ErrorCode.INTERNAL_ERROR.value,
                retryable=retryable,
            )
        finally:
            heartbeat.cancel()
            with suppress(asyncio.CancelledError):
                await heartbeat
            _finish_attempt(attempt, event, started)

    async def _heartbeat(self, claim) -> None:
        while True:
            await asyncio.sleep(self.settings.worker.heartbeat_seconds)
            if not await self.processing.heartbeat_outbox(
                claim, self.settings.worker.lease_seconds
            ):
                return

    async def run_forever(self) -> None:
        while not self._draining.is_set():
            claimed = await self.run_once()
            if claimed == 0:
                try:
                    await asyncio.wait_for(
                        self._draining.wait(),
                        self.settings.worker.poll_interval_seconds,
                    )
                except TimeoutError:
                    pass

    def drain(self) -> None:
        self._draining.set()


__all__ = ["GraphProjectorWorker", "ParsingWorker", "retry_delay"]
