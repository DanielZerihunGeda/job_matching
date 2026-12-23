# Spec: Agentic candidate search

Decision records: `docs/adr/0005-agent-written-cypher-for-candidate-search.md` and
`docs/adr/0006-one-query-per-criterion-kind.md`.

Issues 01 to 09 built the first version, with one query per search. This spec now
describes the batched version, built by issues 11 to 16.

## Goal

1. Any text, from "python dev in Addis" to a full Job Description, returns the top-k
   Candidates for what it asks.
2. Names match by similarity over name and aliases, and work by meaning. An exact key
   is never required.
3. Nothing is searched or scored that the text did not ask for. "find" returns no
   Candidates.

## Out of scope

- Open-ended questions about the graph (counts, statistics, profile lookup).
- Job Alerts. A search never reaches a Candidate.
- Embeddings on anything but Project (ADR 0004). "Java" does not find "Spring Boot" by
  meaning.
- Seniority as a Criterion (deferred by the previous spec).
- Storing Job Descriptions, criteria or generated queries outside traces.
- A required number of projects, and remote or on-site work. The graph holds neither as
  a searchable fact. "2+ AI/ML projects" is searched as the work "AI/ML projects".
- Overlapping jobs. They count twice in total years, as they do today.

## Flow

```
text
 → agent: set_criteria     code checks quotes and embeds work criteria
 → code:  read the schema  Neo4j MCP get-schema, cached for 10 minutes
 → code:  make batches     one per kind of Criterion
 → agent, once per batch, at the same time:
     read_cypher           query guard → Neo4j MCP read-cypher
      └ refused or failed: correct this batch only, within its limits
 → code: fill gaps → merge evidence → thresholds → weights → top-k
```

## Agreed decisions

| Topic | Decision |
|---|---|
| Framework | LangChain `create_agent`, `langchain-openai`, `langchain-mcp-adapters`. |
| Graph access | Official `neo4j/mcp` v2.2.0 over HTTP, as an internal compose service. |
| Queries | One per kind of Criterion, run at the same time (ADR 0006). |
| Input | One path for every input. There is no intent router. |
| Output | Always top-k Candidates: possibly fewer than k, or none. |
| Matching | Similarity or embedding, case by case. Never `=` on a name; a partial word is never proof. |
| Rollout | Beside the current matcher, behind `SEARCH_ENGINE`, until the evaluation passes. |

## Criteria

| Field | Meaning |
|---|---|
| `kind` | `skill, role_title, language, certification, certification_issuer, industry, employment_type, city, country, experience_years, work` |
| `observed` | The words exactly as they appear in the text |
| `terms` | Lowercase names to compare: the standard name plus well-known alternates (`js`, `javascript`). For `work`, one phrase naming the capability |
| `minimumYears` | `experience_years` only |
| `strength` | `mandatory`, or `preferred` when the text says optional, a plus or nice to have |

Code rejects a Criterion, and tells the agent why, when:

- `observed` is not in the text as whole words, ignoring case and spacing;
- `observed` holds only search words such as "find", "me", "good candidates";
- `minimumYears` is not a number stated in `observed`, or `observed` has no word for
  years. "2+ substantial AI/ML projects" is not two years of experience.

The agent may resubmit once. After that the valid ones are used. If none is valid, the
outcome is `no_criteria` and nothing is searched.

Each Criterion holds one requirement. "Fully remote, contract" gives `contract` as an
`employment_type`, and nothing for "remote".

Code assigns each Criterion an id, a threshold and a weight.

## Batches

Code groups accepted criteria by `kind`. Every batch query uses the same parameters,
all filled in by code. The agent never handles a vector or retypes a value.

| Parameter | Value |
|---|---|
| `$criteria` | List of the batch's criteria: `{id, terms}` for names, `{id, vector}` for `work`, `{id, years}` for `experience_years` |
| `$candidateIds` | `null` on the first run. A list when code fills gaps |
| `$wordScore`, `$embeddingModel` | As set in configuration |

Each kind has one correct path. The guard refuses a query that leaves it, because Role,
Project and Skill are shared: the first version matched industries through
`(Role)-[:AT]->(Organization)`, which can credit another person's employer.

| Kind | Path from the Candidate | Compared with |
|---|---|---|
| `skill` | `HAS_SKILL` → Skill | name, aliases |
| `language` | `SPEAKS` → Language | name, aliases |
| `certification` | `CERTIFIED_IN` → Certification | name, aliases |
| `certification_issuer` | `CERTIFIED_IN` → Certification | `issuer` |
| `role_title` | `HAS_EXPERIENCE_IN` → Role | name, aliases |
| `employment_type` | `HAS_EXPERIENCE_IN` | the relationship's `engagementType` |
| `industry` | `HAS_EXPERIENCE_IN`, then Organization by the relationship's `organizationId` | `industry`, never the name |
| `city` | `LOCATED_IN` → Location | `city`, aliases |
| `country` | `LOCATED_IN` → Location | `country` |
| `experience_years` | every `HAS_EXPERIENCE_IN` | sum of `tenureYears` |
| `work` | `HAS_PROJECT` → Project | `embedding` |

