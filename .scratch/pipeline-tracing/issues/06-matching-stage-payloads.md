# 06 — Matching stage payloads

Status: ready-for-agent
Blocked by: 02, 03

Spec: `.scratch/pipeline-tracing/spec.md` · ADR: `docs/adr/0003-pipeline-traces-with-payloads-in-langfuse-cloud.md`

## What to build

Give every stage of `POST /api/v1/candidate-matches` its own span with input,
output and versions. A trace should answer both "why did this Candidate qualify
at rank 3?" and "why didn't Candidate X qualify?". Today matching has only the
LLM intent span. The other stages exist only as duration fields in the wide
event (`src/job_matching/services/matching.py:112-126`). Those wide-event fields
stay as they are.

The JD is not persisted anywhere in the system. With capture on, its masked,
truncated copy in Langfuse is a deliberate exception recorded in ADR 0003.
Don't add any other persistence of JD-derived data.

| Stage | Where | Records (when capture is on) |
|---|---|---|
| Intent extraction (generation) | `src/job_matching/services/search_extraction.py:533` | Model, prompt version (`candidate-search-intent-v1`), prompt messages (instructions plain, **JD as document text**), raw response, token usage, validation retries as separate generations. Output: `RawSearchIntent`. |
| Alias resolution | `src/job_matching/services/matching.py:79-91`, `src/job_matching/repositories/matching.py:128` | Per requirement: type, observed value, canonical candidate, resolution status and method. Hand-written Neo4j span around the alias lookup. Output: `ResolvedSearchIntent`. |
| Plan compilation | `src/job_matching/services/search_intent.py:424` | Full `SearchPlan`: hard constraints, structured signals, semantic queries. Also plan completeness, whether it is a **Provisional Plan**, and unresolved mandatory requirements. |
| Eligible Candidates | `src/job_matching/repositories/matching.py:196` | Hard-constraint summary in, Candidate IDs out (count plus IDs). |
| Candidate facts | `src/job_matching/repositories/matching.py:297` | Facts per Candidate, masked through the stage API. |
| Semantic scoring | `src/job_matching/services/matching.py:141`, `src/job_matching/repositories/matching.py:72-105,316` | Path taken (exact if pool ≤ 200, otherwise ANN) and the limit used. A query-embedding generation: model, dimensions, query text, and vector sha256 and norm, **never the raw vector**. Per Candidate: semantic score per query. Hand-written Neo4j span around the vector search. |
| Weighted scoring | `src/job_matching/services/matching.py:166` | **Every Candidate scored, including those below the threshold.** Per-signal scores and weights, total, qualifying yes/no, rank. Also the `score_threshold`, `result_limit`, and which qualifying Candidates were cut by `result_limit`. |

The scoring span must capture the full list **before** the threshold filter and
the `result_limit` slice (`matching.py:104-105`). Recording only what is
returned misses the point.

Trace-level component versions: intent schema version, search plan version
(`candidate-search-plan-v1`), alias catalog version, normalizer version, LLM
model, embedding model, and a hash of the scoring weights. Use a sha256 of a
canonical serialisation, so a weight change shows up as a new version.

Whenever capture is off, every stage still records name, timing, outcome,
counts (pool size, returned matches, requirement counts) and versions.

## Pointers

- Matching service flow: `src/job_matching/services/matching.py:69-139`.
- Request and response schemas: `src/job_matching/schemas/matching.py:202`.
- Bruno request for manual runs:
  `bruno/collections/job-matching/30-candidate-matches/01-match.yml`.
- Domain terms: Candidate Match, Qualifying, Provisional Plan (see `CONTEXT.md`).

## Acceptance criteria

- [ ] An integration test against local Neo4j, seeded with a few Candidates,
  runs a match with capture on. Each stage in the table produced a span with
  the listed fields.
- [ ] The scoring span includes at least one Candidate below the threshold, with
  per-signal scores, and marks it non-qualifying.
- [ ] With `result_limit` smaller than the qualifying count, the span shows
  which qualifying Candidates were cut.
- [ ] A JD with an unresolvable mandatory requirement shows the plan as
  provisional with the unresolved requirement listed.
- [ ] The JD text in the intent generation is truncated to 2,000 characters
  plus a marker, and contact details in it are masked.
- [ ] No span attribute contains a raw embedding vector.
- [ ] Changing a scoring weight changes the scoring-weights hash on the trace.
- [ ] With capture off, the same request gives the same span tree with no
  input or output payloads.

## Comments
