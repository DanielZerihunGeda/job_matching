# ADR 0004: Candidate graph identity, merge-or-create rules, and a definition-led parser

Status: accepted

Supersedes in part: `docs/implementations/candidate-document-ingestion/08-entity-resolution-and-graph-projection.md`
(threshold `0.75`; exact `roleId`/`projectId` identity; Location matched on
`(city, region, countryCode)`; Organization reused only with a matching website).
Also supersedes the relationship-table shape of the LLM output contract in
`06-structured-resume-parsing.md`.

Consistent with ADR 0001: PostgreSQL stays authoritative, and Neo4j stays an
additive projection that can be rebuilt by replaying snapshots in order.

## Context

Tracing showed two classes of failure.

1. **The graph duplicates and collapses entities.**
   - Organizations are reused only when the name *and* the website match exactly,
     so "Upwork" from ten CVs becomes ten nodes.
   - Role and Project ids include the `document_id`, so every new CV from the
     same Candidate adds a second copy of the same job.
   - Any city missing from the alias catalog falls back to the country key, so
     different cities collapse into one Location node.
   - A certification's id ignores its issuer.
2. **The parser rejects good CVs.**
   - The LLM output is a flat set of entity arrays plus nine link tables joined
     by `local_id`. Much of the prompt is spent forcing that bookkeeping, with
     negative instructions and counts hardcoded from one sample CV.
   - Entity meaning is left to context. The LLM copied CV section headings into
     skill categories and emitted "Remote, UTC+3" as a Location.
   - One invalid item rejects the whole CV after three identical attempts,
     because temperature is 0 and a retry only receives error category names.

## Decision

### Graph shape

```
(Candidate)-[:HAS_EXPERIENCE_IN {from, to, isCurrent, engagementType, seniority, tenureYears}]->(Role)-[:AT]->(Organization)
(Candidate)-[:HAS_PROJECT]->(Project)      (Role)-[:HAS_PROJECT]->(Project)
(Candidate)-[:HAS_SKILL {evidence}]->(Skill)
(Candidate)-[:LOCATED_IN]->(Location)
```

- An **Experience Period** is one `HAS_EXPERIENCE_IN` edge: one continuous
  stretch in one Role. Someone who left a role and came back gets a second edge
  to the same Role node, not a second node.
- `AT` replaces `HAS_EXPERIENCE_AT` and carries no properties.
- Seniority and engagement type live on the Experience Period. A promotion
  ("ML Engineer" → "Senior ML Engineer" at the same Organization) is one Role
  with two periods.

### Merge or create, never replace

Every new CV either merges into an existing node or creates a new one. Nothing
is pruned, detached or replaced. When a node merges, the newest CV's description
and embedding win, and edges only accumulate.

| Node | Scope | Identity rule |
|---|---|---|
| Role | per Candidate and Organization (or no Organization) | Levenshtein ≥ 0.85 on the canonical title, seniority words removed, scored against the title and its aliases. Best score wins. |
| Organization | shared | Levenshtein ≥ 0.85 on the common trading name, against the name and its aliases. Marketplaces such as Upwork are ordinary Organizations. Self-employment with no named client has no Organization. |
| Project | per Candidate | Cosine ≥ 0.886 on an embedding of a capability-level description. The same capability delivered for different clients is one node. |
| Skill, Language | shared | Levenshtein ≥ 0.85 on the canonical name, against the name and its aliases. |
| Certification | shared | Issuer, then name, each Levenshtein ≥ 0.85. Both must pass. Without an issuer, name only, and only against other issuer-less certifications. |
| Location | shared; where the Candidate lives | Country, then city, each Levenshtein ≥ 0.85. Both must pass. No region. |

- Every node of a label is written with the same property set. No property
  exists on some nodes of a label and not on others.
- **Aliases** are conventional alternate names only (`js` → JavaScript,
  `SRE` → Site Reliability Engineer). They come from the versioned alias catalog
  plus an LLM-supplied `aliases` field. Spelling and case variants are never
  stored as aliases. Normalization removes those.
- The thresholds are settings. They are part of `normalizer_version`, so a
  replay with the same version gives the same graph.
- The role embedding contains only title, description and skills, with no
  Organization or employment type. It is used for search, not for identity.

### Parser contract

- The LLM returns a **nested extraction schema** shaped like a CV. Roles contain
  their organization, periods, skills and projects. Code flattens it into the
  graph contract (`ParsedProfile`), assigning ids and building every link.
  Dangling or missing links become impossible by construction.
- **Entity meaning lives in `Field(description=...)`**: short, positive
  definitions next to the field they govern. The system prompt says only scope
  and evidence. It contains no negative instruction lists and no counts.
- **Closed vocabularies are JSON-schema enums**: engagement type, seniority,
  skill category, project type and language proficiency. `mode="before"`
  validators map common abbreviations, and an unmappable value becomes `null`
  with a warning.
- Skills carry `evidence: stated | inferred`. Every other fact is stated-only.
- `extractionConfidence` is removed.
- **Item-level failure drops the item, not the CV.** Only a missing Candidate
  name or a wrong `schema_version` fails the parse. Retries send the actual
  validation messages back to the LLM.

## Rejected alternatives

- **Replacing a Candidate's nodes on every new CV.** This is simpler, but it
  throws away experience the newer CV omits. The graph is meant to accumulate.
- **Role identity by embedding cosine.** It is threshold-sensitive and
  non-deterministic across embedding models. It also merges the same role held
  at two Organizations into one node, which loses which period belonged to which
  Organization ("2+ years at X" then gives false positives).
- **Candidate → Organization → Role.** Organization is shared, so a path through
  it reaches other Candidates' Roles.
- **A `kind` property on some Organizations (platform vs employer).** It breaks
  uniform labels. Engagement type on the period already says how the person
  worked.
- **A separate `Employment` node per period.** This adds a label to solve what
  one edge per period already solves.
- **Recording every observed spelling as an alias.** Aliases would fill with
  noise, and one wrong merge would teach a wrong alias.
- **An industry field on Project.** Deferred. Descriptions are written at
  capability level, so a technique applies across industries.
- **Geocoding Locations.** It sends Candidate locations to a third party.

## Consequences

- `schema_version` (`candidate-profile-v2`) and `normalizer_version` both bump.
  Existing PostgreSQL and Neo4j data are wiped, not migrated.
- PostgreSQL gains `seniority` and `engagement_type` on `candidate_role`, a
  `role_project` table, `aliases` on skills, organizations, roles and
  certifications, and `evidence` on `candidate_skill`. It loses
  `extraction_confidence` and the location `region`. All of these are facts
  stated in the CV. Nothing new is collected from the Candidate.
- Matching reads tenure and engagement type from Experience Periods, sums tenure
  across a Role's periods, and reaches Projects through both the Candidate and
  its Roles.
- Changing a threshold or the normalizer changes what a rebuild produces, so it
  needs a `normalizer_version` bump.
- Merging depends on what is already in the graph, so projection order matters.
  - Shared-label nodes get deterministic ids (`uuid5` of label + normalized
    key) behind unique constraints, so concurrent creates of the same name
    collide and are retried instead of duplicating.
  - One Candidate's snapshots are projected strictly one at a time, oldest
    first. Different Candidates still project in parallel.
