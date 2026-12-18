# Graph DB Strategy for High-Accuracy Candidate-to-Job-Title Mapping

## Objective

Design a graph-first talent knowledge model in Neo4j that stores richer candidate context than a traditional relational database or a pure vector index, then use LLM-assisted multi-level retrieval to map each candidate to the most appropriate job title with higher precision.

The core idea is:

1. Parse resume data into structured graph entities.
2. Normalize skills against `skill.json`.
3. Create reusable `Skill` nodes if they do not already exist.
4. Connect candidate, experience, and skill signals in a way that preserves context.
5. Infer likely job titles from graph evidence, not from raw text similarity alone.

## Why Graph DB Over Relational or Vector-Only Storage

### Relational DB limitations

- Resume information is naturally many-to-many: one candidate has many experiences, one experience demonstrates many skills, and one skill maps to many job titles.
- SQL joins become harder to maintain as the number of inference layers grows.
- Relational storage is good for transactions, but weaker for traversing career patterns and semantic relationships.

### Vector DB limitations

- Vectors are strong for fuzzy recall but weak for explicit explainability.
- A vector match does not reliably preserve which skill came from which experience.
- Similar text can produce false positives when titles are ambiguous, for example `Engineer`, `Lead`, or `Analyst`.

### Graph DB advantages

- Graphs preserve provenance: which experience supports which skill and which skill supports which title.
- Neo4j traversal supports multi-hop reasoning such as candidate -> experience -> skill -> job title.
- Scores can combine exact structure, normalized entities, temporal relevance, and LLM signals.
- Output is explainable: "Candidate fits Backend Engineer because recent experiences demonstrate Python, APIs, Microservices, Docker."

## Recommended Graph Model

## Primary Nodes

### `:Candidate`

Properties:

- `created_at`
- `updated_at`
- `candidate_id`
- `full_name`
- `first_name`
- `last_name`
- `summary`

Notes:

- `candidate_id` should be unique.
- `summary` should store the normalized candidate profile summary generated from resume parsing.

### `:Experience`

Properties:

- `experience_id`
- `title`
- `normalized_title`
- `employment_type`
- `start_date`
- `end_date`
- `is_current`
- `duration_months`
- `location`
- `work_mode`
- `summary`
- `team_size`
- `management_scope`

Notes:

- `normalized_title` should be canonicalized by the LLM plus deterministic title normalization rules.
- `experience_id` should be unique.

### `:Skill`

Minimum properties:

- `skill_name`
- `normalized_skill_name`
- `source`
- `created_at`
- `updated_at`

Recommended additional properties:

- `skill_domain`
- `aliases`
- `embedding_id`

Notes:

- Skills should be seeded from `skill.json`.
- If a skill extracted from the resume is not already present, create a new `Skill` node and mark `source = "resume_inferred"` until reviewed or promoted to the master taxonomy.

## Supporting Nodes for Better Accuracy

These are not strictly required, but they materially improve title mapping quality.

### `:JobTitle`

Properties:

- `title_name`
- `normalized_title`
- `seniority`
- `job_family`
- `embedding_id`

### `:SkillDomain`

Use the top-level keys in `skill.json`, such as `Software Engineering`, `Data Science`, and `Cloud & DevOps`.

Properties:

- `domain_name`

This makes `skill.json` a graph taxonomy instead of a flat lookup file.

## Tailored Edge Names

For the three main nodes, use these relationships:

### Candidate -> Experience

`(:Candidate)-[:HAS_EXPERIENCE]->(:Experience)`

Why:

- Clear ownership.
- Supports ordered traversal by time and duration.

### Experience -> Skill

`(:Experience)-[:DEMONSTRATES_SKILL]->(:Skill)`

Recommended relationship properties:

- `evidence`
- `confidence`
- `source_span`
- `extraction_method`

Why:

- This is stronger than `HAS_SKILL` because it ties the skill to a concrete work history entry.
- It preserves evidence for explainable ranking.

### Candidate -> Skill

`(:Candidate)-[:CLAIMS_SKILL]->(:Skill)`

Recommended relationship properties:

- `confidence`
- `source`
- `last_validated_at`

Why:

