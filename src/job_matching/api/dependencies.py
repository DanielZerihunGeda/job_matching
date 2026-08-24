"""Reusable FastAPI dependency aliases."""

from typing import Annotated

from fastapi import Depends, Request

from job_matching.db import Neo4jConnector, PostgresConnector
from job_matching.repositories import IngestionRepository
from job_matching.security.clamav import ClamAVClient
from job_matching.services.matching import CandidateMatchingService


async def get_neo4j(request: Request) -> Neo4jConnector:
    """Return the application-scoped Neo4j connector."""

    connector = getattr(request.app.state, "neo4j", None)
    if connector is None:
        raise RuntimeError("Neo4j connector is not configured on this application")
    return connector


Neo4jDep = Annotated[Neo4jConnector, Depends(get_neo4j)]


async def get_postgres(request: Request) -> PostgresConnector:
    connector = getattr(request.app.state, "postgres", None)
    if connector is None:
        raise RuntimeError("PostgreSQL connector is not configured")
    return connector


async def get_ingestion_repository(request: Request) -> IngestionRepository:
    repository = getattr(request.app.state, "ingestion_repository", None)
    if repository is None:
        raise RuntimeError("ingestion repository is not configured")
    return repository


async def get_clamav(request: Request) -> ClamAVClient:
    scanner = getattr(request.app.state, "clamav", None)
    if scanner is None:
        raise RuntimeError("ClamAV client is not configured")
    return scanner


PostgresDep = Annotated[PostgresConnector, Depends(get_postgres)]
IngestionRepositoryDep = Annotated[
    IngestionRepository, Depends(get_ingestion_repository)
]
ClamAVDep = Annotated[ClamAVClient, Depends(get_clamav)]


async def get_candidate_matching_service(request: Request) -> CandidateMatchingService:
    service = getattr(request.app.state.runtime, "candidate_matching_service", None)
    if service is None:
        service = getattr(request.app.state, "candidate_matching_service", None)
    if service is None:
        raise RuntimeError("candidate matching service is not configured")
    return service


CandidateMatchingServiceDep = Annotated[
    CandidateMatchingService, Depends(get_candidate_matching_service)
]

__all__ = [
    "ClamAVDep",
    "CandidateMatchingServiceDep",
    "IngestionRepositoryDep",
    "Neo4jDep",
    "PostgresDep",
    "get_clamav",
    "get_ingestion_repository",
    "get_neo4j",
    "get_postgres",
]
