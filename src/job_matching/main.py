"""FastAPI application composition and ASGI entrypoint."""

from __future__ import annotations

from typing import cast

from fastapi import FastAPI, HTTPException
from fastapi.exceptions import RequestValidationError

from job_matching.api.errors import (
    http_error_handler,
    ingestion_error_handler,
    validation_error_handler,
)
from job_matching.api.router import api_router
from job_matching.core.config import Settings, get_settings
from job_matching.core.lifespan import lifespan
from job_matching.core.runtime import ApplicationRuntime
from job_matching.db import Neo4jConnector, PostgresConnector
from job_matching.domain import IngestionError
from job_matching.observability import (
    WideEventMiddleware,
    configure_logging,
    configure_tracing,
)
from job_matching.repositories import IngestionRepository
from job_matching.security.body_limit import RequestBodyLimitMiddleware
from job_matching.security.clamav import ClamAVClient
from job_matching.services.matching import CandidateMatchingService
from job_matching.tracing.http import instrument


def create_app(
    settings: Settings | None = None,
    *,
    neo4j_connector: Neo4jConnector | None = None,
    postgres_connector: PostgresConnector | None = None,
    ingestion_repository: IngestionRepository | None = None,
    clamav_client: ClamAVClient | None = None,
    runtime: ApplicationRuntime | None = None,
    candidate_matching_service: CandidateMatchingService | None = None,
) -> FastAPI:
    resolved = settings or get_settings()
    configure_logging()
    tracing = configure_tracing(resolved)
    application = FastAPI(
        title=resolved.name,
        version=resolved.version,
        debug=resolved.debug,
        docs_url="/docs" if resolved.docs_enabled else None,
        redoc_url=None,
        openapi_url="/openapi.json" if resolved.docs_enabled else None,
        lifespan=lifespan,
    )
    application_runtime = runtime or ApplicationRuntime(
        resolved,
        postgres=postgres_connector,
        neo4j=neo4j_connector,
        ingestion_repository=ingestion_repository,
        clamav=clamav_client,
    )
    application.state.settings = resolved
    application.state.runtime = application_runtime
    application.state.postgres = application_runtime.postgres
    application.state.neo4j = application_runtime.neo4j
    application.state.ingestion_repository = application_runtime.ingestion_repository
    application.state.clamav = application_runtime.clamav
    application.state.candidate_matching_service = candidate_matching_service
    application.add_exception_handler(
        IngestionError, cast(object, ingestion_error_handler)
    )
    application.add_exception_handler(HTTPException, cast(object, http_error_handler))
    application.add_exception_handler(
        RequestValidationError, cast(object, validation_error_handler)
    )
    application.add_middleware(
        RequestBodyLimitMiddleware, upload_max_bytes=resolved.upload.max_bytes
    )
    application.add_middleware(WideEventMiddleware, settings=resolved)
    application.include_router(api_router)
    instrument(application, tracing.provider)
    return application


app = create_app()

__all__ = ["app", "create_app"]
