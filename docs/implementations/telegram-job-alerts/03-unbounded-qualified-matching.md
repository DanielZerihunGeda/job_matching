# Express "every qualifying candidate" in the matcher

## Objective
Add a matching path that returns every Qualifying Candidate rather than a truncated top-N, refuses to act on a Provisional Plan, and fails loudly instead of alerting an arbitrary subset when the candidate pool exceeds its bound.

## Source traceability
- Glossary: `CONTEXT.md` — Qualifying, Provisional Plan, Candidate Match.
- Existing behaviour: `src/job_matching/services/matching.py`, `src/job_matching/repositories/matching.py`.

## Scope
- A distinct service method for alert-path matching, separate from the recruiter query path.
- A configured alert threshold and evidence-coverage floor.
- Explicit capacity failure and provisional-plan refusal on the alert path only.

## Non-goals
- Do not change `CandidateMatchRequest`, `CandidateMatchResponse`, or the `result_limit` ceiling of 100. The recruiter contract is unchanged.
- Do not change the meaning of `provisional` for existing callers.
- Do not weaken or remove `SEARCH_CAPACITY_EXCEEDED`.

## Interfaces and contracts
- `CandidateMatchingService.match_all_qualified(...)` returns every candidate at or above both the score threshold and the coverage floor, ordered as `match()` orders, with no truncation.
- The alert path raises rather than returning when the compiled plan is incomplete. A Provisional Plan is never a basis for a Job Alert.
- The alert path raises rather than returning when the eligible pool exceeds `candidate_set_limit`. It must not alert a partial pool.
- `match()` retains its current behaviour in every respect, including returning provisional responses with matches attached.

## Dependencies
- Depends on: nothing in this feature; may be built in parallel with `01`.
- Enables: `04-job-alert-and-search-api.md`, `06-alert-dispatch-worker.md`.

## Applicable skills
- `neo4j-cypher-skill`: bounded retrieval and scoring queries.
- `logging-best-practices`: stage timings and pool-size telemetry.

## Implementation requirements
1. Factor the shared work — extraction, alias resolution, plan compilation, retrieval, semantic scoring, scoring — so both paths use one implementation and differ only in gating and truncation.
2. Apply the score threshold and the evidence-coverage floor as two independent filters. A candidate scoring well on very little evidence must not qualify.
3. Refuse a Provisional Plan on the alert path before any retrieval work, and surface which mandatory requirements were unresolved so the refusal is actionable.
4. Let `SEARCH_CAPACITY_EXCEEDED` propagate on the alert path. Do not catch, truncate, or degrade it.
5. Scoring an unbounded pool must not hold the whole result set in memory beyond what `candidate_facts` already requires; return results in a form the caller can materialise incrementally.
6. Record the threshold and coverage floor actually applied, for persistence by the caller.

## Configuration and compatibility
- Add `SEARCH_ALERT_THRESHOLD` defaulting to `0.6` and `SEARCH_ALERT_COVERAGE_FLOOR` to `SearchSettings`, both bounded to `[0, 1]`.
- Note in the settings documentation that a fixed threshold is stricter on specific job descriptions than on vague ones, because `final_score` is normalised across all plan signals.

## Observability and security
- Emit qualifying count alongside the existing pool-size and stage-timing fields.
- Count alert-path refusals separately by reason: provisional plan, capacity exceeded.
- Histogram the score distribution of scored candidates, so the configured threshold can be tuned from observed data rather than guessed.

## Verification
- Tests proving the recruiter path is byte-for-byte unchanged, including provisional responses.
- Tests proving the alert path refuses a provisional plan and an oversized pool.
- Tests proving the coverage floor excludes a high-scoring, low-evidence candidate.
- A test proving qualifying counts above 100 are returned in full.

## Acceptance criteria
- The alert path can return thousands of qualifying candidates, and refuses rather than guesses whenever the plan or the pool is unsound.
