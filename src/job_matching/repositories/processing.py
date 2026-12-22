"""Transactional persistence for extraction, parsed snapshots, and graph outbox."""

from __future__ import annotations

import json
from dataclasses import dataclass
from uuid import UUID, uuid4

import asyncpg

from job_matching.domain import ErrorCode, IngestionError
from job_matching.repositories.ingestion import ClaimedJob
from job_matching.schemas.profile import ParsedProfile
from job_matching.services.extraction import ExtractionResult
from job_matching.services.normalization import (
    NORMALIZER_VERSION,
    composite,
    normalize_iso,
    normalize_text,
    normalize_url,
    role_title_key,
)
from job_matching.services.parsing import ParsedResult
from job_matching.tracing import current_stage


@dataclass(frozen=True, slots=True)
class RetainedDocument:
    document_id: UUID
    format: str
    body: bytes


@dataclass(frozen=True, slots=True)
class StoredExtraction:
    trusted_text: str
    extractor: str
    extractor_version: str


@dataclass(frozen=True, slots=True)
class OutboxClaim:
    outbox_id: UUID
    snapshot_id: UUID
    job_id: UUID
    projection_version: str
    attempt_number: int
    job_attempt_number: int
    lease_owner: str
    lease_version: int
    request_id: str
    trace_id: str
    traceparent: str | None = None
    older_projected: int = 0
    skipped_for_ordering: int = 0


