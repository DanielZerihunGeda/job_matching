# ADR 0006: Candidate search runs one small query per kind of Criterion

Status: implemented for the opt-in agent. Default rollout is gated by issue 10.

Changes one part of ADR 0005: "a tailored query per request" becomes one query per
batch. The rest of ADR 0005 stands: the agent writes the Cypher, code decides what counts.

Spec: `.scratch/agentic-candidate-search/spec.md`

## Context

The agent wrote a single query holding one block per Criterion, so the query grew with
the text. On 2026-12-23 a full Job Description produced 19 criteria:

- The first query took 20 s to write (3,102 output tokens, about 9,600 characters).
- The guard refused it because one Criterion was missing.
- Correcting it meant writing everything again. The 60 s limit ended the search with
  `SEARCH_AGENT_FAILED`. The query never reached Neo4j.

Short searches need 250 to 425 output tokens per query and finish in seconds.

## Decision

Code groups the accepted criteria into batches, one per kind. For each batch the agent
writes one query that loops over a `$criteria` list. Batches run at the same time, and
code merges their evidence before scoring.

- Query length no longer depends on the number of criteria. Forty skills need the same
  query as one.
- A refused or failed query is corrected alone. The other batches keep their results.

## Rejected alternatives

- **Raise the time limits.** The search stays slow, and one mistake still costs a full
  rewrite.
- **One query per Criterion.** Nineteen near-identical queries where ten will do.
- **One looped query for all kinds.** Each kind follows a different path, so it still
  grows with the number of kinds and still fails as a whole.
- **Fixed queries written in code.** Rejected in ADR 0005.

## Consequences

- There are more model calls per search, each much smaller. Instructions and schema are
  sent once per batch, so input tokens rise. Ticket 16 measures the cost.
- Each query returns its own top 200 Candidates, so batches can return different people.
  Code must fill the gaps before scoring.
- A search can finish with a batch missing. The response must say which criteria were
  not searched; it must never drop them silently.
