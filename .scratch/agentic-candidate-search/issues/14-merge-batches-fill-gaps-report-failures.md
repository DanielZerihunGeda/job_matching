# 14 — Merge batches, fill gaps, report failures

Status: ready-for-agent
Blocked by: 13

Spec: `.scratch/agentic-candidate-search/spec.md` · ADR: `docs/adr/0006-one-query-per-criterion-kind.md`

## What to build

Combine batch rows into one evidence list per Candidate and pass it to the existing
ranking, following "Filling gaps" and "Failed batches" in the spec.

- Check each batch's rows against that batch's criteria before merging.
- Fill gaps before removing anyone for a mandatory `city` or `country`.
- A Criterion that was not searched scores 0 and keeps its weight.
- If gap filling fails, treat the whole batch as failed.
- Add `searched` to each Criterion in the response, and the reason `not_searched`.
- Raise both schema versions to v2.

The ranking formula does not change.

## Acceptance criteria

- [x] Two batches returning different Candidates give one row per Candidate, with every Criterion present.
- [x] On a test graph of 250 Candidates, a person outside one batch's first 200 rows but found by another gets the right score, with no extra model call.
- [x] A failed `skill` batch returns results with `provisional` true, `planComplete` false and those criteria `searched: false`.
- [x] A failed mandatory `city` batch fails the request. A failed preferred one does not.
- [x] All batches failing gives `SEARCH_AGENT_FAILED`.
- [x] The current matcher's response is unchanged apart from the new field.
