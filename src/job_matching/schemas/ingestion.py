"""Version 1 public API schemas for candidate ingestion."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from job_matching.domain import ErrorCode, JobStage, JobState

if TYPE_CHECKING:
    from job_matching.schemas.profile import SafeParsedProfile


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SubmissionMetadata(StrictModel):
    telegram_id: int = Field(ge=-(2**63), le=2**63 - 1)
    source_message_id: str = Field(
        min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_.:-]+$"
    )


class AcceptedIngestion(StrictModel):
    job_id: UUID = Field(alias="jobId")
    status: JobState
    status_url: str = Field(alias="statusUrl")

    model_config = ConfigDict(populate_by_name=True, extra="forbid")


class IngestionStatus(StrictModel):
    job_id: UUID = Field(alias="jobId")
    state: JobState
    stage: JobStage
    accepted_at: datetime = Field(alias="acceptedAt")
    started_at: datetime | None = Field(default=None, alias="startedAt")
    updated_at: datetime = Field(alias="updatedAt")
    completed_at: datetime | None = Field(default=None, alias="completedAt")
    attempt_count: int = Field(alias="attemptCount", ge=0)
    retryable: bool
    next_retry_at: datetime | None = Field(default=None, alias="nextRetryAt")
    error_code: ErrorCode | None = Field(default=None, alias="errorCode")
    profile: SafeParsedProfile | None = Field(default=None, alias="profile")

    model_config = ConfigDict(populate_by_name=True, extra="forbid")


# Resolve forward reference to SafeParsedProfile
from job_matching.schemas.profile import SafeParsedProfile
IngestionStatus.model_rebuild()


class ErrorDetail(StrictModel):
    code: ErrorCode
    message: str
    retryable: bool
    request_id: str | None = Field(default=None, alias="requestId")

    model_config = ConfigDict(populate_by_name=True, extra="forbid")


class ErrorEnvelope(StrictModel):
    error: ErrorDetail


class ReadinessStatus(StrictModel):
    status: str
    service: str
    dependencies: dict[str, str]
