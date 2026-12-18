# Implement restart-safe processing workers

## Objective
Process accepted candidate-ingestion jobs asynchronously with PostgreSQL leases, bounded retries, restart recovery, and explicit stage ownership.

## Source traceability
- Roadmap: `flowcharts/documents/parsing_workflow.mermaid` — extraction through final parsed fields.
- Roadmap: `flowcharts/documents/ingestion_workflow.mermaid` — normalized graph data through ingestion completion.

## Scope
- Worker process lifecycle, job polling, claiming, lease renewal, retries, recovery, and stage transitions.
- Separate parsing and graph-projection worker roles over the same durable PostgreSQL contract.
- Graceful shutdown and dependency readiness.

## Non-goals
- Do not use FastAPI `BackgroundTasks` or an in-memory queue as the durability mechanism.
- Do not hold a PostgreSQL transaction open during extraction, LLM, or Neo4j network calls.
- Do not integrate with the current implementation under `bot/`.

## Interfaces and contracts
- A worker claims a bounded batch of eligible jobs or outbox records, commits the lease, performs work, then records the result with an ownership/version check.
- Lease fields include owner, expiry, heartbeat time, and attempt/version information sufficient to reject stale completions.
- Retry classification is stable and stage-specific; malformed or unsafe content is terminal, while configured dependency failures are retryable.

## Dependencies
- Depends on: `01-foundation-and-contracts.md`, `02-postgres-ingestion-schema.md`.
- Enables: document extraction, LLM parsing, graph projection, and restart-safe monitoring.

## Applicable skills
- `logging-best-practices`: one completion event per durable attempt and correlation propagation.

## Implementation requirements
1. Provide independently runnable parsing-worker and graph-projector roles using shared lifecycle/configuration foundations.
2. Poll PostgreSQL with row locks and `SKIP LOCKED`, acquire a time-bounded lease, and commit before external processing begins.
3. Heartbeat only while useful work is active. Extend a lease conditionally on current owner/version so an expired prior worker cannot reclaim ownership.
4. Complete or reschedule work only when the caller still owns the lease. A late stale completion must be ignored and recorded safely.
5. Recover queued, scheduled-retry, and expired-lease jobs after restart without manual intervention.
6. Apply bounded exponential backoff with jitter and stage-specific maximum attempts. Persist next-available time rather than sleeping inside a worker.
7. Classify extraction validation, Pydantic validation exhaustion, permanent LLM rejection, authentication/configuration, dependency timeout, PostgreSQL, and Neo4j errors into stable retryable or terminal categories.
8. Make each stage idempotent: reuse a completed extraction/parsed snapshot, avoid duplicate outbox creation, and allow repeated graph projection.
9. Support graceful shutdown by stopping new claims, allowing a bounded drain period, and releasing or expiring unfinished leases safely.
10. Bound concurrency separately for CPU/blocking extraction, LLM requests, and Neo4j writes; never block the event loop with PyMuPDF, DOCX, or synchronous scan work.
11. Preserve `requestId`, `traceId`, `jobId`, safe candidate correlation, and attempt context across all stages.
12. Define liveness independent of dependencies and readiness based on the dependencies required by the configured worker role.

## Configuration and compatibility
- Configure role, poll interval, batch size, concurrency, lease duration, heartbeat interval, shutdown grace period, stage timeout, retry schedule, and maximum attempts.
- Validate that lease duration exceeds heartbeat interval and that stage timeout/retry settings cannot cause immediate lease theft.
- Use one application-scoped PostgreSQL pool and one application-scoped async Neo4j driver per process where applicable.

## Observability and security
- Emit one wide completion event per durable attempt with claimed age, stage, lease duration, outcome, stable error code, retry decision, attempt number, and duration.
- Metrics include claims, successes, retries, terminal failures, lease conflicts, expired recoveries, queue depth, oldest age, active work, and stage duration.
- Trace extraction, LLM, PostgreSQL, and Neo4j dependency boundaries while propagating stored correlation context.
- Never place retained bytes, extracted text, parsed fields, prompts, or third-party response bodies in job logs.

## Verification
- Concurrency tests prove one live owner per item and safe multi-worker behavior.
- Crash/restart tests at every stage prove recovery and idempotency.
- Lease-expiry race tests prove stale workers cannot overwrite newer results.
- Retry tests cover backoff, maximum attempts, terminal errors, and dependency recovery.
- Shutdown tests prove no newly claimed work after drain starts and no silently abandoned job.
- Structured-event, metrics, trace, and redaction tests cover successful and failed attempts.

## Acceptance criteria
- [ ] Accepted jobs continue automatically after API or worker restart.
- [ ] No process-local queue is required for durability.
- [ ] Duplicate or stale attempts cannot create duplicate parsed snapshots or projections.
- [ ] Every durable attempt has queryable status and telemetry.