`industry` and `issuer` are optional and do not exist in the live graph today. Such a
Criterion scores 0 with `matched: null`. The agent must not compare another property
instead.

**Limits.** A batch ends at its first query with valid rows, even when nobody passes a
threshold: "nobody has this" is an answer. In the first version, one short
search made six queries and took 31 s.

**Filling gaps.** A query returns at most 200 Candidates, so two batches can return
different people. If a batch returned exactly 200 rows, code runs that batch's accepted
query again with `$candidateIds` set to the Candidates other batches found and it did
not, 200 at a time. This needs no model call. A Candidate absent from a batch of fewer
than 200 rows scores 0 there.

**Failed batches.** When a batch uses up its limits, or the total time ends:

| Case | Result |
|---|---|
| It holds a mandatory `city` or `country` | The request fails. Showing people from the wrong place would break a hard rule |
| No batch succeeded | The request fails with `SEARCH_AGENT_FAILED` |
| Any other | The search is returned. The batch's criteria score 0, keep their weight, and are reported as not searched |

## Matching and thresholds

The query returns the raw score. Code sets a score below its threshold to 0.

| Kind | Score | Starting threshold |
|---|---|---|
| Names (every kind not below) | Highest over name and aliases of: Levenshtein similarity, or 0.85 when the term appears as whole words in the name ("spring" in "Spring Boot") | 0.85 |
| `work` | `vector.similarity.cosine` with the Candidate's closest Project | 0.70 |
| `experience_years` | total years ÷ minimum, capped at 1 | none |

These are starting values. Issue 09 measures them. Measured on 2026-12-23:

| Compared | Similarity | Consequence |
|---|---|---|
| java / JavaScript | 0.40 | No match. `CONTAINS` would have matched |
| node js / nodejs | 0.86 | Match |
| react / reactjs | 0.71 | No match by spelling; needs a term or an alias |
| java / kava | 0.75 | One typo in a name of six letters or fewer never reaches 0.85 |

Neo4j rescales cosine to 0–1, where 0.5 means unrelated. The 0.886 used for merging
Projects is a raw cosine and is not comparable with 0.70.

## Row contract

Each batch query returns one row per Candidate, with exactly one evidence entry for each
Criterion **in that batch**:

```
candidateId: string
evidence: [{criterionId, matched: string|null, score: 0..1}]
```

Sorted by total score, then `candidateId`, ending in `LIMIT 200` or lower. The agent
gets the example for its own batch only. For `skill`, whatever the number of skills:

```cypher
CYPHER 25
MATCH (c:Candidate)
WHERE $candidateIds IS NULL OR c.candidateId IN $candidateIds
CALL (c) {
  UNWIND $criteria AS criterion
  CALL (c, criterion) {
    OPTIONAL MATCH (c)-[:HAS_SKILL]->(n:Skill)
    UNWIND [n.name] + coalesce(n.aliases, []) AS raw
    UNWIND criterion.terms AS term
    WITH n.name AS name, toLower(raw) AS label, term
    WITH name, coalesce(apoc.text.levenshteinSimilarity(label, term), 0.0) AS similarity,
         CASE WHEN (' ' + label + ' ') CONTAINS (' ' + term + ' ') THEN $wordScore ELSE 0.0 END AS word
    RETURN name, CASE WHEN similarity > word THEN similarity ELSE word END AS score
    ORDER BY score DESC, name LIMIT 1
  }
  RETURN collect({criterionId: criterion.id, matched: name, score: score}) AS evidence
}
RETURN c.candidateId AS candidateId, evidence
ORDER BY reduce(total = 0.0, e IN evidence | total + e.score) DESC, candidateId LIMIT 200
```

For `work`, the inner subquery becomes:

```cypher
    OPTIONAL MATCH (c)-[:HAS_PROJECT]->(p:Project)
    WHERE p.embeddingModel = $embeddingModel
    RETURN p.name AS name, coalesce(vector.similarity.cosine(p.embedding, criterion.vector), 0.0) AS score
    ORDER BY score DESC, name LIMIT 1
```

Checked on 2026-12-23 through the MCP service on the live graph (one Candidate):

- Both queries ran, passed the current guard, and returned one entry per Criterion.
- Four queries on one MCP session at the same time took 0.36 s together.
- With `$candidateIds` holding an unknown id, no rows came back.

The other kinds have not been run. Issue 13 requires it.

## Ranking

1. A score below its threshold becomes 0. `experience_years` keeps partial credit.
2. A Candidate who fails a mandatory `city` or `country` is removed.
3. `finalScore` is the weighted average over **all** criteria. One that nothing matched
   counts as 0; it is never left out.
4. Weights are today's `_DEFAULT_WEIGHTS`. `work` uses `project_meaning` and
   `experience_years` uses `experience`.
5. Candidates scoring 0, or below `scoreThreshold`, are removed.
6. Sort by score, then coverage, then `candidateId`. Cut at `resultLimit`.

## Response

`POST /api/v1/candidate-matches` keeps its request and response. Two fields are added,
empty for the current matcher:

