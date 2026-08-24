"""Behavior tests for the stable task-01 contracts."""

from datetime import UTC, datetime
from uuid import uuid4

import pytest
from pydantic import ValidationError

from job_matching.domain import JobState, assert_transition
from job_matching.schemas import IngestionStatus, SubmissionMetadata


def test_telegram_id_is_required_signed_64_bit_identity() -> None:
    assert SubmissionMetadata(
        telegram_id=-(2**63), source_message_id="m-1"
    ).telegram_id == -(2**63)
    with pytest.raises(ValidationError):
        SubmissionMetadata(telegram_id=2**63, source_message_id="m-1")


def test_state_machine_allows_required_sequence_and_rejects_backward_transition() -> (
    None
):
    sequence = [
        JobState.QUEUED,
        JobState.EXTRACTING,
        JobState.PARSING,
        JobState.PERSISTING,
        JobState.GRAPH_PENDING,
        JobState.GRAPHING,
        JobState.SUCCEEDED,
    ]
    for current, target in zip(sequence, sequence[1:], strict=False):
        assert_transition(current, target)
    with pytest.raises(ValueError):
        assert_transition(JobState.PARSING, JobState.EXTRACTING)


def test_status_contract_filters_to_safe_operational_fields() -> None:
    now = datetime.now(UTC)
    status = IngestionStatus(
        jobId=uuid4(),
        state="QUEUED",
        stage="ACCEPTANCE",
        acceptedAt=now,
        updatedAt=now,
        attemptCount=0,
        retryable=False,
    )
    serialized = status.model_dump(by_alias=True, mode="json")
    assert "telegramId" not in serialized
    assert "document" not in serialized
    assert "candidateId" not in serialized


def test_status_profile_redacts_telegram_id() -> None:
    """Status response with profile must not expose telegram_id (PII protection)."""
    from job_matching.schemas.profile import ParsedProfile, SafeParsedProfile

    now = datetime.now(UTC)
    profile = ParsedProfile.model_validate(
        {
            "schema_version": "candidate-profile-v1",
            "candidate": {
                "candidate_id": uuid4(),
                "telegram_id": 123456789,
                "full_name": "Test User",
            },
            "roles": [],
            "organizations": [],
            "projects": [],
            "skills": [],
            "languages": [],
            "locations": [],
            "certifications": [],
            "candidate_roles": [],
            "role_organizations": [],
            "candidate_skills": [],
            "role_skills": [],
            "candidate_projects": [],
            "project_skills": [],
            "candidate_languages": [],
            "candidate_locations": [],
            "candidate_certifications": [],
        }
    )
    safe_profile = SafeParsedProfile.from_parsed_profile(profile)
    status = IngestionStatus(
        jobId=uuid4(),
        state="SUCCEEDED",
        stage="COMPLETE",
        acceptedAt=now,
        updatedAt=now,
        completedAt=now,
        attemptCount=1,
        retryable=False,
        profile=safe_profile,
    )
    serialized = status.model_dump(by_alias=True, mode="json")
    assert "profile" in serialized
    assert "telegramId" not in serialized["profile"]["candidate"]
