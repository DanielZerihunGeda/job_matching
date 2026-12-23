# ADR 0005: An agent writes the Cypher for candidate search

Status: implemented for the opt-in agent. ADR 0006 replaces the single query per request with one per batch.

Spec: `.scratch/agentic-candidate-search/spec.md`

The agent can generate different Cypher on repeat searches. The plan engine stays
the default pending the evaluation and human approval in issue 10.

## Context

Matching runs fixed Cypher over exact canonical keys. Two failures followed:

- The input "find" was scored as an invented software job, because nothing checks
  that a requirement comes from the text.
- A requirement whose name is not in the graph drops out of the score. A Candidate
  scored 0.898 while the mandatory skill Java was silently left out.

## Decision

A LangChain agent reads the graph schema and writes a tailored, read-only query per
request, through the official Neo4j MCP server. Names are compared by similarity over
the name and its aliases, and descriptions of work by Project embeddings. Exact
equality is never the matching rule.

The rejected alternative was to keep the fixed queries and loosen them case by case.
It is cheaper, faster and repeatable, but every new kind of input needs new code.

## What stays in code

The agent decides *how to look*. Code decides *what counts*:

- **Criteria.** Each one must quote the input. With no Criterion there is no search.
- **Query guard.** An allowlist of procedures and functions. The MCP server's
  read-only mode is not enough: Neo4j 2026.11 classifies `LOAD CSV` and
  `apoc.load.json` as read queries, so both could call outside URLs. The database is
  Community edition, which has no roles, so a restricted user is not available.
- **Score.** Thresholds, weights, ranking and top-k are computed from raw query rows,
  never from numbers the LLM retyped.

## Consequences

- The same text can produce different queries. Each query is visible in its trace
  (ADR 0003) and is stored nowhere else.
- A search takes several LLM calls instead of one, so it is slower and costs more.
- CV text in the graph reaches the agent and may contain instructions. The guard and
  the criteria check limit the damage; the prompt alone does not.
- Code can check the shape of a result, not the logic of a generated query. The
  evaluation set (issue 09) is what measures that.
- A search never reaches a Candidate. Job Alerts keep their own endpoint.
