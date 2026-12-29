# 04 — One trace per ingestion job

Status: ready-for-agent
Blocked by: 01, 03

Spec: `.scratch/pipeline-tracing/spec.md` · ADR: `docs/adr/0003-pipeline-traces-with-payloads-in-langfuse-cloud.md`

## What to build

Today the upload request and the background workers produce **separate,
unconnected** traces. Only `trace_id` is stored on the job, and workers don't
use it as a parent. Make one ingestion job one trace: the upload request, then
every worker attempt, then graph projection.

This issue is about **trace structure only**. Stage payloads come in issue 05.

### Persist the full trace context

- Add migration `migrations/candidate_ingestion/0002_*.sql`. It adds a nullable
  `traceparent` column to `candidate_ingestion.jobs`, sized for a W3C
  `traceparent` value. Migrations are applied automatically at startup
  (`src/job_matching/db/postgres.py`, `src/job_matching/core/runtime.py:60`).
- At acceptance (`src/job_matching/repositories/ingestion.py:118`), store the
  current span context as a W3C `traceparent`, alongside the existing
  `request_id` and `trace_id`. Keep `trace_id`; logs and status rely on it.
- Rows created before the migration have a null `traceparent`. Workers then
  start a fresh trace that carries `jobId` as metadata, and don't fail.

### Continue the trace in workers

- The ingestion worker's claim (`src/job_matching/repositories/processing.py:441`,
  which already joins `jobs`) also returns `traceparent`.
- Each attempt in `src/job_matching/workers.py` (around `:88-121`) opens an
  `ingestion.attempt` span whose parent is the stored context, with:
  - attempt number
  - worker role
  - outcome (succeeded, retry scheduled, terminal failure) and stable error code
- Retries become sibling `ingestion.attempt` spans under the same trace.
- The graph projector (`src/job_matching/workers.py:289`; claims via
  `claim_outbox`, and the outbox row has `job_id`) obtains the job's
  `traceparent` and opens a `graph.projection` span with that parent.
- Parent-based sampling (issue 01) means an unsampled upload produces no worker
  spans. A sampled upload produces them for every attempt.
- Every span in the trace carries `jobId` as trace metadata, plus
  `pipeline_version`.
- Existing spans `document.extract`, `llm.structured_parse`,
  `embedding.enrich_profile` and the projection span become children of the
  attempt or projection spans. Moving them onto the stage API can happen here or
  in issue 05, but the parent-child structure is this issue's job.

## Pointers

- Jobs table: `migrations/candidate_ingestion/0001_candidate_ingestion.sql:60-61`.
- Outbox table: same file, `:351`.
- Claim dataclass with `trace_id`: `src/job_matching/repositories/processing.py:52`.
- Worker wide events already log `traceId` (`src/job_matching/workers.py:96,274,331`).
  These must keep logging the same trace ID as the spans.

## Acceptance criteria

- [ ] Integration test against local Postgres: upload, then run the worker to
  completion, then run the projector. The in-memory exporter shows a single
  trace ID across the request span, the attempt spans and the projection span,
  with correct parent links.
- [ ] A forced retryable failure on attempt 1 followed by success gives two
  sibling `ingestion.attempt` spans with distinct outcomes in that one trace.
- [ ] A job row with a null `traceparent` is processed normally and gives a new
  trace that has `jobId` metadata.
- [ ] Wide events from the upload and the workers carry the same `traceId` as
  the spans.
- [ ] The migration applies cleanly on top of `0001` and is recorded in
  `schema_migrations`.

## Comments
