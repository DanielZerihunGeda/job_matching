# Candidate ingestion graph contract

The schema and indexes support these rollout queries without using `Document`,
`Chunk`, vector indexes, or legacy graph elements:

1. Find one candidate profile exactly by required `telegramId`.
2. Traverse a candidate's roles and organizations, including employment dates and derived tenure.
3. Traverse candidate, role, and project skill evidence with proficiency/primary flags.
4. Retrieve projects, languages, current location, and certifications for one candidate.
5. Bound reusable Skill, Organization, Certification, name-only Language, and incomplete Location candidates by `lookupBucket` before deterministic Levenshtein scoring.
6. Reconcile whether a specific PostgreSQL snapshot/projection version has reached a candidate.

Neo4j Community enforces uniqueness and lookup indexes. Property existence/type
validation remains in the strict Pydantic contract and parameter builder because
Community does not provide all Enterprise constraint forms. Required indexes must
be `ONLINE` before the projector reports ready.
