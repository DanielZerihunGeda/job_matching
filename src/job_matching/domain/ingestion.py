"""Stable ingestion states, stages, outcomes, and safe failures."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class JobState(StrEnum):
    QUEUED = "QUEUED"
    EXTRACTING = "EXTRACTING"
    PARSING = "PARSING"
    PERSISTING = "PERSISTING"
    GRAPH_PENDING = "GRAPH_PENDING"
    GRAPHING = "GRAPHING"
    RETRY_SCHEDULED = "RETRY_SCHEDULED"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"


class JobStage(StrEnum):
    ACCEPTANCE = "ACCEPTANCE"
    EXTRACTION = "EXTRACTION"
    PARSING = "PARSING"
    PERSISTENCE = "PERSISTENCE"
    GRAPH = "GRAPH"
    COMPLETE = "COMPLETE"


class ErrorCode(StrEnum):
    AUTHENTICATION_REQUIRED = "AUTHENTICATION_REQUIRED"
    NOT_FOUND = "NOT_FOUND"
    MALFORMED_METADATA = "MALFORMED_METADATA"
    FILE_TOO_LARGE = "FILE_TOO_LARGE"
    UNSUPPORTED_EXTENSION = "UNSUPPORTED_EXTENSION"
    INVALID_MIME = "INVALID_MIME"
    SIGNATURE_MISMATCH = "SIGNATURE_MISMATCH"
    MALWARE_DETECTED = "MALWARE_DETECTED"
    SCANNER_UNAVAILABLE = "SCANNER_UNAVAILABLE"
    DEPENDENCY_UNAVAILABLE = "DEPENDENCY_UNAVAILABLE"
    PERSISTENCE_FAILURE = "PERSISTENCE_FAILURE"
    DOCUMENT_ENCRYPTED = "DOCUMENT_ENCRYPTED"
    DOCUMENT_REPAIRED = "DOCUMENT_REPAIRED"
    DOCUMENT_MALFORMED = "DOCUMENT_MALFORMED"
    DOCUMENT_EMPTY = "DOCUMENT_EMPTY"
    DOCUMENT_RESOURCE_LIMIT = "DOCUMENT_RESOURCE_LIMIT"
    EXTRACTION_TIMEOUT = "EXTRACTION_TIMEOUT"
    LLM_TIMEOUT = "LLM_TIMEOUT"
    LLM_RATE_LIMITED = "LLM_RATE_LIMITED"
    LLM_UNAVAILABLE = "LLM_UNAVAILABLE"
    LLM_SCHEMA_REJECTED = "LLM_SCHEMA_REJECTED"
    LLM_REQUEST_REJECTED = "LLM_REQUEST_REJECTED"
    LLM_INVALID_OUTPUT = "LLM_INVALID_OUTPUT"
    EMBEDDING_TIMEOUT = "EMBEDDING_TIMEOUT"
    EMBEDDING_RATE_LIMITED = "EMBEDDING_RATE_LIMITED"
    EMBEDDING_UNAVAILABLE = "EMBEDDING_UNAVAILABLE"
    EMBEDDING_AUTHENTICATION_FAILED = "EMBEDDING_AUTHENTICATION_FAILED"
    EMBEDDING_INVALID_RESPONSE = "EMBEDDING_INVALID_RESPONSE"
    EMBEDDING_CONFIGURATION_INVALID = "EMBEDDING_CONFIGURATION_INVALID"
    PARSED_DATA_INVALID = "PARSED_DATA_INVALID"
    NEO4J_UNAVAILABLE = "NEO4J_UNAVAILABLE"
    NEO4J_TIMEOUT = "NEO4J_TIMEOUT"
    NEO4J_CONSTRAINT_CONFLICT = "NEO4J_CONSTRAINT_CONFLICT"
    GRAPH_DATA_INVALID = "GRAPH_DATA_INVALID"
    VECTOR_INDEX_INCOMPATIBLE = "VECTOR_INDEX_INCOMPATIBLE"
    SEARCH_CAPACITY_EXCEEDED = "SEARCH_CAPACITY_EXCEEDED"
    SEARCH_AGENT_FAILED = "SEARCH_AGENT_FAILED"
    INTERNAL_ERROR = "INTERNAL_ERROR"


_FORWARD: dict[JobState, frozenset[JobState]] = {
    JobState.QUEUED: frozenset({JobState.EXTRACTING, JobState.FAILED}),
    JobState.EXTRACTING: frozenset(
        {JobState.PARSING, JobState.RETRY_SCHEDULED, JobState.FAILED}
    ),
    JobState.PARSING: frozenset(
        {JobState.PERSISTING, JobState.RETRY_SCHEDULED, JobState.FAILED}
    ),
    JobState.PERSISTING: frozenset(
        {JobState.GRAPH_PENDING, JobState.RETRY_SCHEDULED, JobState.FAILED}
    ),
    JobState.GRAPH_PENDING: frozenset({JobState.GRAPHING, JobState.FAILED}),
    JobState.GRAPHING: frozenset(
        {JobState.SUCCEEDED, JobState.RETRY_SCHEDULED, JobState.FAILED}
    ),
    JobState.RETRY_SCHEDULED: frozenset(
        {
            JobState.EXTRACTING,
            JobState.PARSING,
            JobState.PERSISTING,
            JobState.GRAPHING,
            JobState.FAILED,
        }
    ),
    JobState.SUCCEEDED: frozenset(),
    JobState.FAILED: frozenset(),
}


def assert_transition(current: JobState, target: JobState) -> None:
    """Reject backward, skipped, and terminal-state transitions."""

    if target not in _FORWARD[current]:
        raise ValueError(f"illegal job state transition: {current} -> {target}")


@dataclass(slots=True)
class IngestionError(Exception):
    """Internal typed failure with a stable client-safe classification."""

    code: ErrorCode
    retryable: bool
    diagnostic: str = ""

    def __str__(self) -> str:
        return self.code.value
