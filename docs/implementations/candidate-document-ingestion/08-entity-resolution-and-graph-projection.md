# Resolve entities and project the candidate graph

## Objective
Normalize a committed PostgreSQL candidate snapshot, resolve reusable graph entities exactly or with the roadmap’s Levenshtein rule, and merge the complete Neo4j subgraph in one retry-safe managed transaction.

## Source traceability
- Roadmap: `flowcharts/documents/ingestion_workflow.mermaid` — nodes A–E; Candidate, Skill, Organization, Certification, Language, Location, Role, Project, and relationship branches.
- Flowchart: `flowcharts/documents/profile_graph.mermaid` — projection shape and properties.

## Scope
- Deterministic normalization and entity-resolution policies.
- Exact and fuzzy matching with threshold `0.75`.
- Parameterized Cypher 25 projection, transactional consistency, outbox completion, and retry behavior.

## Non-goals
- Do not call the LLM for graph entity resolution.
- Do not delete relationships absent from a later snapshot; the roadmap specifies additive `MERGE` behavior.
- Do not write or migrate the graph implementation under `bot/`.

## Interfaces and contracts
- Input is one committed, versioned PostgreSQL parsed snapshot and its graph-outbox record.
- Output is a complete Candidate-centered graph projection plus outbox success, or a retryable/terminal safe failure.
- Exact rules: Candidate `telegramId`; Role `roleId`; Project `projectId`; Language `isoCode` when present; complete Location `(city, region, countryCode)` after normalization.
- Fuzzy rules with best score `>= 0.75`: Skill name, Organization name, Certification name+issuer, Language name without ISO code, and incomplete normalized Location values.

## Dependencies
- Depends on: `02-postgres-ingestion-schema.md`, `06-structured-resume-parsing.md`, `07-neo4j-profile-schema.md`.
- Enables: end-to-end completion and status reporting.

## Applicable skills
- `neo4j-cypher-skill`: parameterized Cypher 25, constrained `MERGE`, schema-first validation, and plan checks.
- `neo4j-driver-python-skill`: one async driver, managed transaction, retry-safe callback, explicit database, and error classification.
- `neo4j-modeling-skill`: identity, relationship, and temporal modeling correctness.
- `logging-best-practices`: graph-attempt wide event and safe dependency telemetry.

## Implementation requirements
1. Read the parsed snapshot from PostgreSQL and convert Pydantic/domain values to plain parameter dictionaries before driver calls.
2. Normalize Unicode, whitespace, case, punctuation policy, ISO codes, URLs, and composite values through one versioned deterministic normalizer shared with parsed persistence.
3. Resolve Candidate by exact required Telegram ID. On create, assign the stored internal candidate ID; on reuse, reject any conflicting internal identity rather than creating a duplicate.
4. Resolve Role and Project by exact IDs only. Never fuzzy-match them.
5. For Language with ISO code and complete Location composites, execute exact lookup first and create when absent according to the diagram.
6. For every fuzzy type, generate a bounded indexed candidate set, calculate the documented Levenshtein similarity consistently, choose the single highest score, reuse at `>= 0.75`, and create below threshold.
7. Define deterministic tie-breaking for equal fuzzy scores using normalized value then stable entity ID. Persist resolution method, selected score, normalizer version, and threshold in safe projection metadata.
8. For Certification similarity, score the normalized name+issuer pair as one documented composite. For incomplete Location, compare only the available normalized fields without treating missing values as matches.
9. Generate constrained IDs for newly created reusable entities before `MERGE`; never merge a node on an unconstrained fuzzy property or null.
10. Bind both relationship endpoints before `MERGE` and project every relationship/property in the profile graph, including optional flags and certification credential fields.
11. Derive tenure values deterministically from dates during projection or query; do not trust LLM-supplied derived duration.
12. Perform candidate, related-node, and relationship writes in one async managed write transaction. Consume all results inside the callback and keep the callback free of PostgreSQL, HTTP, logging side effects, or other non-idempotent operations.
13. Pass all data through Cypher parameters, use static labels/types, specify the database, and project scalar result counters rather than returning raw nodes.
14. Add projection version checks so replay of the same snapshot is a no-op/update, never a duplicate subgraph.
15. Mark the PostgreSQL outbox item succeeded only after Neo4j confirms commit. If commit outcome is ambiguous, retry the idempotent projection and reconcile by projection version.
16. Classify constraint conflicts before generic Neo4j errors and map service unavailable/transient/timeout/data-contract failures to stable outbox outcomes.
17. `EXPLAIN` the read and write shapes before rollout, verify constrained/indexed anchors, and reject plans containing avoidable all-node scans or Cartesian products.

## Configuration and compatibility
- Configure fuzzy threshold as the roadmap-fixed value `0.75`; changes require a versioned policy and re-projection decision.
- Configure candidate-set bounds, transaction timeout, retry budget, driver pool, explicit database, normalizer version, and projection schema version.
- If APOC is used for Levenshtein, make its availability a readiness requirement. Otherwise calculate scores in bounded application logic with identical tests.

## Observability and security
- Emit one graph-projection completion event with job/outbox/snapshot identifiers, created/reused counts per safe entity type, fuzzy decision counts and score bands, outcome, error code, retries, and duration.
- Do not log entity display values, Telegram ID, contact data, certification credentials, locations, relationship evidence, or Cypher parameters containing PII.
- Metrics cover projection starts/successes/failures/retries, entity reuse/create counts, fuzzy threshold decisions, constraint conflicts, Neo4j latency, and outbox lag.
- Trace the Neo4j transaction and propagate stored request/trace context without placing query parameters into spans.

## Verification
- Unit tests cover normalization, exact resolution, every fuzzy branch, threshold values immediately below/equal/above `0.75`, ties, missing values, and composite scoring.
- Integration tests run the parameterized projection twice and assert one candidate subgraph with updated properties and no duplicate relationships.
- Transaction tests inject failure between entity groups and prove Neo4j contains no partial subgraph.
- Retry tests cover transient failure, ambiguous commit, constraint races, and replay after PostgreSQL/Neo4j restart.
- Plan checks verify indexed anchors and absence of avoidable all-node scans/Cartesian products.
- Graph assertions cover every node, direction, relationship property, and derived temporal value in the flowcharts.

## Acceptance criteria
- [ ] Every branch in the ingestion workflow has a deterministic tested outcome.
- [ ] All graph writes are parameterized, constrained, transactionally atomic, and replay-safe.
- [ ] A job is successful only after its PostgreSQL snapshot has a confirmed Neo4j projection.
- [ ] Additive reingestion does not silently remove prior relationships.
- [ ] No PII is emitted in graph telemetry.
