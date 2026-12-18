# Establish candidate-ingestion boundaries and contracts

## Objective
Define the greenfield candidate-document ingestion subsystem, its public and internal boundaries, durable state machine, identity rules, and security contract before implementation begins.

## Source traceability
- Roadmap: `flowcharts/documents/document_uploading_workflow.mermaid` — complete upload decision tree.
- Roadmap: `flowcharts/documents/parsing_workflow.mermaid` — extraction, trust, LLM, and validation stages.
- Roadmap: `flowcharts/documents/ingestion_workflow.mermaid` — normalization, entity resolution, and graph completion.
- Flowchart: `flowcharts/documents/profile_graph.mermaid` — candidate profile graph contract.

## Scope
- Define one authenticated submission endpoint, one status endpoint, PostgreSQL-backed workers, and a Neo4j graph projector.
- Establish PostgreSQL as the durable system of record and Neo4j as a replayable projection.
- Define Telegram ID, document, job, trace, and optional internal candidate identifiers.
- Define stable states, stages, outcomes, and error codes shared by the API, workers, PostgreSQL, and telemetry.

## Non-goals
- Do not inspect, reuse, migrate, modify, or retire anything under `bot/`.
- Do not build candidate search, job matching, document download, parsed-profile retrieval, or administration endpoints.
- Do not define chunk nodes, GraphRAG, embedding generation, or vector search.

## Interfaces and contracts
- `POST /api/v1/candidate-ingestions` accepts an authenticated multipart request containing one `PDF` or `DOCX`, required `telegramId`, required source message identifier, and required idempotency key.
- A successful submission returns HTTP `202` with `jobId`, `status`, and a relative status URL only after upload security validation and durable PostgreSQL commit.
- `GET /api/v1/candidate-ingestions/{jobId}` returns safe job state, stage, timestamps, attempt count, retryability, and stable error code without returning document or parsed PII.
- The future Telegram bot is an external caller. Telegram ID identifies the candidate; it is never treated as authentication.
- Use a rotatable service credential through a FastAPI dependency. Keep the mechanism replaceable by stronger workload identity without changing endpoint schemas.
- Required state sequence: `QUEUED → EXTRACTING → PARSING → PERSISTING → GRAPH_PENDING → GRAPHING → SUCCEEDED`, with explicit retryable and terminal failure transitions.

## Dependencies
- Depends on: approved roadmap interpretation and user decisions.
- Enables: every later task.

## Applicable skills
- `fastapi`: router, dependency, upload, response-model, and lifecycle boundaries.
- `logging-best-practices`: shared wide-event and correlation contract.

## Implementation requirements
1. Extend the `src/job_matching` application as the implementation foundation while keeping `bot/` out of scope.
2. Define versioned Pydantic request metadata, accepted response, status response, and stable error schema; do not expose internal exceptions.
3. Require an `Idempotency-Key` and define uniqueness by caller plus source message so Telegram redelivery returns the original job instead of creating another document or graph projection.
4. Require `telegramId` as a signed 64-bit integer. Generate a UUID `candidateId` internally for cross-store references, while candidate reuse in Neo4j is always anchored by exact Telegram ID.
5. Define stage ownership: the request owns streamed validation and durable acceptance; extraction and LLM workers own parsed persistence; the projector owns Neo4j writes.
6. Define timeout, cancellation, retry, lease, and terminal-failure semantics. Client disconnect after durable commit must not cancel the job.
7. Require all configuration through validated settings: upload limits, service credential, PostgreSQL pool and schema, worker leases, retry policy, ClamAV socket, LLM limits, Neo4j database and timeouts, deployment metadata, and retention policy.
8. Define readiness as the ability of the process to serve its role: API requires PostgreSQL and ClamAV; workers require PostgreSQL plus their stage dependencies; projector requires PostgreSQL and Neo4j.
9. Record the architecture decision that PostgreSQL and Neo4j cannot share an atomic transaction; use a transactional outbox and idempotent projection instead.

## Configuration and compatibility
- Use the repository dependency manager and Python requirement. Correct dependencies to support PyMuPDF and the Neo4j Python driver v6; do not use the deprecated `neo4j-driver` package name or legacy `fitz` import.
- Keep HTTP and persistence contracts independent of any current `parser/` deployment. Reuse requires a later implementation decision and cannot weaken the roadmap.
- Production and staging require certificate-verified Neo4j transport and secrets outside source control.

## Observability and security
- Define one JSON wide event per request per service hop and one completion event per durable job attempt.
- Standard fields include `requestId`, `traceId`, `jobId`, safe `candidateId`, stage, state, outcome, error code, duration, retry count, environment, service version, and commit identifier.
- Never log Telegram ID directly; log a stable keyed pseudonymous identifier when candidate correlation is needed.
- Never log filenames beyond a sanitized safe value, document bytes, extracted text, parsed PII, prompts containing PII, service credentials, or database credentials.
- Define counters, stage latency, dependency latency, queue depth, oldest-job age, retries, lease recovery, and trace propagation.

## Verification
- Contract tests for authentication, multipart metadata, `202`, status responses, idempotent replay, stable error envelopes, and redaction.
- State-machine tests reject illegal and backward transitions.
- Architecture test or dependency rule prevents imports from `bot/`.
- Readiness tests distinguish dependency failure from liveness.

## Acceptance criteria
- [ ] Endpoint, identity, state, error, idempotency, and ownership contracts are documented and testable.
- [ ] PostgreSQL authority and transactional-outbox projection are explicit.
- [ ] No task depends on or changes `bot/`.
- [ ] Shared observability and PII rules are defined for all downstream tasks.

## Open questions
- The exact retention duration is not specified; it must be a required deployment setting before production rather than an implicit forever-retention default.
