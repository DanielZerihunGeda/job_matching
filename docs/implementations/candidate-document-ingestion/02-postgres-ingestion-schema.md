# Create the durable PostgreSQL ingestion schema

## Objective
Provide restart-safe job orchestration, retained validated documents, versioned relational candidate data, status history, and a transactional Neo4j projection outbox in a dedicated PostgreSQL schema.

## Source traceability
- Roadmap: `flowcharts/documents/document_uploading_workflow.mermaid` — accepted document boundary and temporary-file deletion branch.
- Roadmap: `flowcharts/documents/parsing_workflow.mermaid` — final validated parsed fields.
- Roadmap: `flowcharts/documents/ingestion_workflow.mermaid` — incoming normalized candidate graph data.
- Flowchart: `flowcharts/documents/profile_graph.mermaid` — node and relationship fields to persist relationally before projection.

## Scope
- Versioned migrations for a dedicated `candidate_ingestion` PostgreSQL schema.
- Tables for retained validated documents, jobs, attempts, status events, parsed snapshots, relational entities and associations, and graph outbox deliveries.
- Constraints, indexes, leases, retry scheduling, retention metadata, and least-privilege roles.

## Non-goals
- Do not add tables to the existing bot schema or use tables defined under `bot/`.
- Do not store rejected, malware-positive, or unvalidated document bodies.
- Do not use PostgreSQL as a substitute for the Neo4j graph projection.

## Interfaces and contracts
- `documents`: immutable document identifier, server-generated storage name, validated format/MIME, size, digest, bytes, scan engine/signature metadata, creation time, and retention deadline.
- `jobs`: job and candidate identifiers, required Telegram ID, source/idempotency fields, current state/stage, attempts, scheduling, lease owner/expiry, safe error data, correlation IDs, and timestamps.
- `job_attempts` and `job_status_events`: append-only operational history separate from the current-state row.
- Versioned parsed snapshot tables represent Candidate, Role, Organization, Project, Skill, Language, Location, Certification, and their roadmap relationships; retain the validated structured JSON envelope for audit/replay alongside normalized rows.
- `graph_outbox`: one projection version per parsed snapshot with pending/leased/succeeded/failed state and retry metadata.

## Dependencies
- Depends on: `01-foundation-and-contracts.md`.
- Enables: secure acceptance, workers, status API, parsed persistence, and graph projection.

## Applicable skills
- `logging-best-practices`: durable job and safe operational-event fields.

## Implementation requirements
1. Introduce an ordered migration mechanism; do not extend the inline bootstrap SQL pattern found elsewhere in the repository.
2. Create the schema and tables with explicit primary keys, foreign keys, uniqueness constraints, check constraints, timestamps, and schema-qualified references.
3. Enforce idempotency uniqueness for the authenticated caller and source-message/idempotency identity.
4. Keep each accepted document immutable. A new upload creates a new document and parsed snapshot version rather than overwriting prior evidence.
5. Store only documents that passed size, extension, MIME, signature, and malware checks. Commit document and initial job atomically.
6. Model parsed data relationally, not only as JSONB. Preserve optional source-order/local identifiers so Role and Project IDs can be generated deterministically per candidate snapshot.
7. Represent roadmap relationship properties, including employment dates/current flag, skill proficiency/primary flags, language proficiency/native flag, and certification credential data.
8. Persist supplied Role and Project embeddings as nullable numeric arrays with model/dimension metadata. Do not create chunk records.
9. Claim jobs and outbox entries with transactional row locking, `SKIP LOCKED`, a lease expiry, and bounded batch size so multiple workers cannot process the same active lease.
10. On startup and periodically, make expired leases eligible for retry without erasing attempt history.
11. Commit parsed relational records and the graph outbox item in one PostgreSQL transaction; graph projection must never depend on an uncommitted snapshot.
12. Add indexes for ready-job polling, expired leases, status queries, Telegram candidate history, document digest, outbox polling, and retention cleanup.
13. Store safe error code and retryability separately from a length-bounded internal diagnostic. Do not store full third-party responses containing document data.
14. Define separate database roles for API acceptance/status reads, processing workers, graph projector, and migrations.
15. Add a retention deadline and legal-hold/deletion eligibility fields. Physical deletion must be a separately observable operation governed by configured policy.

## Configuration and compatibility
- Configure schema name, pool sizing, statement/lock timeouts, lease duration, retry schedule, maximum attempts, and retention duration.
- Size PostgreSQL storage for validated documents up to the configured upload limit and all retained parsed versions.
- Migrations must be forward-only, repeatable in fresh environments, and safe when application processes start concurrently.

## Observability and security
- Emit one migration completion event and one context-rich event per repository operation boundary, without per-row log noise.
- Metrics cover ready jobs, oldest ready age, active/expired leases, retries, terminal failures, outbox lag, retained bytes, and retention backlog.
- Encrypt transport, rely on managed at-rest encryption, restrict document/PII columns by role, and exclude them from routine database diagnostics and logs.
- Audit reads or exports of retained document bytes separately from operational telemetry.

## Verification
- Migration tests against empty and already-migrated databases.
- Constraint tests for idempotency, state values, referential integrity, one outbox record per projection version, and invalid lease data.
- Concurrency tests prove only one worker owns a live lease and expired work is reclaimable.
- Transaction tests prove parsed rows and outbox visibility are atomic.
- Authorization tests prove status/API roles cannot read raw PII or perform projection writes.

## Acceptance criteria
- [ ] Accepted jobs and validated documents survive process and host restarts.
- [ ] Parsed candidate data is available as versioned relational records.
- [ ] Status history and current status are queryable without reading PII.
- [ ] A committed parsed snapshot always has exactly one replayable graph projection record.
- [ ] All schema objects live under the dedicated PostgreSQL schema.

## Open questions
- Production must choose a concrete retention period and backup-deletion policy before enabling automated cleanup.
