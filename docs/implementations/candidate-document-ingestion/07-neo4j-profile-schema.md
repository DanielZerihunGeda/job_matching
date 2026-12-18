# Establish the Neo4j candidate profile schema

## Objective
Turn the profile graph and ingestion identity rules into an enforceable Neo4j schema that supports idempotent candidate-subgraph projection.

## Source traceability
- Flowchart: `flowcharts/documents/profile_graph.mermaid` — all nodes, properties, relationship types, directions, and relationship properties.
- Roadmap: `flowcharts/documents/ingestion_workflow.mermaid` — exact and fuzzy identity branches and relationship merge completion.

## Scope
- Schema inspection, model assessment, constraints, indexes, types, naming, temporal representation, and projection metadata.
- Candidate identity anchored by required Telegram ID with an optional generated internal candidate ID.
- Nullable embeddings directly on Role and Project as explicitly requested.

## Non-goals
- Do not create Document or Chunk nodes, vector indexes, GraphRAG structures, or embedding-generation behavior.
- Do not model or migrate the graph implementation under `bot/`.
- Do not execute schema writes as part of this planning task.

## Interfaces and contracts
- Nodes: `Candidate`, `Role`, `Organization`, `Project`, `Skill`, `Language`, `Location`, and `Certification` with the properties declared in the profile graph plus normalized lookup and projection metadata required for safe ingestion.
- Relationships: `HAS_EXPERIENCE_IN`, `HAS_EXPERIENCE_AT`, `HAS_SKILL`, `USED_SKILL`, `HAS_PROJECT_EXP`, `SPEAKS`, `LOCATED_IN`, and `CERTIFIED_IN` with the direction and properties declared in the flowchart.
- Candidate lookup uses exact `telegramId`. Generated `candidateId` is a stable UUID and is also unique.
- Role and Project use exact generated or supplied IDs. Language supports exact ISO code. Location supports an exact normalized composite when complete.

## Dependencies
- Depends on: `01-foundation-and-contracts.md`.
- Enables: `08-entity-resolution-and-graph-projection.md`.
- Can proceed in parallel with PostgreSQL and parsing tasks after contracts are fixed.

## Applicable skills
- `neo4j-modeling-skill`: entity/relationship design, constraints, indexes, temporal types, and model assessment.
- `neo4j-cypher-skill`: Cypher 25 schema statements and schema-first validation.
- `logging-best-practices`: dependency health and safe schema-operation events.

## Implementation requirements
1. Before producing migrations, inspect the target database schema, constraints, indexes, Neo4j version, and APOC availability. A fresh empty database is an acceptable inspected state.
2. Document at least five candidate-profile and ingestion queries the model must support before finalizing indexes.
3. Keep flowchart labels, relationships, directions, and business property names authoritative; add normalized lookup and projection metadata only when clearly identified as implementation support.
4. Use Neo4j temporal values for dates and datetimes rather than untyped date strings. Derive candidate-role tenure and role-organization tenure from validated dates.
5. Add uniqueness constraints before any projection can run: Candidate Telegram ID, Candidate internal ID, Role ID, Project ID, and generated IDs for reusable entity types.
6. Add a uniqueness constraint for Language ISO code when present. Define deterministic IDs for name-only languages so nullable keys never reach `MERGE`.
7. Define the complete Location normalized composite identity and deterministic fallback ID for incomplete locations. Do not `MERGE` on nullable composite properties.
8. Add normalized lookup indexes needed to bound fuzzy candidate retrieval for Skill, Organization, Certification, Language, and Location.
9. Add property type and existence constraints where supported by the deployed edition. Document Community-compatible validation when a constraint type is unavailable.
10. Use semantic relationship types exactly as shown. Relationship identity is the already-bound endpoint pair; update properties without creating parallel duplicate edges for the same fact.
11. Store Role and Project embeddings only when supplied and validated, directly on those nodes. Store embedding model/dimension metadata needed to reject incompatible updates.
12. Add projection version and safe source snapshot metadata sufficient for idempotency and diagnosis without storing resume text or contact PII redundantly.
13. Make all DDL repeatable with `IF NOT EXISTS`, run it outside explicit transactions, and wait for required indexes to become `ONLINE` before enabling projection readiness.
14. Prefix top-level queries with `CYPHER 25` and stay within the confirmed server-version feature set.

## Configuration and compatibility
- Establish a minimum Neo4j server version compatible with Cypher 25 and Python driver v6.
- Configure the explicit Neo4j database; do not rely on home-database discovery.
- APOC may accelerate Levenshtein evaluation only if inspected and declared as a dependency; the graph contract must not silently require it.

## Observability and security
- Emit one schema migration/verification completion event containing version, database, counts, index readiness, outcome, and duration without credentials or data samples.
- Readiness reports required constraint/index availability and Neo4j connectivity.
- Metrics cover schema readiness and projection dependency latency; avoid labels derived from candidate data.
- Restrict schema changes to a migration role and graph writes to a projection role.

## Verification
- Validate schema statements with `EXPLAIN`/supported schema tooling against the confirmed version before deployment.
- Tests assert every `MERGE` target has a uniqueness strategy and no nullable key is used.
- Schema tests verify labels, relationship direction, property types, uniqueness, and required indexes.
- Model tests cover all flowchart relationships and optional properties.
- Verify no Document/Chunk node or legacy bot graph element is introduced.

## Acceptance criteria
- [ ] Every profile-graph node and relationship maps to an enforceable schema contract.
- [ ] Exact and fuzzy lookup paths have suitable constrained keys or indexes.
- [ ] Telegram ID is required, exact, and unique for Candidate reuse.
- [ ] Role/Project embeddings are allowed without any chunk model.
- [ ] Required indexes are online before projection becomes ready.

## Open questions
- Embedding generation and indexing remain deferred until provider, dimension, similarity, and query use cases are separately approved.