- `outcome`: `matched | no_matches | no_criteria`
- `criteria`: the accepted criteria, with id, kind, observed text, strength, threshold,
  weight and `searched` (false when its batch failed)

| Existing field | With the agent |
|---|---|
| `intentSchemaVersion`, `searchPlanVersion` | `candidate-search-criteria-v2`, `candidate-search-agent-v2` |
| `structuredSignals`, `semanticSignals` | Names and years; `work` |
| `evidencePresent` | `matched` is not null |
| `unresolvedMandatoryRequirements` | Mandatory criteria no Candidate met, as `UnsupportedRequirement` with reason `not_in_graph`, or `not_searched` when their batch failed |
| `provisional` | True when that list is not empty, when any Criterion was not searched, or on `no_criteria` |

## Safety limits (code, not prompt)

| Limit | Rule |
|---|---|
| Statement | One read query. No write or admin clause, `LOAD CSV`, `SHOW`, `USE`, `EXPLAIN` or `PROFILE`. No semicolons, backticks or `\u` escapes |
| Procedures | Only `db.index.vector.queryNodes` |
| Functions | A named list of Cypher built-ins, `apoc.text.levenshteinSimilarity`, `apoc.text.sorensenDiceSimilarity`, `apoc.text.clean`, `vector.similarity.cosine` |
| Personal data | Refuse queries naming `email`, `phone`, `telegramId`, `fullName`, `headline`, `summary`, `credentialId`, `credentialUrl`. Refuse `c['name']` and `c[$key]`. Remove the same keys from results, in case a whole node is returned |
| Rows | Closing `LIMIT` of at most 200. Rows from an accepted query never go back to the agent |
| Path | Only the labels, relationships and compared properties listed for the batch's kind |
| Vectors | `criterion.vector` and `embedding` only inside a vector similarity call |
| Parameters | `$criteria` and `$candidateIds` are always used; no others than those listed |
| Per batch | 3 queries, 25 s, 10 s per query |
| Per request | 2 criteria calls, 5 batches at a time, 60 s in total |

## Settings

| Setting | Default |
|---|---|
| `SEARCH_ENGINE` | `plan` (`plan` or `agent`) |
| `SEARCH_AGENT_MODEL` | empty: use `LLM_MODEL` |
| `SEARCH_AGENT_BATCH_CONCURRENCY` | 5 |
| `SEARCH_AGENT_BATCH_MAX_QUERIES`, `SEARCH_AGENT_BATCH_TIMEOUT_SECONDS` | 3, 25 |
| `SEARCH_AGENT_TIMEOUT_SECONDS`, `SEARCH_AGENT_QUERY_TIMEOUT_SECONDS` | 60, 10 |
| `SEARCH_NAME_THRESHOLD`, `SEARCH_WORD_MATCH_SCORE`, `SEARCH_WORK_THRESHOLD` | 0.85, 0.85, 0.70 |
| `NEO4J_MCP_URL` | `http://neo4j-mcp:8000` |

`SEARCH_AGENT_MAX_MODEL_CALLS` and `SEARCH_AGENT_MAX_QUERIES` are removed.

## Defaults chosen while writing this spec (veto if wrong)

1. Only `city` and `country` exclude a Candidate. A missing mandatory skill lowers the
   score, as it does today.
2. Everything in a short query is mandatory unless it says otherwise.
3. The whole-word score of 0.85 just passes the threshold, so a partial name ranks below
   a full one.
4. No full-text index. The scoring query compares names directly, so an index would go
   unused at the current size.
5. If the agent or the MCP server fails, the request fails with a clear error. It does
   not silently fall back to the current matcher.
6. One failed batch does not fail the search, unless it holds a mandatory place. The
   response marks its criteria as not searched.
7. Code reads the schema, not the agent. It is the same call each time, and this saves
   a model call.

## Known risks

- A real quote given the wrong meaning passes the quote check. Issue 09 tests for it.
- The live graph has one Candidate, so thresholds cannot be tuned on it.
- Batches send the instructions and schema several times. Cost is unmeasured until
  issue 16, and five calls at once may reach the provider's rate limit.
- When more than 200 Candidates tie for the top of every batch, a strong one may be left
  out. Issue 14 tests the gap filling; a larger graph may need a higher limit.

## Issues

| # | Issue | Blocked by |
|---|---|---|
| 01 | Neo4j MCP service, dependencies and connection | — |
| 02 | Criteria contract and quote check | — |
| 03 | Query guard | — |
| 04 | Row contract and ranking | 02 |
| 05 | Agent tools | 01, 02, 03, 04 |
| 06 | Agent, instructions and limits | 05 |
| 07 | `SEARCH_ENGINE` switch and API response | 06 |
| 08 | Agent traces | 06 |
| 09 | Evaluation set and thresholds | 07 |
| 10 | Switch to the agent and remove the current matcher | 08, 09, 16 |
| 11 | Batches, parameters and settings | — |
| 12 | Query guard for batches | 11 |
| 13 | One agent run per batch | 11, 12 |
| 14 | Merge batches, fill gaps, report failures | 13 |
| 15 | Criteria: years, projects and remote work | — |
| 16 | Evaluate full Job Descriptions | 14, 15 |
