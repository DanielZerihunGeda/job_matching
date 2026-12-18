# Validate the complete candidate-ingestion roadmap

## Objective
Prove that every meaningful flowchart branch and cross-service failure produces the intended durable PostgreSQL state, safe API result, and idempotent Neo4j candidate graph.

## Source traceability
- Roadmap: all nodes and branches in `flowcharts/documents/document_uploading_workflow.mermaid`.
- Roadmap: all nodes and branches in `flowcharts/documents/parsing_workflow.mermaid`.
- Roadmap: all nodes and branches in `flowcharts/documents/ingestion_workflow.mermaid`.
- Flowchart: all nodes, properties, and relationships in `flowcharts/documents/profile_graph.mermaid`.

## Scope
- Automated unit, contract, integration, security, recovery, concurrency, and end-to-end tests.
- Traceability matrix from every roadmap branch to a test and task.
- Production-readiness validation for PostgreSQL, ClamAV, LLM, and Neo4j dependencies.

## Non-goals
- Do not test or modify anything under `bot/`.
- Do not implement candidate search, vector retrieval, GraphRAG, document download, or administrative APIs.
- Do not execute destructive production tests.

## Interfaces and contracts
- Exercise the submission and status endpoints as an external authenticated Telegram-bot service would.
- Exercise parsing workers and graph projector through durable PostgreSQL records, never process-local shortcuts.
- Validate the graph only through schema-aware read queries projecting named scalar properties.

## Dependencies
- Depends on: tasks 1–9.
- Enables: release approval for the candidate-document ingestion subsystem.

## Applicable skills
- `fastapi`: endpoint and dependency override testing.
- `pymupdf`: representative extraction verification.
- `neo4j-modeling-skill`: graph-shape and constraint validation.
- `neo4j-cypher-skill`: safe validation reads and plan checks.
- `neo4j-driver-python-skill`: lifecycle, transaction, and retry verification.
- `logging-best-practices`: event, metric, trace, and redaction acceptance.

## Implementation requirements
1. Create a roadmap traceability matrix mapping each upload decision/rejection, parsing discard/retry branch, entity-resolution branch, and graph relationship to at least one automated test.
2. Build sanitized PDF/DOCX fixtures with synthetic data only. Include clean, malware-test-signature, oversized, MIME/signature mismatch, hidden/out-of-area text, invalid/empty, and valid complete-profile cases.
3. Run contract tests for service authentication, idempotent duplicate Telegram delivery, `202`, status polling, stable errors, and response PII filtering.
4. Run restart tests after acceptance, extraction persistence, LLM completion, parsed transaction, outbox creation, Neo4j ambiguous commit, and before PostgreSQL outbox acknowledgement.
5. Run concurrency tests with multiple API processes, parsing workers, and projectors contending for duplicate submissions and eligible leases.
6. Verify bounded retry and terminal behavior for ClamAV unavailable, PostgreSQL unavailable, LLM timeout/rate limit/invalid output, Neo4j transient/constraint/timeout failures, and exhausted attempts.
7. Verify relational persistence includes retained validated bytes, immutable document metadata, full parsed graph fields, relationship rows, status/attempt history, and one outbox item per snapshot.
8. Validate graph constraints and then assert one exact Telegram-identified Candidate, correct exact/fuzzy reuse, all node properties, all relationship directions/properties, and no duplicates after replay.
9. Test Levenshtein branches below, equal to, and above `0.75`, plus deterministic ties and incomplete location values.
10. Confirm additive reingestion preserves prior merged relationships and creates a new PostgreSQL snapshot without duplicating the same projected facts.
11. Verify Role/Project embedding properties can be absent or validly supplied and that no Document/Chunk nodes or vector indexes are introduced.
12. Run query `EXPLAIN` checks and reject avoidable all-node scans, Cartesian products, unconstrained merges, or missing required online indexes.
13. Verify wide events, metrics, traces, audit events, alerts, health/readiness, and redaction for every success/failure stage.
14. Produce a release checklist covering migrations, secrets, socket mount, resource limits, backup/restore, retention configuration, worker capacity, dependency timeouts, and rollback of application deployment without rolling back committed data.
15. Confirm repository changes for implementation remain outside `bot/`; planning and this validation task do not authorize application implementation.

## Configuration and compatibility
- Test against the supported PostgreSQL, ClamAV, PyMuPDF, Python, Neo4j server, and Neo4j driver versions declared by task 1.
- Separate fast deterministic tests from dependency-backed integration suites while keeping both runnable in CI.
- Never use production documents, credentials, Telegram IDs, or graph data in tests.

## Observability and security
- Assert one completion event per request/service hop and per durable attempt, including required correlation and deployment fields.
- Assert metrics update exactly once for claimed outcomes and never contain high-cardinality or PII labels.
- Scan test output, captured logs, spans, snapshots, and failure reports for synthetic secret/PII sentinels.
- Verify document and parsed-table access controls and separate audit events for privileged retained-document access.

## Verification
- The implementation requirements above constitute the release verification suite.
- Produce machine-readable test results and a human-readable traceability report identifying any deferred scenario and owner.
- A failed mandatory branch, redaction check, restart test, or schema assertion blocks release.

## Acceptance criteria
- [ ] Every roadmap requirement and meaningful branch maps to a passing test or explicit non-goal.
- [ ] Dependencies are exercised under success, failure, timeout, retry, and restart conditions.
- [ ] PostgreSQL remains authoritative and Neo4j projection is complete, atomic, and replay-safe.
- [ ] No PII or document content appears in operational telemetry or test artifacts.
- [ ] The complete system works without importing, changing, or relying on `bot/`.

## Open questions
- Load targets and retention/backup durations require production capacity and policy inputs before the final release gate can be signed off.
