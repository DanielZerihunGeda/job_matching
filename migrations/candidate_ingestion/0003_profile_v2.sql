-- Run after the human-confirmed v1 reset. A missing start is a real identity
-- case, so use a nullable unique key rather than a non-null primary key.
ALTER TABLE candidate_ingestion.candidate_role
    DROP CONSTRAINT candidate_role_pkey,
    ADD UNIQUE NULLS NOT DISTINCT (snapshot_id, role_id, from_date),
    ADD COLUMN seniority varchar(16) CHECK (seniority IN ('intern','junior','mid','senior','lead','staff','principal')),
    ADD COLUMN engagement_type varchar(16) CHECK (engagement_type IN ('full-time','part-time','contract','freelance','self-employed','internship'));

ALTER TABLE candidate_ingestion.roles DROP COLUMN employment_type, ADD COLUMN aliases text[] NOT NULL DEFAULT '{}';
ALTER TABLE candidate_ingestion.organizations ADD COLUMN aliases text[] NOT NULL DEFAULT '{}';
ALTER TABLE candidate_ingestion.skills ADD COLUMN aliases text[] NOT NULL DEFAULT '{}';
ALTER TABLE candidate_ingestion.languages ADD COLUMN aliases text[] NOT NULL DEFAULT '{}';
ALTER TABLE candidate_ingestion.certifications ALTER COLUMN issuer DROP NOT NULL, ADD COLUMN aliases text[] NOT NULL DEFAULT '{}';
ALTER TABLE candidate_ingestion.locations DROP COLUMN region, DROP COLUMN country_code,
    ADD COLUMN country text NOT NULL, ADD COLUMN aliases text[] NOT NULL DEFAULT '{}';
ALTER TABLE candidate_ingestion.candidate_skill
    ADD COLUMN evidence varchar(16) NOT NULL CHECK (evidence IN ('stated','inferred'));

CREATE TABLE candidate_ingestion.role_project (
    snapshot_id uuid NOT NULL,
    role_id uuid NOT NULL,
    project_id uuid NOT NULL,
    PRIMARY KEY (snapshot_id, role_id, project_id),
    FOREIGN KEY (snapshot_id, role_id) REFERENCES candidate_ingestion.roles(snapshot_id,role_id) ON DELETE CASCADE,
    FOREIGN KEY (snapshot_id, project_id) REFERENCES candidate_ingestion.projects(snapshot_id,project_id) ON DELETE CASCADE
);
GRANT SELECT, INSERT, UPDATE ON candidate_ingestion.role_project TO candidate_ingestion_worker;
GRANT SELECT ON candidate_ingestion.role_project TO candidate_ingestion_projector;
CREATE INDEX snapshot_candidate_order_idx ON candidate_ingestion.parsed_snapshots (candidate_id,created_at,snapshot_id);
