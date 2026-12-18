"""Persistence repositories."""

from job_matching.repositories.ingestion import (
    AcceptanceCommand,
    ClaimedJob,
    IngestionRepository,
    PostgresIngestionRepository,
    ValidatedDocument,
)
from job_matching.repositories.matching import CandidateMatchRepository
from job_matching.repositories.processing import (
    OutboxClaim,
    PostgresProcessingRepository,
)

__all__ = [
    "AcceptanceCommand",
    "ClaimedJob",
    "IngestionRepository",
    "PostgresIngestionRepository",
    "ValidatedDocument",
    "OutboxClaim",
    "PostgresProcessingRepository",
    "CandidateMatchRepository",
]
