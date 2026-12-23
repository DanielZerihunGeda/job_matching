# 12 — Query guard for batches

Status: ready-for-agent
Blocked by: 11

Spec: `.scratch/agentic-candidate-search/spec.md` · ADR: `docs/adr/0006-one-query-per-criterion-kind.md`

## What to build

Add the "Path", "Vectors" and "Parameters" rows of "Safety limits" to the existing
guard. It now also receives the batch's kind. Every existing rule stays.

- Refuse labels, relationship types and compared properties outside the kind's row in
  the path table. The refusal names the correct path.
- Every Candidate's facts start at `(c)`. `(Role)-[:AT]->`, `(Role)-[:HAS_PROJECT]->` and
  `USED_SKILL` are refused for all kinds.
- `criterion.vector` gets the same protection `$c2Vector` has now. The current guard
  accepts it anywhere.
- Require `$criteria` and `$candidateIds`. Refuse unknown parameters.

This checks the text of the query. It does not prove that the logic is right; issue 16
measures that.

## Acceptance criteria

- [ ] Both example queries in the spec are accepted for their own kind and refused for another.
- [ ] Refused for `industry`: the `AT` path, and comparing the Organization's name.
- [ ] Refused: returning `criterion.vector`, or collecting it into evidence.
- [ ] Refused: a query without `$candidateIds`.
- [ ] All existing guard tests still pass, changed only where they use the old parameter names.