- Candidate-level skill edges capture profile-level claims from summary, skills section, certifications, and repeated evidence across experiences.
- This edge should be derived from one or more experience-level links, plus direct resume mentions.

## Additional Accuracy Edges

To improve final job-title mapping, add these:

### Skill -> SkillDomain

`(:Skill)-[:BELONGS_TO_DOMAIN]->(:SkillDomain)`

### Experience -> JobTitle

`(:Experience)-[:ALIGNS_WITH_TITLE]->(:JobTitle)`

Recommended relationship properties:

- `confidence`
- `reason`
- `matched_on`

### Candidate -> JobTitle

`(:Candidate)-[:BEST_MATCH_FOR]->(:JobTitle)`

Recommended relationship properties:

- `score`
- `confidence`
- `explanation`
- `evidence_count`
- `last_computed_at`

This should be treated as a derived edge, recalculated when new candidate data arrives.

## Using `skill.json` as the Seed Taxonomy

The repo's `skill.json` already groups skills under domains. That should become the base ontology:

- Create one `SkillDomain` node per top-level key.
- Create one `Skill` node per listed skill if it does not already exist.
- Connect each skill using `(:Skill)-[:BELONGS_TO_DOMAIN]->(:SkillDomain)`.

Example:

- `Python` -> `Software Engineering`
- `Python` -> `Data Science`

Because some skills appear in multiple domains, either:

- allow one skill to connect to multiple domains, or
- maintain a single canonical domain plus related domains

The first option is usually better for retrieval.

## Multi-Level Retrieval Strategy with LLM

Do not rely on one-shot extraction. Use a layered retrieval and normalization pipeline.

### Level 1: Resume Section Parsing

Split the resume into:

- profile summary
- skills section
- each experience block
- education or certifications if relevant

The LLM should first produce structured JSON, not final graph writes.

Output:

- candidate summary
- experience objects
- raw skill mentions
- evidence spans for each skill mention

### Level 2: Skill Candidate Generation

For each text chunk:

- run exact and fuzzy lookup against seeded `Skill` nodes from `skill.json`
- use the LLM to identify implicit skills not written verbatim
- expand aliases, for example `k8s` -> `Kubernetes`, `py` -> `Python`, `rest` -> `APIs`

This stage should return a candidate list of normalized skills with confidence.

### Level 3: Skill Grounding

Before creating a new `Skill` node:

1. check exact match on `normalized_skill_name`
2. check alias match
3. check vector similarity only as a fallback
4. let the LLM choose whether it is an existing skill or a new skill

If still unmatched:

- create a new `Skill` node
- mark it as `source = "resume_inferred"`
- optionally route it to human review if confidence is low

### Level 4: Experience-Centric Skill Attribution

Attach skills to the exact experience where they were demonstrated.

This is critical because job-title mapping accuracy depends more on contextual evidence than on a flat candidate skill list.

Examples:

- `Python` mentioned under a current backend role should weigh more for `Backend Engineer`.
- `Excel` only mentioned in an old internship should not dominate title inference.

### Level 5: Title Inference per Experience

For each `Experience` node:

- use `title`
- normalize into `normalized_title`
- enrich with detected seniority, management scope, and domain skills
- create `ALIGNS_WITH_TITLE` edges to one or more `JobTitle` nodes

This allows ambiguous raw titles like `Engineer`, `Consultant`, or `Lead` to map correctly based on demonstrated skill context.

### Level 6: Candidate-Level Job Title Ranking

Compute candidate-to-title ranking using:

- recency of related experiences
- duration of related experiences
- number of supporting skills
- strength of skill-title associations
- seniority consistency
- current role weighting
- management evidence when relevant

Then write the top result:

- `(:Candidate)-[:BEST_MATCH_FOR]->(:JobTitle)`

Optionally keep top 3 title matches for downstream search and recommendation.

## Scoring Approach

Use a hybrid score instead of LLM judgment alone.

Suggested formula:

`final_score = graph_score + llm_score + recency_boost + title_exactness_boost - ambiguity_penalty`

### `graph_score`

Derived from:

- count of supporting experiences
- weighted count of demonstrated skills
- strength of skill-domain-title overlap

### `llm_score`

Derived from:

