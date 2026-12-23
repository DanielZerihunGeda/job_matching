# 03 — Query guard

Status: ready-for-agent
Blocked by: —

Spec: `.scratch/agentic-candidate-search/spec.md` · ADR: `docs/adr/0005-agent-written-cypher-for-candidate-search.md`

## What to build

A function that accepts or refuses one Cypher string, following "Safety limits" in the
spec. Work from an allowlist: anything not listed is refused.

- Remove string contents and comments before looking for clauses, so `'DELETE'` inside
  a string is allowed and a clause hidden behind a comment is not.
- `CALL name` without brackets counts as a procedure call. `CALL (c) { … }` is a
  subquery and is allowed.
- A refusal says what to change, because the agent reads it.

## Acceptance criteria

- [ ] The spec's example query is accepted.
- [ ] Refused: every write clause, `LOAD CSV`, `apoc.load.json`, `apoc.cypher.run`, `CALL dbms.components`, two statements, `\u` escapes, backticks.
- [ ] Refused: `c.email`, `c['email']`, `c[$key]`, `properties(c)`, `keys(c)`.
- [ ] Refused: no closing `LIMIT`, `LIMIT 201`, `LIMIT $n`.
- [ ] Mixed case, extra spaces and comments between words do not get past any rule above.
- [ ] Accepted: a string holding a refused word, relationship patterns, list literals and list comprehensions.
