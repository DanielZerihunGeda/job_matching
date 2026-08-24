"""Candidate-ingestion domain contracts."""

from job_matching.domain.ingestion import (
    ErrorCode,
    IngestionError,
    JobStage,
    JobState,
    assert_transition,
)

__all__ = ["ErrorCode", "IngestionError", "JobStage", "JobState", "assert_transition"]
