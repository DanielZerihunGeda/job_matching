-- Forward-only PostgreSQL schema for durable candidate document ingestion.
CREATE SCHEMA IF NOT EXISTS candidate_ingestion;

CREATE TABLE IF NOT EXISTS candidate_ingestion.schema_migrations (
    version text PRIMARY KEY,
    applied_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

CREATE TABLE IF NOT EXISTS candidate_ingestion.documents (
    document_id uuid PRIMARY KEY,
    storage_name uuid NOT NULL UNIQUE,
    display_filename varchar(160) NOT NULL,
    format varchar(8) NOT NULL CHECK (format IN ('PDF', 'DOCX')),
    mime_type varchar(128) NOT NULL,
    byte_size bigint NOT NULL CHECK (byte_size > 0),
    sha256 bytea NOT NULL CHECK (octet_length(sha256) = 32),
    body bytea NOT NULL,
    scan_engine varchar(64) NOT NULL,
    scan_engine_version varchar(64),
    scan_signature_version varchar(128),
    scanned_at timestamptz NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    retention_deadline timestamptz NOT NULL,
    legal_hold boolean NOT NULL DEFAULT false,
    deletion_eligible_at timestamptz,
    deleted_at timestamptz,
    CONSTRAINT document_body_size_matches CHECK (octet_length(body) = byte_size),
    CONSTRAINT document_deletion_eligibility CHECK (
        deletion_eligible_at IS NULL OR deletion_eligible_at >= created_at
    )
);

CREATE TABLE IF NOT EXISTS candidate_ingestion.candidate_identities (
    telegram_id bigint PRIMARY KEY,
    candidate_id uuid NOT NULL UNIQUE,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (telegram_id, candidate_id)
);

CREATE TABLE IF NOT EXISTS candidate_ingestion.jobs (
    job_id uuid PRIMARY KEY,
    document_id uuid NOT NULL UNIQUE REFERENCES candidate_ingestion.documents(document_id),
    candidate_id uuid NOT NULL,
    telegram_id bigint NOT NULL,
    caller_id varchar(128) NOT NULL,
    source_message_id varchar(128) NOT NULL,
    idempotency_key varchar(128) NOT NULL,
    state varchar(32) NOT NULL,
    stage varchar(32) NOT NULL,
    attempt_count integer NOT NULL DEFAULT 0 CHECK (attempt_count >= 0),
    available_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    lease_owner varchar(128),
    lease_expires_at timestamptz,
    lease_heartbeat_at timestamptz,
    lease_version bigint NOT NULL DEFAULT 0 CHECK (lease_version >= 0),
    retryable boolean NOT NULL DEFAULT false,
    error_code varchar(64),
    internal_diagnostic varchar(512),
    request_id varchar(128) NOT NULL,
    trace_id varchar(128) NOT NULL,
    accepted_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    started_at timestamptz,
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    completed_at timestamptz,
    CONSTRAINT jobs_state_valid CHECK (state IN (
        'QUEUED','EXTRACTING','PARSING','PERSISTING','GRAPH_PENDING',
        'GRAPHING','RETRY_SCHEDULED','SUCCEEDED','FAILED'
    )),
    CONSTRAINT jobs_stage_valid CHECK (stage IN (
        'ACCEPTANCE','EXTRACTION','PARSING','PERSISTENCE','GRAPH','COMPLETE'
    )),
    CONSTRAINT jobs_live_lease_complete CHECK (
        (lease_owner IS NULL AND lease_expires_at IS NULL AND lease_heartbeat_at IS NULL)
        OR (lease_owner IS NOT NULL AND lease_expires_at IS NOT NULL AND lease_heartbeat_at IS NOT NULL)
    ),
    CONSTRAINT jobs_terminal_completion CHECK (
        (state IN ('SUCCEEDED','FAILED') AND completed_at IS NOT NULL)
        OR (state NOT IN ('SUCCEEDED','FAILED') AND completed_at IS NULL)
    ),
    FOREIGN KEY (telegram_id, candidate_id) REFERENCES candidate_ingestion.candidate_identities(telegram_id, candidate_id),
    UNIQUE (caller_id, source_message_id, idempotency_key)
);

CREATE TABLE IF NOT EXISTS candidate_ingestion.job_attempts (
    attempt_id uuid PRIMARY KEY,
    job_id uuid NOT NULL REFERENCES candidate_ingestion.jobs(job_id),
    attempt_number integer NOT NULL CHECK (attempt_number > 0),
    stage varchar(32) NOT NULL,
    lease_owner varchar(128) NOT NULL,
    lease_version bigint NOT NULL,
    started_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    completed_at timestamptz,
    outcome varchar(32),
    error_code varchar(64),
    retryable boolean,
    diagnostic varchar(512),
    UNIQUE (job_id, attempt_number)
);

CREATE TABLE IF NOT EXISTS candidate_ingestion.job_status_events (
    event_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    job_id uuid NOT NULL REFERENCES candidate_ingestion.jobs(job_id),
    from_state varchar(32),
    to_state varchar(32) NOT NULL,
    stage varchar(32) NOT NULL,
    attempt_number integer NOT NULL CHECK (attempt_number >= 0),
    error_code varchar(64),
    retryable boolean NOT NULL DEFAULT false,
    occurred_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

CREATE TABLE IF NOT EXISTS candidate_ingestion.extracted_artifacts (
    extraction_id uuid PRIMARY KEY,
    job_id uuid NOT NULL UNIQUE REFERENCES candidate_ingestion.jobs(job_id),
    extractor varchar(64) NOT NULL,
    extractor_version varchar(64) NOT NULL,
    trusted_text text NOT NULL CHECK (length(trusted_text) > 0),
    trusted_text_sha256 bytea NOT NULL CHECK (octet_length(trusted_text_sha256) = 32),
    trusted_character_count integer NOT NULL CHECK (trusted_character_count > 0),
    page_or_section_count integer NOT NULL CHECK (page_or_section_count > 0),
    discarded_counts jsonb NOT NULL DEFAULT '{}'::jsonb,
    trust_metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

CREATE TABLE IF NOT EXISTS candidate_ingestion.parsed_snapshots (
    snapshot_id uuid PRIMARY KEY,
    job_id uuid NOT NULL REFERENCES candidate_ingestion.jobs(job_id),
    candidate_id uuid NOT NULL,
    schema_version varchar(64) NOT NULL,
    prompt_version varchar(64) NOT NULL,
    model_id varchar(128) NOT NULL,
    provider_request_id varchar(128),
    input_tokens integer CHECK (input_tokens IS NULL OR input_tokens >= 0),
    output_tokens integer CHECK (output_tokens IS NULL OR output_tokens >= 0),
    envelope jsonb NOT NULL,
    normalizer_version varchar(64) NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (job_id, schema_version)
);

CREATE TABLE IF NOT EXISTS candidate_ingestion.candidates (
    snapshot_id uuid PRIMARY KEY REFERENCES candidate_ingestion.parsed_snapshots(snapshot_id) ON DELETE CASCADE,
    candidate_id uuid NOT NULL,
    telegram_id bigint NOT NULL,
    full_name text NOT NULL,
    email text,
    phone text,
    headline text,
    summary text,
    UNIQUE (snapshot_id, candidate_id)
);

CREATE TABLE IF NOT EXISTS candidate_ingestion.roles (
    snapshot_id uuid NOT NULL REFERENCES candidate_ingestion.parsed_snapshots(snapshot_id) ON DELETE CASCADE,
    role_id uuid NOT NULL,
    source_local_id varchar(128) NOT NULL,
    title text NOT NULL,
    normalized_title text NOT NULL,
    description text,
    employment_type varchar(64),
    embedding double precision[],
    embedding_model varchar(128),
    embedding_dimension integer CHECK (embedding_dimension IS NULL OR embedding_dimension > 0),
    source_order integer,
    PRIMARY KEY (snapshot_id, role_id),
    UNIQUE (snapshot_id, source_local_id),
    CHECK ((embedding IS NULL AND embedding_dimension IS NULL) OR cardinality(embedding) = embedding_dimension)
);

CREATE TABLE IF NOT EXISTS candidate_ingestion.organizations (
    snapshot_id uuid NOT NULL REFERENCES candidate_ingestion.parsed_snapshots(snapshot_id) ON DELETE CASCADE,
    organization_id uuid NOT NULL,
    source_local_id varchar(128) NOT NULL,
    name text NOT NULL,
    normalized_name text NOT NULL,
    entity_type varchar(64),
    industry text,
    website text,
    source_order integer,
    PRIMARY KEY (snapshot_id, organization_id),
    UNIQUE (snapshot_id, source_local_id)
);

CREATE TABLE IF NOT EXISTS candidate_ingestion.projects (
    snapshot_id uuid NOT NULL REFERENCES candidate_ingestion.parsed_snapshots(snapshot_id) ON DELETE CASCADE,
    project_id uuid NOT NULL,
    source_local_id varchar(128) NOT NULL,
    name text NOT NULL,
    normalized_name text NOT NULL,
    project_type varchar(64),
    description text,
    start_date date,
    end_date date,
    embedding double precision[],
    embedding_model varchar(128),
    embedding_dimension integer CHECK (embedding_dimension IS NULL OR embedding_dimension > 0),
    source_order integer,
    PRIMARY KEY (snapshot_id, project_id),
    UNIQUE (snapshot_id, source_local_id),
    CHECK (end_date IS NULL OR start_date IS NULL OR end_date >= start_date),
    CHECK ((embedding IS NULL AND embedding_dimension IS NULL) OR cardinality(embedding) = embedding_dimension)
);

CREATE TABLE IF NOT EXISTS candidate_ingestion.skills (
    snapshot_id uuid NOT NULL REFERENCES candidate_ingestion.parsed_snapshots(snapshot_id) ON DELETE CASCADE,
    skill_id uuid NOT NULL,
    source_local_id varchar(128) NOT NULL,
    name text NOT NULL,
    normalized_name text NOT NULL,
    category text,
    source_order integer,
    PRIMARY KEY (snapshot_id, skill_id),
    UNIQUE (snapshot_id, source_local_id)
);

CREATE TABLE IF NOT EXISTS candidate_ingestion.languages (
    snapshot_id uuid NOT NULL REFERENCES candidate_ingestion.parsed_snapshots(snapshot_id) ON DELETE CASCADE,
    language_id uuid NOT NULL,
    source_local_id varchar(128) NOT NULL,
    iso_code varchar(8),
    name text NOT NULL,
    normalized_name text NOT NULL,
    source_order integer,
    PRIMARY KEY (snapshot_id, language_id),
    UNIQUE (snapshot_id, source_local_id)
);

CREATE TABLE IF NOT EXISTS candidate_ingestion.locations (
    snapshot_id uuid NOT NULL REFERENCES candidate_ingestion.parsed_snapshots(snapshot_id) ON DELETE CASCADE,
    location_id uuid NOT NULL,
    source_local_id varchar(128) NOT NULL,
    city text,
    region text,
    country_code varchar(3),
    normalized_composite text NOT NULL,
    source_order integer,
    PRIMARY KEY (snapshot_id, location_id),
    UNIQUE (snapshot_id, source_local_id)
);

CREATE TABLE IF NOT EXISTS candidate_ingestion.certifications (
    snapshot_id uuid NOT NULL REFERENCES candidate_ingestion.parsed_snapshots(snapshot_id) ON DELETE CASCADE,
    certification_id uuid NOT NULL,
    source_local_id varchar(128) NOT NULL,
    name text NOT NULL,
    issuer text NOT NULL,
    normalized_composite text NOT NULL,
    source_order integer,
    PRIMARY KEY (snapshot_id, certification_id),
    UNIQUE (snapshot_id, source_local_id)
);

CREATE TABLE IF NOT EXISTS candidate_ingestion.candidate_role (
    snapshot_id uuid NOT NULL,
    candidate_id uuid NOT NULL,
    role_id uuid NOT NULL,
    from_date date,
    to_date date,
    is_current boolean NOT NULL DEFAULT false,
    PRIMARY KEY (snapshot_id, candidate_id, role_id),
    FOREIGN KEY (snapshot_id, candidate_id) REFERENCES candidate_ingestion.candidates(snapshot_id, candidate_id) ON DELETE CASCADE,
    FOREIGN KEY (snapshot_id, role_id) REFERENCES candidate_ingestion.roles(snapshot_id, role_id) ON DELETE CASCADE,
    CHECK (to_date IS NULL OR from_date IS NULL OR to_date >= from_date),
    CHECK (NOT is_current OR to_date IS NULL)
);

CREATE TABLE IF NOT EXISTS candidate_ingestion.role_organization (
    snapshot_id uuid NOT NULL,
    role_id uuid NOT NULL,
    organization_id uuid NOT NULL,
    PRIMARY KEY (snapshot_id, role_id, organization_id),
    FOREIGN KEY (snapshot_id, role_id) REFERENCES candidate_ingestion.roles(snapshot_id, role_id) ON DELETE CASCADE,
    FOREIGN KEY (snapshot_id, organization_id) REFERENCES candidate_ingestion.organizations(snapshot_id, organization_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS candidate_ingestion.candidate_skill (
    snapshot_id uuid NOT NULL,
    candidate_id uuid NOT NULL,
    skill_id uuid NOT NULL,
    proficiency varchar(64),
    PRIMARY KEY (snapshot_id, candidate_id, skill_id),
    FOREIGN KEY (snapshot_id, candidate_id) REFERENCES candidate_ingestion.candidates(snapshot_id, candidate_id) ON DELETE CASCADE,
    FOREIGN KEY (snapshot_id, skill_id) REFERENCES candidate_ingestion.skills(snapshot_id, skill_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS candidate_ingestion.role_skill (
    snapshot_id uuid NOT NULL,
    role_id uuid NOT NULL,
    skill_id uuid NOT NULL,
    is_primary boolean,
    PRIMARY KEY (snapshot_id, role_id, skill_id),
    FOREIGN KEY (snapshot_id, role_id) REFERENCES candidate_ingestion.roles(snapshot_id, role_id) ON DELETE CASCADE,
    FOREIGN KEY (snapshot_id, skill_id) REFERENCES candidate_ingestion.skills(snapshot_id, skill_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS candidate_ingestion.candidate_project (
    snapshot_id uuid NOT NULL,
    candidate_id uuid NOT NULL,
    project_id uuid NOT NULL,
    PRIMARY KEY (snapshot_id, candidate_id, project_id),
    FOREIGN KEY (snapshot_id, candidate_id) REFERENCES candidate_ingestion.candidates(snapshot_id, candidate_id) ON DELETE CASCADE,
    FOREIGN KEY (snapshot_id, project_id) REFERENCES candidate_ingestion.projects(snapshot_id, project_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS candidate_ingestion.project_skill (
    snapshot_id uuid NOT NULL,
    project_id uuid NOT NULL,
    skill_id uuid NOT NULL,
    is_primary boolean,
    PRIMARY KEY (snapshot_id, project_id, skill_id),
    FOREIGN KEY (snapshot_id, project_id) REFERENCES candidate_ingestion.projects(snapshot_id, project_id) ON DELETE CASCADE,
    FOREIGN KEY (snapshot_id, skill_id) REFERENCES candidate_ingestion.skills(snapshot_id, skill_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS candidate_ingestion.candidate_language (
    snapshot_id uuid NOT NULL,
    candidate_id uuid NOT NULL,
    language_id uuid NOT NULL,
    proficiency varchar(64),
    is_native boolean,
    PRIMARY KEY (snapshot_id, candidate_id, language_id),
    FOREIGN KEY (snapshot_id, candidate_id) REFERENCES candidate_ingestion.candidates(snapshot_id, candidate_id) ON DELETE CASCADE,
    FOREIGN KEY (snapshot_id, language_id) REFERENCES candidate_ingestion.languages(snapshot_id, language_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS candidate_ingestion.candidate_location (
    snapshot_id uuid NOT NULL,
    candidate_id uuid NOT NULL,
    location_id uuid NOT NULL,
    PRIMARY KEY (snapshot_id, candidate_id, location_id),
    FOREIGN KEY (snapshot_id, candidate_id) REFERENCES candidate_ingestion.candidates(snapshot_id, candidate_id) ON DELETE CASCADE,
    FOREIGN KEY (snapshot_id, location_id) REFERENCES candidate_ingestion.locations(snapshot_id, location_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS candidate_ingestion.candidate_certification (
    snapshot_id uuid NOT NULL,
    candidate_id uuid NOT NULL,
    certification_id uuid NOT NULL,
    credential_id text,
    issue_date date,
    expiry_date date,
    credential_url text,
    PRIMARY KEY (snapshot_id, candidate_id, certification_id),
    FOREIGN KEY (snapshot_id, candidate_id) REFERENCES candidate_ingestion.candidates(snapshot_id, candidate_id) ON DELETE CASCADE,
    FOREIGN KEY (snapshot_id, certification_id) REFERENCES candidate_ingestion.certifications(snapshot_id, certification_id) ON DELETE CASCADE,
    CHECK (expiry_date IS NULL OR issue_date IS NULL OR expiry_date >= issue_date)
);

CREATE TABLE IF NOT EXISTS candidate_ingestion.graph_outbox (
    outbox_id uuid PRIMARY KEY,
    snapshot_id uuid NOT NULL UNIQUE REFERENCES candidate_ingestion.parsed_snapshots(snapshot_id),
    job_id uuid NOT NULL REFERENCES candidate_ingestion.jobs(job_id),
    projection_version varchar(64) NOT NULL,
    state varchar(16) NOT NULL DEFAULT 'PENDING' CHECK (state IN ('PENDING','LEASED','SUCCEEDED','FAILED')),
    attempt_count integer NOT NULL DEFAULT 0 CHECK (attempt_count >= 0),
    available_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    lease_owner varchar(128),
    lease_expires_at timestamptz,
    lease_heartbeat_at timestamptz,
    lease_version bigint NOT NULL DEFAULT 0,
    retryable boolean NOT NULL DEFAULT false,
    error_code varchar(64),
    internal_diagnostic varchar(512),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    completed_at timestamptz,
    UNIQUE (snapshot_id, projection_version),
    CHECK (
        (lease_owner IS NULL AND lease_expires_at IS NULL AND lease_heartbeat_at IS NULL)
        OR (lease_owner IS NOT NULL AND lease_expires_at IS NOT NULL AND lease_heartbeat_at IS NOT NULL)
    )
);

CREATE INDEX IF NOT EXISTS jobs_ready_idx ON candidate_ingestion.jobs (available_at, accepted_at)
    WHERE state IN ('QUEUED','RETRY_SCHEDULED') AND lease_owner IS NULL;
CREATE INDEX IF NOT EXISTS jobs_expired_lease_idx ON candidate_ingestion.jobs (lease_expires_at)
    WHERE lease_owner IS NOT NULL;
CREATE INDEX IF NOT EXISTS jobs_status_idx ON candidate_ingestion.jobs (caller_id, job_id);
CREATE INDEX IF NOT EXISTS jobs_telegram_history_idx ON candidate_ingestion.jobs (telegram_id, accepted_at DESC);
CREATE INDEX IF NOT EXISTS documents_digest_idx ON candidate_ingestion.documents (sha256);
CREATE INDEX IF NOT EXISTS documents_retention_idx ON candidate_ingestion.documents (retention_deadline)
    WHERE deleted_at IS NULL AND legal_hold = false;
CREATE INDEX IF NOT EXISTS outbox_ready_idx ON candidate_ingestion.graph_outbox (available_at, created_at)
    WHERE state IN ('PENDING','FAILED') AND lease_owner IS NULL;
CREATE INDEX IF NOT EXISTS outbox_expired_lease_idx ON candidate_ingestion.graph_outbox (lease_expires_at)
    WHERE lease_owner IS NOT NULL;

DO $$ BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'candidate_ingestion_api') THEN CREATE ROLE candidate_ingestion_api NOLOGIN; END IF;
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'candidate_ingestion_worker') THEN CREATE ROLE candidate_ingestion_worker NOLOGIN; END IF;
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'candidate_ingestion_projector') THEN CREATE ROLE candidate_ingestion_projector NOLOGIN; END IF;
END $$;
REVOKE ALL ON SCHEMA candidate_ingestion FROM PUBLIC;
GRANT USAGE ON SCHEMA candidate_ingestion TO candidate_ingestion_api, candidate_ingestion_worker, candidate_ingestion_projector;
GRANT INSERT ON candidate_ingestion.documents, candidate_ingestion.jobs, candidate_ingestion.job_status_events TO candidate_ingestion_api;
GRANT INSERT, UPDATE ON candidate_ingestion.candidate_identities TO candidate_ingestion_api;
GRANT SELECT (candidate_id,updated_at) ON candidate_ingestion.candidate_identities TO candidate_ingestion_api;
GRANT SELECT (job_id,state,stage,caller_id,source_message_id,idempotency_key,accepted_at,started_at,updated_at,completed_at,attempt_count,retryable,available_at,error_code)
 ON candidate_ingestion.jobs TO candidate_ingestion_api;
GRANT SELECT ON candidate_ingestion.job_status_events TO candidate_ingestion_api;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA candidate_ingestion TO candidate_ingestion_api;
GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA candidate_ingestion TO candidate_ingestion_worker;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA candidate_ingestion TO candidate_ingestion_worker;
GRANT SELECT, UPDATE ON candidate_ingestion.graph_outbox, candidate_ingestion.jobs TO candidate_ingestion_projector;
GRANT SELECT ON candidate_ingestion.parsed_snapshots, candidate_ingestion.candidates,
 candidate_ingestion.roles, candidate_ingestion.organizations, candidate_ingestion.projects,
 candidate_ingestion.skills, candidate_ingestion.languages, candidate_ingestion.locations,
 candidate_ingestion.certifications, candidate_ingestion.candidate_role,
 candidate_ingestion.role_organization, candidate_ingestion.candidate_skill,
 candidate_ingestion.role_skill, candidate_ingestion.candidate_project,
 candidate_ingestion.project_skill, candidate_ingestion.candidate_language,
 candidate_ingestion.candidate_location, candidate_ingestion.candidate_certification
 TO candidate_ingestion_projector;
