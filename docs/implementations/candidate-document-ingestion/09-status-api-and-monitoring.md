# Expose safe job status and operational monitoring

## Objective
Make every accepted ingestion measurable and supportable through a safe status endpoint, structured events, metrics, traces, health signals, and actionable failure classification.

## Source traceability
- Roadmap: `flowcharts/documents/document_uploading_workflow.mermaid` — acceptance and all rejection outcomes.
- Roadmap: `flowcharts/documents/parsing_workflow.mermaid` — discard, retry, rejection, and success outcomes.
- Roadmap: `flowcharts/documents/ingestion_workflow.mermaid` — graph completion boundary.

## Scope
- Authenticated job-status endpoint.
- Shared JSON logging, metrics, distributed traces, dependency health/readiness, and operational alert definitions.
- Status history backed by the dedicated PostgreSQL schema.

## Non-goals
- Do not expose raw documents, extracted text, parsed profiles, prompts, graph entities, or internal exception strings.
- Do not create an administrative retry/cancel/delete endpoint in this roadmap.
- Do not depend on the logging implementation under `bot/`.

## Interfaces and contracts
- `GET /api/v1/candidate-ingestions/{jobId}` returns job ID, current state/stage, accepted/started/updated/completed timestamps, attempt count, retryable flag, next retry time when relevant, and stable error code.
- Unknown and unauthorized job access follow the service-auth policy without leaking existence across callers.
- Liveness reports process operation only; readiness is role-specific and reports safe dependency categories.

## Dependencies
- Depends on: `01-foundation-and-contracts.md`, `02-postgres-ingestion-schema.md`, `03-secure-upload-api.md`, `04-durable-job-worker.md`.
- Receives final stage/error taxonomy from tasks 5–8.
- Enables: operational acceptance and end-to-end verification.

## Applicable skills
- `fastapi`: authenticated read endpoint, response filtering, dependency health, and schemas.
- `logging-best-practices`: canonical wide events, single logger, consistent JSON, and correlation.

## Implementation requirements
1. Add the status route to the versioned ingestion router and require the same service identity boundary as submission.
2. Read only the safe PostgreSQL job projection. Do not join retained document or parsed PII tables for this endpoint.
3. Define stable response enums independently from internal table/exception representation and keep backward-compatible values within API v1.
4. Return terminal success only after graph outbox success; a parsed but unprojected job remains in a graph-pending/graphing state.
5. Configure one process-wide JSON logger and middleware that emits one completion event per request/service hop.
6. Let handlers/workers enrich the current event with safe business and stage context instead of emitting scattered unstructured messages.
7. Include request/trace/job IDs, safe resource correlation, method/path or worker role, stage, outcome, stable error, status, retry count, duration, environment, region/instance when applicable, service version, and commit ID.
8. Define counters for starts, acceptance, rejection categories, stage successes/failures/retries, terminal outcomes, and dependency errors.
9. Define histograms for request, scan, extraction, LLM, PostgreSQL, Neo4j, and end-to-end latency; gauges for queue depth, oldest job age, active leases, expired leases, and outbox lag.
10. Propagate trace context from upload into PostgreSQL and all durable attempts. Trace significant external calls without recording request/response bodies or Cypher parameters. _Superseded in part by `docs/adr/0003-pipeline-traces-with-payloads-in-langfuse-cloud.md`: with `OBSERVABILITY_CAPTURE_PAYLOADS` on, traces carry masked, truncated stage payloads._
11. Define safe health/readiness checks for PostgreSQL, ClamAV, LLM reachability policy, and Neo4j/schema readiness, with bounded timeouts.
12. Define actionable alerts for sustained rejection anomalies, malware detection, queue age/depth, retry spikes, terminal failures, expired leases, LLM/Neo4j outages, and outbox lag.
13. Keep malware/audit events separate when access or retention differs from operational telemetry.

## Configuration and compatibility
- Configure logger destination/format, metric namespace, trace exporter and sampling, deployment metadata, health timeouts, and alert thresholds.
- Console output must be structured JSON suitable for container collection; production monitoring must not depend on local rotating files.
- Metrics labels must be bounded enums and must never contain job IDs, Telegram IDs, filenames, candidate values, or exception messages.

## Observability and security
- This task implements the shared observability contract in full for every task.
- Apply allowlist-based event serialization and tests so adding a Pydantic/domain object cannot accidentally serialize PII.
- Status access is authenticated and audited; status values remain safe for the future Telegram bot to translate into user messages.

## Verification
- API tests cover queued, active, retry-scheduled, succeeded, terminal-failed, unknown, and unauthorized status results.
- Event-schema tests cover required fields, one-event-per-boundary behavior, correlation, deployment context, and redaction.
- Metric tests verify updates for every success/failure/retry branch and prohibit high-cardinality labels.
- Trace tests prove propagation across acceptance, worker claim, LLM, outbox, and Neo4j stages.
- Health tests simulate each dependency failure and verify liveness/readiness separation.
- Alert-rule tests or recorded queries demonstrate that failures are filterable by endpoint, stage, outcome, and deployment.

## Acceptance criteria
- [ ] The future Telegram bot can poll a safe stable status contract.
- [ ] Every request and durable attempt is correlated and queryable without exposing PII.
- [ ] Queue health, retries, stage latency, and external dependencies are measurable.
- [ ] Operational and security/audit telemetry are separated appropriately.
