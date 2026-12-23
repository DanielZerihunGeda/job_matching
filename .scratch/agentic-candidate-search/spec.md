# Spec: Agentic candidate search

Decision record: `docs/adr/0005-agent-written-cypher-for-candidate-search.md`.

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
- Overlapping jobs. They count twice in total years, as they do today.

## Flow

```
text
 → LangChain agent
     1. set_criteria   checks quotes, embeds work criteria, returns ids and parameters
     2. get_schema     Neo4j MCP get-schema
     3. read_cypher    query guard → Neo4j MCP read-cypher
        └ refused, failed, or nobody passes: adjust and retry, within limits
 → code: check rows → thresholds → weights → top-k
```

The run ends as soon as a query returns rows in the row contract with at least one
Candidate above a threshold, so the agent never retypes results.

## Agreed decisions

| Topic | Decision |
|---|---|
| Framework | LangChain `create_agent`, `langchain-openai`, `langchain-mcp-adapters`. |
| Graph access | Official `neo4j/mcp` v2.2.0 over HTTP, as an internal compose service. |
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
- `minimumYears` is not a number stated in `observed`.

The agent may resubmit once. After that the valid ones are used. If none is valid, the
outcome is `no_criteria` and nothing is searched.

Code assigns each Criterion an id, a threshold, a weight, and one query parameter that
code fills in: `$c1Terms`, `$c2Vector`, `$c3Years`. The agent never handles a vector or
retypes a value. `$wordScore` and `$embeddingModel` are filled in the same way.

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

One row per Candidate, with exactly one evidence entry per Criterion:

```
candidateId: string
evidence: [{criterionId, matched: string|null, score: 0..1}]
```

Sorted by total score, ending in `LIMIT 200` or lower. Example for the agent's
instructions. An earlier form of it ran on the live graph; the whole-word check was
changed since to cover names of several words, so issue 06 must run it again.

```cypher
CYPHER 25
MATCH (c:Candidate)
CALL (c) {
  OPTIONAL MATCH (c)-[:HAS_SKILL]->(n:Skill)
  UNWIND [n.name] + coalesce(n.aliases, []) AS raw
  UNWIND $c1Terms AS term
  WITH n, toLower(raw) AS label, term
  WITH n, coalesce(apoc.text.levenshteinSimilarity(label, term), 0.0) AS similarity,
       CASE WHEN (' ' + label + ' ') CONTAINS (' ' + term + ' ') THEN $wordScore ELSE 0.0 END AS word
  RETURN n.name AS name, CASE WHEN similarity > word THEN similarity ELSE word END AS score
  ORDER BY score DESC LIMIT 1
}
WITH c, [{criterionId: 'c1', matched: name, score: score}] AS evidence
CALL (c) {
  OPTIONAL MATCH (c)-[:HAS_PROJECT]->(p:Project)
  WHERE p.embeddingModel = $embeddingModel
  RETURN p.name AS name, coalesce(vector.similarity.cosine(p.embedding, $c2Vector), 0.0) AS score
  ORDER BY score DESC LIMIT 1
}
WITH c, evidence + [{criterionId: 'c2', matched: name, score: score}] AS evidence
CALL (c) {
  OPTIONAL MATCH (c)-[x:HAS_EXPERIENCE_IN]->(:Role)
  RETURN sum(x.tenureYears) AS years
}
WITH c, evidence + [{criterionId: 'c3', matched: toString(years),
  score: CASE WHEN years >= $c3Years THEN 1.0 ELSE toFloat(years) / $c3Years END}] AS evidence
RETURN c.candidateId AS candidateId, evidence
ORDER BY reduce(total = 0.0, e IN evidence | total + e.score) DESC LIMIT 200
```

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
- `criteria`: the accepted criteria, with id, kind, observed text, strength, threshold
  and weight

| Existing field | With the agent |
|---|---|
| `intentSchemaVersion`, `searchPlanVersion` | `candidate-search-criteria-v1`, `candidate-search-agent-v1` |
| `structuredSignals`, `semanticSignals` | Names and years; `work` |
| `evidencePresent` | `matched` is not null |
| `unresolvedMandatoryRequirements` | Mandatory criteria no Candidate met, as `UnsupportedRequirement` with reason `not_in_graph` |
| `provisional` | True when that list is not empty, or on `no_criteria` |

## Safety limits (code, not prompt)

| Limit | Rule |
|---|---|
| Statement | One read query. No write or admin clause, `LOAD CSV`, `SHOW`, `USE`, `EXPLAIN` or `PROFILE`. No semicolons, backticks or `\u` escapes |
| Procedures | Only `db.index.vector.queryNodes` |
| Functions | A named list of Cypher built-ins, `apoc.text.levenshteinSimilarity`, `apoc.text.sorensenDiceSimilarity`, `apoc.text.clean`, `vector.similarity.cosine` |
| Personal data | Refuse queries naming `email`, `phone`, `telegramId`, `fullName`, `headline`, `summary`, `credentialId`, `credentialUrl`. Refuse `c['name']` and `c[$key]`. Remove the same keys from results, in case a whole node is returned |
| Rows | Closing `LIMIT` of at most 200. The agent sees the first 20 rows; code keeps all |
| Per request | 12 model calls, 8 queries, 60 s in total, 10 s per query |

## Settings

| Setting | Default |
|---|---|
| `SEARCH_ENGINE` | `plan` (`plan` or `agent`) |
| `SEARCH_AGENT_MODEL` | empty: use `LLM_MODEL` |
| `SEARCH_AGENT_MAX_MODEL_CALLS`, `SEARCH_AGENT_MAX_QUERIES` | 12, 8 |
| `SEARCH_AGENT_TIMEOUT_SECONDS`, `SEARCH_AGENT_QUERY_TIMEOUT_SECONDS` | 60, 10 |
| `SEARCH_NAME_THRESHOLD`, `SEARCH_WORD_MATCH_SCORE`, `SEARCH_WORK_THRESHOLD` | 0.85, 0.85, 0.70 |
| `NEO4J_MCP_URL` | `http://neo4j-mcp:8000` |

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

## Known risks

- A real quote given the wrong meaning passes the quote check. Issue 09 tests for it.
- The live graph has one Candidate, so thresholds cannot be tuned on it.
- Speed and cost per search are unmeasured until issue 09.

## Before starting

The working tree has uncommitted changes in files these issues touch, including
`core/config.py`, `schemas/matching.py`, `services/matching.py`, `pyproject.toml` and
`uv.lock`. Commit them first.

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
| 10 | Switch to the agent and remove the current matcher | 08, 09 |
