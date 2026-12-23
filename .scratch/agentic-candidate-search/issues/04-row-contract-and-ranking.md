# 04 — Row contract and ranking

Status: ready-for-agent
Blocked by: 02

Spec: `.scratch/agentic-candidate-search/spec.md` · ADR: `docs/adr/0005-agent-written-cypher-for-candidate-search.md`

## What to build

Two pure functions, following "Row contract" and "Ranking" in the spec: one checks the
rows, one ranks them. Neither calls the LLM or the graph.

- The MCP server returns whole numbers without a decimal point (`1`, not `1.0`). Accept
  both.
- Allow a tiny excess over 1 from rounding, and cap it.
- An error message says what is wrong with the shape, for the agent to read.

## Acceptance criteria

- [ ] Python 1.0, Java 0.4 and work 0.694, all mandatory, scores 0.333: Java and the work fall below their thresholds.
- [ ] A Criterion nobody met lowers every score and is listed as unmet.
- [ ] Failing a mandatory city removes the Candidate. Failing a preferred one does not.
- [ ] 2 of 4 required years scores 0.5 for that Criterion.
- [ ] Rejected: a missing or extra Criterion, a repeated Candidate, a score of 1.2, a null score.
- [ ] Equal scores always come back in the same order.