- how strongly the LLM believes the experience maps to a normalized title
- whether the title is explicit or inferred

### `recency_boost`

Increase score for:

- current roles
- recent roles
- longer durations in the same title family

### `ambiguity_penalty`

Reduce score for:

- generic titles
- isolated skills with weak evidence
- outdated skill evidence only

## Ingestion Workflow

### Step 1: Seed taxonomy

Load `skill.json` into:

- `SkillDomain`
- `Skill`
- `BELONGS_TO_DOMAIN`

### Step 2: Parse resume

LLM extracts:

- candidate properties
- experience properties
- skill mentions by experience

### Step 3: Normalize and deduplicate

- normalize title strings
- normalize skill strings
- resolve aliases
- detect duplicates before node creation

### Step 4: Upsert nodes

- merge candidate by `candidate_id`
- merge experiences by `experience_id`
- merge skills by `normalized_skill_name`

### Step 5: Upsert relationships

- `HAS_EXPERIENCE`
- `DEMONSTRATES_SKILL`
- `CLAIMS_SKILL`
- `ALIGNS_WITH_TITLE`
- `BEST_MATCH_FOR`

### Step 6: Re-rank candidate title fit

Recompute the best title every time:

- a new experience is added
- new skills are attached
- title normalization logic changes

## Recommended Neo4j Constraints

```cypher
CREATE CONSTRAINT candidate_id_unique IF NOT EXISTS
FOR (c:Candidate) REQUIRE c.candidate_id IS UNIQUE;

CREATE CONSTRAINT experience_id_unique IF NOT EXISTS
FOR (e:Experience) REQUIRE e.experience_id IS UNIQUE;

CREATE CONSTRAINT skill_name_unique IF NOT EXISTS
FOR (s:Skill) REQUIRE s.normalized_skill_name IS UNIQUE;

CREATE CONSTRAINT job_title_unique IF NOT EXISTS
FOR (j:JobTitle) REQUIRE j.normalized_title IS UNIQUE;

CREATE CONSTRAINT skill_domain_unique IF NOT EXISTS
FOR (d:SkillDomain) REQUIRE d.domain_name IS UNIQUE;
```

## Example Traversal Logic

To explain why a candidate matches a title:

```cypher
MATCH (c:Candidate {candidate_id: $candidate_id})-[:HAS_EXPERIENCE]->(e:Experience)
MATCH (e)-[r:DEMONSTRATES_SKILL]->(s:Skill)
MATCH (e)-[:ALIGNS_WITH_TITLE]->(j:JobTitle)
RETURN j.normalized_title,
       collect(DISTINCT s.skill_name) AS supporting_skills,
       collect(DISTINCT e.normalized_title) AS supporting_experiences
ORDER BY size(supporting_skills) DESC;
```

## Why This Produces Higher Accuracy

This design improves accuracy because it models meaning at multiple levels:

- candidate-level identity and summary
- experience-level context
- skill-level evidence
- domain-level taxonomy
- title-level inference

Instead of asking, "What title is similar to this resume text?", the system asks:

- what experiences exist
- what skills were demonstrated in each experience
- which job titles those experiences align with
- which title has the strongest combined evidence for this candidate

That is a more defensible and more accurate retrieval strategy.

## Recommended Final Relationship Set

If you want a practical minimum viable graph, use:

- `(:Candidate)-[:HAS_EXPERIENCE]->(:Experience)`
- `(:Experience)-[:DEMONSTRATES_SKILL]->(:Skill)`
- `(:Candidate)-[:CLAIMS_SKILL]->(:Skill)`
- `(:Skill)-[:BELONGS_TO_DOMAIN]->(:SkillDomain)`
- `(:Experience)-[:ALIGNS_WITH_TITLE]->(:JobTitle)`
- `(:Candidate)-[:BEST_MATCH_FOR]->(:JobTitle)`

This gives a strong base for candidate-to-job-title matching while remaining simple enough to operate.

## Implementation Guidance

Use graph plus vector, not graph versus vector:

- store canonical entities and relationships in Neo4j
- use embeddings only for fallback matching and semantic expansion
- let the graph remain the source of truth for explainable ranking

In short, vector search should help discover possibilities, but graph traversal should decide the final title mapping.