class PostgresProcessingRepository:
    def __init__(
        self,
        pool: asyncpg.Pool,
        *,
        embedding_dimensions: int | None = None,
        normalizer_version: str = NORMALIZER_VERSION,
    ) -> None:
        self.pool = pool
        self.normalizer_version = normalizer_version
        self.embedding_dimensions = embedding_dimensions

    async def load_document(self, claim: ClaimedJob) -> RetainedDocument:
        row = await self.pool.fetchrow(
            "SELECT d.document_id,d.format,d.body FROM candidate_ingestion.documents d JOIN candidate_ingestion.jobs j USING(document_id) WHERE j.job_id=$1",
            claim.job_id,
        )
        if row is None:
            raise LookupError("retained document missing")
        return RetainedDocument(row["document_id"], row["format"], bytes(row["body"]))

    async def operational_metrics(self) -> dict[str, float]:
        row = await self.pool.fetchrow(
            "SELECT "
            "(SELECT count(*) FROM candidate_ingestion.jobs WHERE state IN ('QUEUED','RETRY_SCHEDULED'))::float AS queue_depth,"
            "coalesce((SELECT extract(epoch FROM clock_timestamp()-min(accepted_at)) FROM candidate_ingestion.jobs WHERE state IN ('QUEUED','RETRY_SCHEDULED')),0)::float AS oldest_ready_job_seconds,"
            "(SELECT count(*) FROM candidate_ingestion.jobs WHERE lease_owner IS NOT NULL AND lease_expires_at>clock_timestamp())::float AS active_leases,"
            "(SELECT count(*) FROM candidate_ingestion.jobs WHERE lease_owner IS NOT NULL AND lease_expires_at<=clock_timestamp())::float AS expired_leases,"
            "(SELECT count(*) FROM candidate_ingestion.graph_outbox WHERE state IN ('PENDING','LEASED') OR (state='FAILED' AND retryable=true))::float AS outbox_depth,"
            "coalesce((SELECT extract(epoch FROM clock_timestamp()-min(created_at)) FROM candidate_ingestion.graph_outbox WHERE state IN ('PENDING','LEASED') OR (state='FAILED' AND retryable=true)),0)::float AS outbox_lag_seconds,"
            "coalesce((SELECT sum(byte_size) FROM candidate_ingestion.documents WHERE deleted_at IS NULL),0)::float AS retained_bytes,"
            "(SELECT count(*) FROM candidate_ingestion.documents WHERE retention_deadline<=clock_timestamp() AND legal_hold=false AND deleted_at IS NULL)::float AS retention_backlog"
        )
        return {key: float(value) for key, value in dict(row).items()}

    async def get_extraction(self, job_id: UUID) -> StoredExtraction | None:
        row = await self.pool.fetchrow(
            "SELECT trusted_text,extractor,extractor_version FROM candidate_ingestion.extracted_artifacts WHERE job_id=$1",
            job_id,
        )
        return StoredExtraction(**dict(row)) if row else None

    async def save_extraction(
        self, claim: ClaimedJob, result: ExtractionResult
    ) -> bool:
        async with self.pool.acquire() as connection, connection.transaction():
            owned = await connection.fetchval(
                "SELECT true FROM candidate_ingestion.jobs WHERE job_id=$1 AND lease_owner=$2 AND lease_version=$3 FOR UPDATE",
                claim.job_id,
                claim.lease_owner,
                claim.lease_version,
            )
            if not owned:
                return False
            await connection.execute(
                "INSERT INTO candidate_ingestion.extracted_artifacts(extraction_id,job_id,extractor,extractor_version,trusted_text,trusted_text_sha256,trusted_character_count,page_or_section_count,discarded_counts,trust_metadata) "
                "VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9::jsonb,$10::jsonb) ON CONFLICT(job_id) DO NOTHING",
                uuid4(),
                claim.job_id,
                result.extractor,
                result.extractor_version,
                result.trusted_text,
                result.digest,
                len(result.trusted_text),
                result.page_or_section_count,
                json.dumps(result.discarded_counts),
                json.dumps(result.trust_metadata),
            )
            await connection.execute(
                "UPDATE candidate_ingestion.jobs SET state='PARSING',stage='PARSING',updated_at=clock_timestamp(),lease_owner=NULL,lease_expires_at=NULL,lease_heartbeat_at=NULL "
                "WHERE job_id=$1 AND lease_owner=$2 AND lease_version=$3",
                claim.job_id,
                claim.lease_owner,
                claim.lease_version,
            )
            await connection.execute(
                "INSERT INTO candidate_ingestion.job_status_events(job_id,from_state,to_state,stage,attempt_number) VALUES($1,$2,'PARSING','PARSING',$3)",
                claim.job_id,
                claim.state.value,
                claim.attempt_number,
            )
            await connection.execute(
                "UPDATE candidate_ingestion.job_attempts SET completed_at=clock_timestamp(),outcome='success',retryable=false WHERE job_id=$1 AND attempt_number=$2",
                claim.job_id,
                claim.attempt_number,
            )
        return True

    async def existing_snapshot(self, job_id: UUID, schema_version: str) -> UUID | None:
        return await self.pool.fetchval(
            "SELECT snapshot_id FROM candidate_ingestion.parsed_snapshots WHERE job_id=$1 AND schema_version=$2",
            job_id,
            schema_version,
        )

    async def save_parsed(
        self,
        claim: ClaimedJob,
        parsed: ParsedResult,
        *,
        prompt_version: str,
        model_id: str,
        projection_version: str,
    ) -> UUID | None:
        profile = parsed.profile
        self._validate_embedding_dimensions(profile)
        snapshot_id, outbox_id = uuid4(), uuid4()
        async with self.pool.acquire() as connection, connection.transaction():
            owned = await connection.fetchval(
                "SELECT true FROM candidate_ingestion.jobs WHERE job_id=$1 AND lease_owner=$2 AND lease_version=$3 FOR UPDATE",
                claim.job_id,
                claim.lease_owner,
                claim.lease_version,
            )
            if not owned:
                return None
            # Serialize publication too, so an earlier snapshot cannot commit
            # after a newer one has already been leased.
            await connection.execute(
                "SELECT candidate_id FROM candidate_ingestion.candidate_identities WHERE candidate_id=$1 FOR UPDATE",
                claim.candidate_id,
            )
            existing = await connection.fetchval(
                "SELECT snapshot_id FROM candidate_ingestion.parsed_snapshots WHERE job_id=$1 AND schema_version=$2",
                claim.job_id,
                profile.schema_version,
            )
            if existing:
                return existing
            await connection.execute(
                "UPDATE candidate_ingestion.jobs SET state='PERSISTING',stage='PERSISTENCE',updated_at=clock_timestamp() WHERE job_id=$1",
                claim.job_id,
            )
            await connection.execute(
                "INSERT INTO candidate_ingestion.parsed_snapshots(snapshot_id,job_id,candidate_id,schema_version,prompt_version,model_id,provider_request_id,input_tokens,output_tokens,envelope,normalizer_version) "
                "VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10::jsonb,$11)",
                snapshot_id,
                claim.job_id,
                claim.candidate_id,
                profile.schema_version,
                prompt_version,
                model_id,
                parsed.provider_request_id,
                parsed.input_tokens,
                parsed.output_tokens,
                json.dumps(
                    {
                        **profile.model_dump(mode="json"),
                        "validation_warnings": parsed.validation_warnings,
                    }
                ),
                self.normalizer_version,
            )
            candidate = profile.candidate
            await connection.execute(
                "INSERT INTO candidate_ingestion.candidates VALUES($1,$2,$3,$4,$5,$6,$7,$8)",
                snapshot_id,
                candidate.candidate_id,
                candidate.telegram_id,
                candidate.full_name,
                candidate.email,
                candidate.phone,
                candidate.headline,
                candidate.summary,
            )
            await self._insert_entities(connection, snapshot_id, profile)
            await self._insert_relationships(connection, snapshot_id, profile)
            await connection.execute(
                "INSERT INTO candidate_ingestion.graph_outbox(outbox_id,snapshot_id,job_id,projection_version) VALUES($1,$2,$3,$4)",
                outbox_id,
                snapshot_id,
                claim.job_id,
                projection_version,
            )
            await connection.execute(
                "UPDATE candidate_ingestion.jobs SET state='GRAPH_PENDING',stage='GRAPH',updated_at=clock_timestamp(),lease_owner=NULL,lease_expires_at=NULL,lease_heartbeat_at=NULL WHERE job_id=$1 AND lease_owner=$2 AND lease_version=$3",
                claim.job_id,
                claim.lease_owner,
                claim.lease_version,
            )
            await connection.execute(
                "INSERT INTO candidate_ingestion.job_status_events(job_id,from_state,to_state,stage,attempt_number) VALUES($1,$2,'GRAPH_PENDING','GRAPH',$3)",
                claim.job_id,
                claim.state.value,
                claim.attempt_number,
            )
            await connection.execute(
                "UPDATE candidate_ingestion.job_attempts SET completed_at=clock_timestamp(),outcome='success',retryable=false WHERE job_id=$1 AND attempt_number=$2",
                claim.job_id,
                claim.attempt_number,
            )
        current_stage().output(
            {
                "snapshotId": snapshot_id,
                "outboxId": outbox_id,
                "model": model_id,
                "prompt_version": prompt_version,
            }
        )
        return snapshot_id

    def _validate_embedding_dimensions(self, profile: ParsedProfile) -> None:
        if self.embedding_dimensions is None:
            return
        for item in (*profile.roles, *profile.projects):
            if (
                item.embedding is None
                or item.embedding_model is None
                or len(item.embedding) != self.embedding_dimensions
            ):
                raise IngestionError(
                    ErrorCode.EMBEDDING_CONFIGURATION_INVALID,
                    False,
                    "persistence_dimension_mismatch",
                )

    async def _insert_entities(
        self,
        connection: asyncpg.Connection,
        snapshot_id: UUID,
        profile: ParsedProfile,
    ) -> None:
        for order, item in enumerate(profile.roles):
            await connection.execute(
                "INSERT INTO candidate_ingestion.roles VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11)",
                snapshot_id,
                item.role_id,
                item.local_id,
                item.title,
                role_title_key(item.title)[0],
                item.description,
                item.embedding,
                item.embedding_model,
                len(item.embedding) if item.embedding else None,
                order,
                item.aliases,
            )
        for order, item in enumerate(profile.organizations):
            await connection.execute(
                "INSERT INTO candidate_ingestion.organizations VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10)",
                snapshot_id,
                item.organization_id,
                item.local_id,
                item.name,
                normalize_text(item.name),
                item.entity_type,
                item.industry,
                normalize_url(str(item.website)) if item.website else None,
                order,
                item.aliases,
            )
        for order, item in enumerate(profile.projects):
            await connection.execute(
                "INSERT INTO candidate_ingestion.projects VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13)",
                snapshot_id,
                item.project_id,
                item.local_id,
                item.name,
                normalize_text(item.name),
                item.project_type,
                item.description,
                item.start_date,
                item.end_date,
                item.embedding,
                item.embedding_model,
                len(item.embedding) if item.embedding else None,
                order,
            )
        for order, item in enumerate(profile.skills):
            await connection.execute(
                "INSERT INTO candidate_ingestion.skills VALUES($1,$2,$3,$4,$5,$6,$7,$8)",
                snapshot_id,
                item.skill_id,
                item.local_id,
                item.name,
                normalize_text(item.name),
                item.category,
                order,
                item.aliases,
            )
        for order, item in enumerate(profile.languages):
            await connection.execute(
                "INSERT INTO candidate_ingestion.languages VALUES($1,$2,$3,$4,$5,$6,$7,$8)",
                snapshot_id,
                item.language_id,
                item.local_id,
                normalize_iso(item.iso_code),
                item.name,
                normalize_text(item.name),
                order,
                item.aliases,
            )
        for order, item in enumerate(profile.locations):
            await connection.execute(
                "INSERT INTO candidate_ingestion.locations VALUES($1,$2,$3,$4,$5,$6,$7,$8)",
                snapshot_id,
                item.location_id,
                item.local_id,
                item.city,
                composite(item.country, item.city),
                order,
                item.country,
                item.aliases,
            )
        for order, item in enumerate(profile.certifications):
            await connection.execute(
                "INSERT INTO candidate_ingestion.certifications VALUES($1,$2,$3,$4,$5,$6,$7,$8)",
                snapshot_id,
                item.certification_id,
                item.local_id,
                item.name,
                item.issuer,
                composite(item.name, item.issuer),
                order,
                item.aliases,
            )

    async def _insert_relationships(
        self,
        connection: asyncpg.Connection,
        snapshot_id: UUID,
        profile: ParsedProfile,
    ) -> None:
        candidate_id = profile.candidate.candidate_id
        role = {item.local_id: item.role_id for item in profile.roles}
        org = {item.local_id: item.organization_id for item in profile.organizations}
        project = {item.local_id: item.project_id for item in profile.projects}
        skill = {item.local_id: item.skill_id for item in profile.skills}
        language = {item.local_id: item.language_id for item in profile.languages}
        location = {item.local_id: item.location_id for item in profile.locations}
        cert = {item.local_id: item.certification_id for item in profile.certifications}
        for item in profile.candidate_roles:
            await connection.execute(
                "INSERT INTO candidate_ingestion.candidate_role VALUES($1,$2,$3,$4,$5,$6,$7,$8)",
                snapshot_id,
                candidate_id,
                role[item.role_ref],
                item.from_date,
                item.to_date,
                item.is_current,
                item.seniority,
                item.engagement_type,
            )
        for item in profile.role_organizations:
            await connection.execute(
                "INSERT INTO candidate_ingestion.role_organization VALUES($1,$2,$3)",
                snapshot_id,
                role[item.role_ref],
                org[item.organization_ref],
            )
        for item in profile.candidate_skills:
            await connection.execute(
                "INSERT INTO candidate_ingestion.candidate_skill VALUES($1,$2,$3,$4,$5)",
                snapshot_id,
                candidate_id,
                skill[item.skill_ref],
                item.proficiency,
                item.evidence,
            )
        for item in profile.role_skills:
            await connection.execute(
                "INSERT INTO candidate_ingestion.role_skill VALUES($1,$2,$3,$4)",
                snapshot_id,
                role[item.role_ref],
                skill[item.skill_ref],
                item.is_primary,
            )
        for item in profile.role_projects:
            await connection.execute(
                "INSERT INTO candidate_ingestion.role_project VALUES($1,$2,$3)",
                snapshot_id,
                role[item.role_ref],
                project[item.project_ref],
            )
        for item in profile.candidate_projects:
            await connection.execute(
                "INSERT INTO candidate_ingestion.candidate_project VALUES($1,$2,$3)",
                snapshot_id,
                candidate_id,
                project[item.project_ref],
            )
        for item in profile.project_skills:
            await connection.execute(
                "INSERT INTO candidate_ingestion.project_skill VALUES($1,$2,$3,$4)",
                snapshot_id,
                project[item.project_ref],
                skill[item.skill_ref],
                item.is_primary,
            )
        for item in profile.candidate_languages:
            await connection.execute(
                "INSERT INTO candidate_ingestion.candidate_language VALUES($1,$2,$3,$4,$5)",
                snapshot_id,
                candidate_id,
                language[item.language_ref],
                item.proficiency,
                item.is_native,
            )
        for item in profile.candidate_locations:
            await connection.execute(
                "INSERT INTO candidate_ingestion.candidate_location VALUES($1,$2,$3)",
                snapshot_id,
                candidate_id,
                location[item.location_ref],
            )
        for item in profile.candidate_certifications:
            await connection.execute(
                "INSERT INTO candidate_ingestion.candidate_certification VALUES($1,$2,$3,$4,$5,$6,$7)",
                snapshot_id,
                candidate_id,
                cert[item.certification_ref],
                item.credential_id,
                item.issue_date,
                item.expiry_date,
                str(item.credential_url) if item.credential_url else None,
            )

    async def claim_outbox(
        self, owner: str, batch_size: int, lease_seconds: float
    ) -> list[OutboxClaim]:
        async with self.pool.acquire() as connection, connection.transaction():
            rows = await connection.fetch(
                """
                WITH outstanding AS (
                    SELECT o.outbox_id, s.candidate_id, s.created_at, s.snapshot_id,
                           row_number() OVER (PARTITION BY s.candidate_id ORDER BY s.created_at,s.snapshot_id) AS position,
                           bool_or(o.lease_expires_at > now()) OVER (PARTITION BY s.candidate_id) AS busy,
                           o.available_at <= now() AND (o.lease_owner IS NULL OR o.lease_expires_at <= now()) AS ready
                    FROM candidate_ingestion.graph_outbox o
                    JOIN candidate_ingestion.parsed_snapshots s USING(snapshot_id)
                    WHERE state IN ('PENDING','LEASED') OR (state='FAILED' AND retryable=true)
                ), eligible AS (
                    SELECT o.outbox_id, q.candidate_id, q.created_at
                    FROM outstanding q JOIN candidate_ingestion.graph_outbox o USING(outbox_id)
                    WHERE q.position=1 AND q.busy IS NOT TRUE AND q.ready
                      AND (o.lease_owner IS NULL OR o.lease_expires_at <= now())
                      AND (o.state IN ('PENDING','LEASED') OR (o.state='FAILED' AND o.retryable))
                      AND o.available_at <= now()
                    ORDER BY q.created_at,q.snapshot_id
                    FOR UPDATE OF o SKIP LOCKED LIMIT $1
                ), claimed AS (
                    UPDATE candidate_ingestion.graph_outbox o
                    SET state='LEASED',lease_owner=$2,lease_heartbeat_at=clock_timestamp(),
                        lease_expires_at=clock_timestamp()+($3*interval '1 second'),
                        lease_version=lease_version+1,attempt_count=attempt_count+1,updated_at=clock_timestamp()
                    FROM eligible e WHERE o.outbox_id=e.outbox_id
                    RETURNING o.*,e.candidate_id,e.created_at AS snapshot_created
                )
                SELECT c.*,j.request_id,j.trace_id,j.traceparent,j.attempt_count AS job_attempt_count,
                    (SELECT count(*) FROM outstanding WHERE ready AND (position>1 OR busy)) AS skipped,
                    (SELECT count(*) FROM candidate_ingestion.parsed_snapshots s
                     JOIN candidate_ingestion.graph_outbox done USING(snapshot_id)
                     WHERE s.candidate_id=c.candidate_id AND done.state='SUCCEEDED'
                       AND (s.created_at,s.snapshot_id)<(c.snapshot_created,c.snapshot_id)) AS older
                FROM claimed c JOIN candidate_ingestion.jobs j USING(job_id)
                """,
                batch_size,
                owner,
                lease_seconds,
            )
            claims = [
                OutboxClaim(
                    row["outbox_id"],
                    row["snapshot_id"],
                    row["job_id"],
                    row["projection_version"],
                    row["attempt_count"],
                    row["job_attempt_count"] + 1,
                    owner,
                    row["lease_version"],
                    row["request_id"],
                    row["trace_id"],
                    row["traceparent"],
                    row["older"],
                    row["skipped"],
                )
                for row in rows
            ]
            for claim in claims:
                changed = await connection.fetchval(
                    "UPDATE candidate_ingestion.jobs SET state='GRAPHING',stage='GRAPH',attempt_count=$2,started_at=coalesce(started_at,clock_timestamp()),updated_at=clock_timestamp() WHERE job_id=$1 AND state IN('GRAPH_PENDING','GRAPHING') RETURNING job_id",
                    claim.job_id,
                    claim.job_attempt_number,
                )
                if changed:
                    await connection.execute(
                        "INSERT INTO candidate_ingestion.job_status_events(job_id,from_state,to_state,stage,attempt_number) VALUES($1,'GRAPH_PENDING','GRAPHING','GRAPH',$2)",
                        claim.job_id,
                        claim.job_attempt_number,
                    )
                    await connection.execute(
                        "INSERT INTO candidate_ingestion.job_attempts(attempt_id,job_id,attempt_number,stage,lease_owner,lease_version) VALUES($1,$2,$3,'GRAPH',$4,$5) ON CONFLICT(job_id,attempt_number) DO NOTHING",
                        uuid4(),
                        claim.job_id,
                        claim.job_attempt_number,
                        owner,
                        claim.lease_version,
                    )
        return claims

    async def load_snapshot(self, snapshot_id: UUID) -> ParsedProfile:
        envelope = await self.pool.fetchval(
            "SELECT envelope FROM candidate_ingestion.parsed_snapshots WHERE snapshot_id=$1",
            snapshot_id,
        )
        if envelope is None:
            raise LookupError("parsed snapshot missing")
        if isinstance(envelope, str):
            envelope = json.loads(envelope)
        return ParsedProfile.from_snapshot(envelope)

    async def heartbeat_outbox(self, claim: OutboxClaim, lease_seconds: float) -> bool:
        result = await self.pool.execute(
            "UPDATE candidate_ingestion.graph_outbox SET lease_heartbeat_at=clock_timestamp(),lease_expires_at=clock_timestamp()+($4*interval '1 second'),updated_at=clock_timestamp() WHERE outbox_id=$1 AND lease_owner=$2 AND lease_version=$3 AND lease_expires_at>clock_timestamp()",
            claim.outbox_id,
            claim.lease_owner,
            claim.lease_version,
            lease_seconds,
        )
        return result == "UPDATE 1"

    async def complete_outbox(self, claim: OutboxClaim) -> bool:
        async with self.pool.acquire() as connection, connection.transaction():
            changed = await connection.fetchval(
                "UPDATE candidate_ingestion.graph_outbox SET state='SUCCEEDED',retryable=false,error_code=NULL,completed_at=clock_timestamp(),updated_at=clock_timestamp(),lease_owner=NULL,lease_expires_at=NULL,lease_heartbeat_at=NULL WHERE outbox_id=$1 AND lease_owner=$2 AND lease_version=$3 RETURNING job_id",
                claim.outbox_id,
                claim.lease_owner,
                claim.lease_version,
            )
            if not changed:
                return False
            await connection.execute(
                "UPDATE candidate_ingestion.jobs SET state='SUCCEEDED',stage='COMPLETE',retryable=false,error_code=NULL,completed_at=clock_timestamp(),updated_at=clock_timestamp() WHERE job_id=$1",
                claim.job_id,
            )
            await connection.execute(
                "INSERT INTO candidate_ingestion.job_status_events(job_id,from_state,to_state,stage,attempt_number) VALUES($1,'GRAPHING','SUCCEEDED','COMPLETE',$2)",
                claim.job_id,
                claim.job_attempt_number,
            )
            await connection.execute(
                "UPDATE candidate_ingestion.job_attempts SET completed_at=clock_timestamp(),outcome='success',retryable=false WHERE job_id=$1 AND attempt_number=$2",
                claim.job_id,
                claim.job_attempt_number,
            )
        return True

    async def retry_outbox(
        self,
        claim: OutboxClaim,
        *,
        error_code: str,
        retryable: bool,
        delay_seconds: float,
        diagnostic: str,
    ) -> bool:
        target = "FAILED"
        async with self.pool.acquire() as connection, connection.transaction():
            changed = await connection.fetchval(
                "UPDATE candidate_ingestion.graph_outbox SET state=$4,retryable=$5,error_code=$6,internal_diagnostic=$7,available_at=clock_timestamp()+($8*interval '1 second'),updated_at=clock_timestamp(),completed_at=CASE WHEN $5 THEN NULL ELSE clock_timestamp() END,lease_owner=NULL,lease_expires_at=NULL,lease_heartbeat_at=NULL WHERE outbox_id=$1 AND lease_owner=$2 AND lease_version=$3 RETURNING job_id",
                claim.outbox_id,
                claim.lease_owner,
                claim.lease_version,
                target,
                retryable,
                error_code,
                diagnostic[:512],
                delay_seconds,
            )
            if not changed:
                return False
            if retryable:
                await connection.execute(
                    "UPDATE candidate_ingestion.jobs SET state='GRAPH_PENDING',stage='GRAPH',retryable=true,error_code=$2,available_at=clock_timestamp()+($3*interval '1 second'),updated_at=clock_timestamp() WHERE job_id=$1",
                    claim.job_id,
                    error_code,
                    delay_seconds,
                )
                to_state = "GRAPH_PENDING"
            else:
                await connection.execute(
                    "UPDATE candidate_ingestion.jobs SET state='FAILED',stage='GRAPH',retryable=false,error_code=$2,internal_diagnostic=$3,completed_at=clock_timestamp(),updated_at=clock_timestamp() WHERE job_id=$1",
                    claim.job_id,
                    error_code,
                    diagnostic[:512],
                )
                to_state = "FAILED"
            await connection.execute(
                "INSERT INTO candidate_ingestion.job_status_events(job_id,from_state,to_state,stage,attempt_number,error_code,retryable) VALUES($1,'GRAPHING',$2,'GRAPH',$3,$4,$5)",
                claim.job_id,
                to_state,
                claim.job_attempt_number,
                error_code,
                retryable,
            )
            await connection.execute(
                "UPDATE candidate_ingestion.job_attempts SET completed_at=clock_timestamp(),outcome=$3,error_code=$4,retryable=$5,diagnostic=$6 WHERE job_id=$1 AND attempt_number=$2",
                claim.job_id,
                claim.job_attempt_number,
                "retry" if retryable else "failed",
                error_code,
                retryable,
                diagnostic[:512],
            )
        return True


__all__ = [
    "OutboxClaim",
    "PostgresProcessingRepository",
    "RetainedDocument",
    "StoredExtraction",
]
