# Parse and persist the validated candidate profile

## Objective
Transform trusted visible resume text into a complete validated profile payload, persist it as versioned PostgreSQL relational data, and enqueue graph projection without allowing invalid LLM output downstream.

## Source traceability
- Roadmap: `flowcharts/documents/parsing_workflow.mermaid` — nodes G–K and reject/retry branch X3.
- Flowchart: `flowcharts/documents/profile_graph.mermaid` — all node properties and relationship properties.
- Roadmap: `flowcharts/documents/ingestion_workflow.mermaid` — incoming candidate graph data and normalization boundary.

## Scope
- Pydantic schemas for the candidate profile graph payload.
- LLM structured-output request, bounded retry, normalization preparation, validation, and relational persistence.
- Transactional creation of the Neo4j projection outbox record.

## Non-goals
- Do not let the LLM resolve existing Neo4j entities or execute Cypher.
- Do not generate embeddings unless a later approved roadmap defines provider, model, dimensions, and failure policy.
- Do not expose parsed PII through the job-status endpoint.

## Interfaces and contracts
- Candidate: optional internal `candidateId`, required `telegramId`, full name, email, phone, headline, and summary.
- Related entities: Role, Organization, Project, Skill, Language, Location, and Certification with every property shown in the profile graph.
- Relationships preserve all roadmap properties, dates, optionality, and source-local references needed to connect endpoints deterministically.
- Output distinguishes omitted information from an explicit false/zero value and carries a versioned schema identifier.

## Dependencies
- Depends on: `02-postgres-ingestion-schema.md`, `04-durable-job-worker.md`, `05-document-extraction.md`.
- Enables: `08-entity-resolution-and-graph-projection.md`.

## Applicable skills
- `fastapi`: current Pydantic modeling and validation conventions used by the application foundation.
- `logging-best-practices`: safe LLM-stage event, dependency timing, and PII protection.

## Implementation requirements
1. Define regular Pydantic models with explicit field types, bounds, string normalization limits, temporal validation, collection limits, and no permissive unknown fields.
2. Require Telegram ID from trusted request metadata, never from LLM output. The LLM cannot change candidate identity.
3. Require Role and Project source-local identifiers or generate deterministic IDs from candidate/document context before persistence; never use fuzzy matching for these roadmap entities.
4. Validate relationship references against entities in the same payload and reject dangling or duplicate source-local references.
5. Validate dates and derived-field inputs while leaving `tenureYears` and organization tenure as deterministic downstream derivations rather than LLM facts.
6. Validate language ISO code shape when supplied, URLs, embedding numeric shape when supplied, and bounded text fields. Nullable embedding fields remain allowed.
7. Send only trusted text to the configured structured-output LLM contract and require schema-conformant output.
8. On invalid output, retry only the configured number of times with validation feedback stripped of PII. Distinguish provider/transient failure from schema exhaustion and permanent content rejection.
9. Normalize Unicode, whitespace, case-folded comparison fields, ISO codes, and empty values deterministically before relational persistence; preserve display values separately.
10. Persist the validated envelope and normalized relational snapshot in one transaction, mark the parse stage complete, and create exactly one graph outbox item.
11. Make parse persistence idempotent by job and schema version. A retry must reuse the committed snapshot and outbox rather than invoke the LLM again.
12. Store prompt/model/schema versions, token usage, and safe provider request identifiers for audit without persisting secrets or unredacted diagnostic responses.

## Configuration and compatibility
- Configure LLM provider endpoint, secret, model, request timeout, retry count, concurrency, maximum trusted-text length, schema version, and token budget.
- Treat prompt or schema changes as parsed-snapshot version changes; do not silently reinterpret an older stored result.
- Provider-specific code remains behind an internal port so the durable workflow and Pydantic contracts are provider-independent.

## Observability and security
- Emit one completion event for the parsing attempt with model identifier, schema version, token counts, retry count, outcome, validation-error categories, and duration.
- Count LLM starts/successes/rejections/failures/retries and Pydantic failure categories; trace provider latency.
- Raw text, prompts containing resume text, model output, names, contact details, organizations, and credential values are prohibited from logs and traces.
- Restrict parsed relational tables and artifacts as PII; audit privileged reads separately.

## Verification
- Schema tests cover every node and relationship property, optionality, invalid dates, dangling references, duplicate IDs, oversized collections/text, invalid ISO codes/URLs, and embedding shape.
- LLM adapter tests cover valid first response, invalid-then-valid retry, exhaustion, timeout, rate limit, malformed response, and provider outage.
- Transaction tests prove no partial relational snapshot or orphaned outbox item is visible.
- Idempotency tests prove a committed parse is reused after worker restart.
- Redaction tests inspect logs, traces, metrics labels, and persisted safe diagnostics.

## Acceptance criteria
- [ ] Only schema-valid structured data can reach graph projection.
- [ ] Every profile-graph field and relationship is represented in the parsed contract.
- [ ] Validated parsed data is stored relationally and versioned in PostgreSQL.
- [ ] Invalid LLM output follows the roadmap’s bounded reject/retry branch.
- [ ] Parse commit and graph-outbox creation are atomic.
