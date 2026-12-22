"""PostgreSQL repositories for durable ingestion orchestration."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol
from uuid import UUID, uuid4

import asyncpg

from job_matching.domain import ErrorCode, JobStage, JobState
from job_matching.schemas import AcceptedIngestion, IngestionStatus
from job_matching.schemas.profile import ParsedProfile, SafeParsedProfile
from job_matching.tracing import current_stage, traceparent


@dataclass(frozen=True, slots=True)
class ValidatedDocument:
    display_filename: str
    format: str
    mime_type: str
    body: bytes
    sha256: bytes
    scan_engine: str
    scan_engine_version: str | None
    scan_signature_version: str | None
    scanned_at: datetime


@dataclass(frozen=True, slots=True)
class AcceptanceCommand:
    caller_id: str
    source_message_id: str
    idempotency_key: str
    telegram_id: int
    request_id: str
    trace_id: str
    retention_days: int
    document: ValidatedDocument


@dataclass(frozen=True, slots=True)
class ClaimedJob:
    job_id: UUID
    document_id: UUID
    candidate_id: UUID
    telegram_id: int
    state: JobState
    stage: JobStage
    attempt_number: int
    lease_owner: str
    lease_version: int
    lease_expires_at: datetime
    request_id: str
    trace_id: str
    traceparent: str | None = None


class IngestionRepository(Protocol):
    async def find_accepted(
        self, caller_id: str, source_message_id: str, idempotency_key: str
    ) -> AcceptedIngestion | None: ...
    async def accept(self, command: AcceptanceCommand) -> AcceptedIngestion: ...
    async def status(self, caller_id: str, job_id: UUID) -> IngestionStatus | None: ...


class PostgresIngestionRepository:
    def __init__(self, pool: asyncpg.Pool) -> None:
        self.pool = pool

    async def find_accepted(
        self, caller_id: str, source_message_id: str, idempotency_key: str
    ) -> AcceptedIngestion | None:
        row = await self.pool.fetchrow(
            "SELECT job_id, state FROM candidate_ingestion.jobs "
            "WHERE caller_id=$1 AND source_message_id=$2 AND idempotency_key=$3",
            caller_id,
            source_message_id,
            idempotency_key,
        )
        return self._accepted(row) if row else None

    async def accept(self, command: AcceptanceCommand) -> AcceptedIngestion:
        existing = await self.find_accepted(
            command.caller_id, command.source_message_id, command.idempotency_key
        )
        if existing is not None:
            return existing
        job_id, document_id, proposed_candidate_id = uuid4(), uuid4(), uuid4()
        retention_deadline = datetime.now(UTC) + timedelta(days=command.retention_days)
        try:
            async with self.pool.acquire() as connection, connection.transaction():
                candidate_id = await connection.fetchval(
                    "INSERT INTO candidate_ingestion.candidate_identities(telegram_id,candidate_id) VALUES($1,$2) "
                    "ON CONFLICT(telegram_id) DO UPDATE SET updated_at=candidate_ingestion.candidate_identities.updated_at "
                    "RETURNING candidate_id",
                    command.telegram_id,
                    proposed_candidate_id,
                )
                await connection.execute(
                    "INSERT INTO candidate_ingestion.documents (document_id,storage_name,display_filename,format,mime_type,byte_size,sha256,body,scan_engine,scan_engine_version,scan_signature_version,scanned_at,retention_deadline) "
                    "VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13)",
                    document_id,
                    uuid4(),
                    command.document.display_filename,
                    command.document.format,
                    command.document.mime_type,
                    len(command.document.body),
                    command.document.sha256,
                    command.document.body,
                    command.document.scan_engine,
                    command.document.scan_engine_version,
                    command.document.scan_signature_version,
                    command.document.scanned_at,
                    retention_deadline,
                )
                await connection.execute(
                    "INSERT INTO candidate_ingestion.jobs (job_id,document_id,candidate_id,telegram_id,caller_id,source_message_id,idempotency_key,state,stage,request_id,trace_id,traceparent) "
                    "VALUES ($1,$2,$3,$4,$5,$6,$7,'QUEUED','ACCEPTANCE',$8,$9,$10)",
                    job_id,
                    document_id,
                    candidate_id,
                    command.telegram_id,
                    command.caller_id,
                    command.source_message_id,
                    command.idempotency_key,
                    command.request_id,
                    command.trace_id,
                    traceparent(),
                )
                await connection.execute(
                    "INSERT INTO candidate_ingestion.job_status_events(job_id,from_state,to_state,stage,attempt_number) VALUES($1,NULL,'QUEUED','ACCEPTANCE',0)",
                    job_id,
                )
        except asyncpg.UniqueViolationError:
            replay = await self.find_accepted(
                command.caller_id, command.source_message_id, command.idempotency_key
            )
            if replay is None:
                raise
            return replay
        current_stage().output({"jobId":job_id,"documentId":document_id})
        return self._accepted({"job_id": job_id, "state": JobState.QUEUED})

    async def status(self, caller_id: str, job_id: UUID) -> IngestionStatus | None:
        row = await self.pool.fetchrow(
            "SELECT job_id,state,stage,accepted_at,started_at,updated_at,completed_at,attempt_count,retryable,"
            "CASE WHEN retryable THEN available_at END AS next_retry_at,error_code "
            "FROM candidate_ingestion.jobs WHERE caller_id=$1 AND job_id=$2",
            caller_id,
            job_id,
        )
        if row is None:
            return None
        values = dict(row)
        if values["state"] in {JobState.SUCCEEDED.value, JobState.FAILED.value}:
            envelope = await self.pool.fetchval(
                "SELECT envelope FROM candidate_ingestion.parsed_snapshots WHERE job_id=$1 "
                "ORDER BY created_at DESC LIMIT 1",
                job_id,
            )
            if envelope is not None:
                if isinstance(envelope, str):
                    envelope = json.loads(envelope)
                # Convert to SafeParsedProfile (redacts telegram_id) before returning to caller
                values["profile"] = SafeParsedProfile.from_parsed_profile(
                    ParsedProfile.model_validate(envelope,extra="ignore")
                )
        return IngestionStatus.model_validate(values)

    async def claim_jobs(
        self, owner: str, batch_size: int, lease_seconds: float
    ) -> list[ClaimedJob]:
        async with self.pool.acquire() as connection, connection.transaction():
            rows = await connection.fetch(
                "WITH eligible AS ("
                " SELECT job_id FROM candidate_ingestion.jobs"
                " WHERE state IN ('QUEUED','RETRY_SCHEDULED','EXTRACTING','PARSING','PERSISTING')"
                " AND available_at <= clock_timestamp()"
                " AND (lease_owner IS NULL OR lease_expires_at <= clock_timestamp())"
                " ORDER BY available_at, accepted_at FOR UPDATE SKIP LOCKED LIMIT $1"
                "), claimed AS ("
                " UPDATE candidate_ingestion.jobs j SET"
                " lease_owner=$2, lease_heartbeat_at=clock_timestamp(),"
                " lease_expires_at=clock_timestamp()+($3 * interval '1 second'),"
                " lease_version=lease_version+1, attempt_count=attempt_count+1,"
                " started_at=coalesce(started_at,clock_timestamp()), updated_at=clock_timestamp(),"
                " state=CASE WHEN state='QUEUED' THEN 'EXTRACTING' WHEN state='RETRY_SCHEDULED' AND stage='EXTRACTION' THEN 'EXTRACTING' WHEN state='RETRY_SCHEDULED' AND stage='PARSING' THEN 'PARSING' WHEN state='RETRY_SCHEDULED' AND stage='PERSISTENCE' THEN 'PERSISTING' ELSE state END,"
                " stage=CASE WHEN state='QUEUED' THEN 'EXTRACTION' ELSE stage END"
                " FROM eligible WHERE j.job_id=eligible.job_id"
                " RETURNING j.*"
                ") SELECT * FROM claimed",
                batch_size,
                owner,
                lease_seconds,
            )
            claims: list[ClaimedJob] = []
            for row in rows:
                await connection.execute(
                    "INSERT INTO candidate_ingestion.job_attempts(attempt_id,job_id,attempt_number,stage,lease_owner,lease_version) VALUES($1,$2,$3,$4,$5,$6)",
                    uuid4(),
                    row["job_id"],
                    row["attempt_count"],
                    row["stage"],
                    owner,
                    row["lease_version"],
                )
                claims.append(
                    ClaimedJob(
                        job_id=row["job_id"],
                        document_id=row["document_id"],
                        candidate_id=row["candidate_id"],
                        telegram_id=row["telegram_id"],
                        state=JobState(row["state"]),
                        stage=JobStage(row["stage"]),
                        attempt_number=row["attempt_count"],
                        lease_owner=owner,
                        lease_version=row["lease_version"],
                        lease_expires_at=row["lease_expires_at"],
                        request_id=row["request_id"],
                        trace_id=row["trace_id"],
                        traceparent=row["traceparent"],
                    )
                )
        return claims

    async def heartbeat(self, claim: ClaimedJob, lease_seconds: float) -> bool:
        result = await self.pool.execute(
            "UPDATE candidate_ingestion.jobs SET lease_heartbeat_at=clock_timestamp(), lease_expires_at=clock_timestamp()+($4*interval '1 second') "
            "WHERE job_id=$1 AND lease_owner=$2 AND lease_version=$3 AND lease_expires_at>clock_timestamp()",
            claim.job_id,
            claim.lease_owner,
            claim.lease_version,
            lease_seconds,
        )
        return result == "UPDATE 1"

    async def transition_owned(
        self, claim: ClaimedJob, state: JobState, stage: JobStage
    ) -> bool:
        completed = state in {JobState.SUCCEEDED, JobState.FAILED}
        result = await self.pool.execute(
            "WITH changed AS (UPDATE candidate_ingestion.jobs SET state=$4,stage=$5,updated_at=clock_timestamp(),"
            "completed_at=CASE WHEN $6 THEN clock_timestamp() ELSE NULL END,lease_owner=NULL,lease_expires_at=NULL,lease_heartbeat_at=NULL "
            "WHERE job_id=$1 AND lease_owner=$2 AND lease_version=$3 RETURNING job_id) "
            "INSERT INTO candidate_ingestion.job_status_events(job_id,from_state,to_state,stage,attempt_number) "
            "SELECT $1,$7,$4,$5,$8 FROM changed",
            claim.job_id,
            claim.lease_owner,
            claim.lease_version,
            state.value,
            stage.value,
            completed,
            claim.state.value,
            claim.attempt_number,
        )
        return result == "INSERT 0 1"

    async def retry_or_fail(
        self,
        claim: ClaimedJob,
        code: ErrorCode,
        retryable: bool,
        delay_seconds: float,
        diagnostic: str,
    ) -> bool:
        target = JobState.RETRY_SCHEDULED if retryable else JobState.FAILED
        outcome = "retry" if retryable else "failed"
        result = await self.pool.execute(
            "WITH changed AS (UPDATE candidate_ingestion.jobs SET state=$4::varchar(32),retryable=$6,error_code=$7,internal_diagnostic=$8,"
            "available_at=clock_timestamp()+($9*interval '1 second'),updated_at=clock_timestamp(),"
            "completed_at=CASE WHEN $4::varchar(32)='FAILED' THEN clock_timestamp() ELSE NULL END,"
            "lease_owner=NULL,lease_expires_at=NULL,lease_heartbeat_at=NULL "
            "WHERE job_id=$1 AND lease_owner=$2 AND lease_version=$3 RETURNING job_id) "
            "UPDATE candidate_ingestion.job_attempts SET completed_at=clock_timestamp(),outcome=$5::varchar(32),error_code=$7,retryable=$6,diagnostic=$8 "
            "WHERE job_id IN (SELECT job_id FROM changed) AND attempt_number=$10",
            claim.job_id,
            claim.lease_owner,
            claim.lease_version,
            target.value,
            outcome,
            retryable,
            code.value,
            diagnostic[:512],
            delay_seconds,
            claim.attempt_number,
        )
        return result == "UPDATE 1"

    @staticmethod
    def _accepted(row: Any) -> AcceptedIngestion:
        job_id = row["job_id"]
        return AcceptedIngestion(
            jobId=job_id,
            status=JobState(row["state"]),
            statusUrl=f"/api/v1/candidate-ingestions/{job_id}",
        )


__all__ = [
    "AcceptanceCommand",
    "ClaimedJob",
    "IngestionRepository",
    "PostgresIngestionRepository",
    "ValidatedDocument",
]
