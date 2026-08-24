# Build the secure asynchronous upload API

## Objective
Accept candidate resumes from an authenticated future Telegram-bot integration, enforce every upload-roadmap security branch, persist only validated documents, and return a durable asynchronous job reference.

## Source traceability
- Roadmap: `flowcharts/documents/document_uploading_workflow.mermaid` — nodes A–J and rejection branches R1–R5.

## Scope
- Authenticated multipart upload and metadata validation.
- Streamed size enforcement, safe filename handling, format checks, ClamAV scanning, durable acceptance, and idempotent replay.
- Temporary-file lifecycle and safe rejection responses.

## Non-goals
- Do not extract document text, call the LLM, or write Neo4j in the request.
- Do not expose a candidate-facing authentication flow.
- Do not import or call anything under `bot/`.

## Interfaces and contracts
- `POST /api/v1/candidate-ingestions` as defined in task 1.
- Accepted formats are PDF and DOCX. Both declared and streamed byte counts must be at or below the configured limit.
- Rejections map to stable client-safe codes for too large, unsupported extension, invalid MIME, signature mismatch, malware, malformed metadata, authentication, dependency unavailable, and persistence failure.
- Duplicate valid submissions return the existing job contract and do not rescan or duplicate persisted bytes when the idempotency record is already committed.

## Dependencies
- Depends on: `01-foundation-and-contracts.md`, `02-postgres-ingestion-schema.md`.
- Enables: `04-durable-job-worker.md` and status polling.

## Applicable skills
- `fastapi`: streaming upload, dependencies, response schemas, and blocking-call isolation.
- `logging-best-practices`: request completion event, dependency spans, and redaction.

## Implementation requirements
1. Add an ingestion router under the existing `/api/v1` composition and enforce service authentication through a reusable dependency.
2. Reject an unacceptable declared size before reading the body and stop streaming once the actual limit is exceeded; never buffer an unbounded upload in memory.
3. Strip client paths and retain only a sanitized display filename plus a server-generated identifier. Never derive a storage path from client input.
4. Normalize and allowlist `.pdf` and `.docx`; reject missing, double, deceptive, or unsupported terminal extensions according to one documented policy.
5. Validate the declared MIME against the allowlist and identify actual format from magic bytes/container structure. Require extension, MIME, and signature to agree.
6. Write the bounded stream to a server-controlled temporary file with restrictive permissions for signature checks and scanning.
7. Scan through a configured local ClamAV Unix socket with explicit connect/read timeouts. Fail closed when scan status is unknown or the dependency is unavailable.
8. On malware detection, delete the temporary file, persist no document bytes, emit the safe security outcome, and return the stable rejection response.
9. On clean scan, persist document bytes, digest, scan metadata, request metadata, and the initial queued job in one PostgreSQL transaction.
10. Delete temporary files on every success, rejection, exception, timeout, and cancellation path. Verify deletion without logging local paths containing sensitive identifiers.
11. Return `202` only after the PostgreSQL commit. A database failure must not claim acceptance.
12. Propagate or create request and trace IDs and persist them on the job for worker continuation.

## Configuration and compatibility
- Add upload limit, accepted MIME values, temporary directory, ClamAV socket and timeout, service credential, and API timeout settings.
- Deployment must mount only the ClamAV Unix socket, not a broad host directory, and must provide a writable bounded temporary filesystem.
- Readiness must fail when required ClamAV scanning cannot be performed.

## Observability and security
- Emit one request completion event with safe format, byte count, scan outcome, job ID when accepted, rejection/error code, duration, and dependency timings.
- Count acceptance and every rejection category; time streaming, signature validation, scan, and PostgreSQL commit.
- Do not log multipart bodies, document digests usable as external identifiers, raw filenames, Telegram ID, document text, or scanner payload excerpts.
- Treat malware outcomes as security telemetry with separate access/retention controls.

## Verification
- Contract tests for authentication, required metadata, accepted response, status URL, and idempotency.
- Boundary tests for declared and streamed sizes, including missing or false declarations.
- Matrix tests for extension, MIME, PDF/DOCX signatures, corrupt ZIP containers, deceptive double extensions, and mismatches.
- ClamAV tests for clean, malware, timeout, socket unavailable, and malformed daemon response.
- Tests prove no rejected bytes enter PostgreSQL and every temporary file is deleted.
- Trace and structured-event tests verify correlation and PII redaction.

## Acceptance criteria
- [ ] Every upload-roadmap decision and R1–R5 rejection is implemented and tested.
- [ ] Only a clean, format-consistent, bounded document can produce a durable queued job.
- [ ] The endpoint returns promptly without performing extraction, LLM, or graph work.
- [ ] Duplicate delivery cannot create duplicate jobs or retained documents.
