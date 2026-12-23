"""Authenticated asynchronous candidate-ingestion API."""

from __future__ import annotations

import time
from typing import Annotated
from uuid import UUID

from fastapi import (
    APIRouter,
    File,
    Form,
    Header,
    HTTPException,
    Request,
    UploadFile,
    status,
)
from fastapi.responses import PlainTextResponse

from job_matching.api.dependencies import (
    ClamAVDep,
    IngestionRepositoryDep,
    Neo4jDep,
    PostgresDep,
)
from job_matching.core.config import Settings
from job_matching.db.neo4j_schema import CandidateGraphSchema
from job_matching.observability import metrics
from job_matching.schemas import (
    AcceptedIngestion,
    IngestionStatus,
    ReadinessStatus,
    SubmissionMetadata,
)
from job_matching.security.auth import ServiceIdentityDep
from job_matching.services import UploadService
from job_matching.tracing import current_stage

router = APIRouter(prefix="/candidate-ingestions", tags=["candidate-ingestions"])
health_router = APIRouter(prefix="/health", tags=["health"])


@router.post("", status_code=status.HTTP_202_ACCEPTED, response_model=AcceptedIngestion)
async def submit_candidate_ingestion(
    request: Request,
    identity: ServiceIdentityDep,
    repository: IngestionRepositoryDep,
    scanner: ClamAVDep,
    document: Annotated[UploadFile, File()],
    telegram_id: Annotated[int, Form(alias="telegramId", validation_alias="telegramId")],
    source_message_id: Annotated[
        str, Form(alias="sourceMessageId", validation_alias="sourceMessageId")
    ],
    idempotency_key: Annotated[
        str, Header(alias="Idempotency-Key", min_length=1, max_length=128)
    ],
    declared_size: Annotated[int | None, Header(alias="X-Document-Size", ge=1)] = None,
) -> AcceptedIngestion:
    metadata = SubmissionMetadata(
        telegram_id=telegram_id, source_message_id=source_message_id
    )
    service = UploadService(request.app.state.settings, repository, scanner)
    root = current_stage()
    root.input({"size": document.size})
    accepted = await service.submit(
        caller_id=identity.caller_id,
        metadata=metadata,
        idempotency_key=idempotency_key,
        upload=document,
        declared_size=declared_size,
        request_id=request.state.request_id,
        trace_id=request.state.trace_id,
    )
    root.output({"jobId": accepted.job_id, "status": accepted.status})
    return accepted


@router.get("/{job_id}", response_model=IngestionStatus)
async def get_candidate_ingestion_status(
    job_id: UUID,
    identity: ServiceIdentityDep,
    repository: IngestionRepositoryDep,
) -> IngestionStatus:
    result = await repository.status(identity.caller_id, job_id)
    if result is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail={"code": "NOT_FOUND"}
        )
    return result


@health_router.get("/live")
async def liveness(request: Request) -> dict[str, str]:
    del request
    return {"status": "alive", "service": "job-matching"}


@health_router.get("/ready", response_model=ReadinessStatus)
async def readiness(
    request: Request,
    identity: ServiceIdentityDep,
    postgres: PostgresDep,
    scanner: ClamAVDep,
    neo4j: Neo4jDep,
) -> ReadinessStatus:
    del identity
    settings: Settings = request.app.state.settings
    dependencies: dict[str, str] = {}
    started = time.perf_counter()
    try:
        await postgres.verify_connectivity()
        dependencies["postgresql"] = "ready"
    except Exception:
        dependencies["postgresql"] = "unavailable"
    metrics.observe(
        "dependency_latency_seconds",
        time.perf_counter() - started,
        dependency="postgresql",
    )
    started = time.perf_counter()
    dependencies["clamav"] = "ready" if await scanner.ready() else "unavailable"
    metrics.observe(
        "dependency_latency_seconds",
        time.perf_counter() - started,
        dependency="clamav",
    )
    dependencies["llm"] = (
        "configured"
        if (
            settings.llm.endpoint
            and settings.llm.model
            and settings.llm.api_key.get_secret_value()
        )
        else "unavailable"
    )
    dependencies["embedding"] = (
        "configured"
        if (
            settings.embedding.endpoint
            and settings.embedding.model
            and settings.embedding.api_key.get_secret_value()
        )
        else "unavailable"
    )
    started = time.perf_counter()
    try:
        await neo4j.verify_connectivity()
        dependencies["neo4j"] = "ready"
        graph_schema = CandidateGraphSchema(
            neo4j, request.app.state.settings.embedding.dimensions
        )
        inspection = await graph_schema.inspect()
        dependencies["graph_schema"] = (
            "ready" if graph_schema.is_ready(inspection) else "unavailable"
        )
    except Exception:
        dependencies.setdefault("neo4j", "unavailable")
        dependencies["graph_schema"] = "unavailable"
    metrics.observe(
        "dependency_latency_seconds",
        time.perf_counter() - started,
        dependency="neo4j",
    )
    dependencies["workers"] = (
        "ready" if request.app.state.runtime.workers_ready else "unavailable"
    )
    if dependencies.get("postgresql") == "ready":
        try:
            row = await postgres.pool.fetchrow(
                "SELECT count(*) FILTER (WHERE state IN ('QUEUED','RETRY_SCHEDULED')) AS ready_jobs,"
                "coalesce(extract(epoch FROM clock_timestamp()-min(accepted_at) FILTER (WHERE state IN ('QUEUED','RETRY_SCHEDULED'))),0) AS oldest_ready_age,"
                "count(*) FILTER (WHERE lease_owner IS NOT NULL AND lease_expires_at>clock_timestamp()) AS active_leases,"
                "count(*) FILTER (WHERE lease_owner IS NOT NULL AND lease_expires_at<=clock_timestamp()) AS expired_leases "
                "FROM candidate_ingestion.jobs"
            )
            metrics.gauge("queue_depth", float(row["ready_jobs"]), role="application")
            metrics.gauge(
                "oldest_ready_job_seconds",
                float(row["oldest_ready_age"]),
                role="application",
            )
            metrics.gauge(
                "active_leases", float(row["active_leases"]), role="application"
            )
            metrics.gauge(
                "expired_leases", float(row["expired_leases"]), role="application"
            )
        except Exception:
            metrics.increment(
                "dependency_errors_total",
                role="application",
                dependency="postgresql",
            )
    ready = all(value in {"ready", "configured"} for value in dependencies.values())
    return ReadinessStatus(
        status="ready" if ready else "not_ready",
        service="job-matching",
        dependencies=dependencies,
    )


@health_router.get("/metrics", response_class=PlainTextResponse)
async def prometheus_metrics(request: Request, identity: ServiceIdentityDep) -> str:
    del identity
    return metrics.render(request.app.state.settings.observability.metric_namespace)


__all__ = ["health_router", "router"]
