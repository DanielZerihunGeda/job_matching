# 13 — One agent run per batch

Status: ready-for-agent
Blocked by: 11, 12

Spec: `.scratch/agentic-candidate-search/spec.md` · ADR: `docs/adr/0006-one-query-per-criterion-kind.md`

## What to build

Replace the single tool loop with one criteria step, then one short agent run per batch.

- **Criteria step.** As today, with `set_criteria` as its only tool.
- **Schema.** Code reads it through the MCP service, uses the existing cache, and puts it
  in the batch instructions. The `get_schema` tool goes away.
- **Batch run.** Each has its own conversation: shared rules, the schema, its row of the
  path table, the example for its kind, and the ids and terms of its criteria. It has
  one tool, `read_cypher`.
- **Ending.** A batch ends at the first query that returns valid rows, even if nobody
  passes a threshold.
- **Correcting.** A refusal or error goes back to that batch only. A rate limit, timeout
  or unavailable provider uses up one of its three attempts. A rejected request (such as
  a wrong API key) ends the search at once.
- **Running together.** Up to `SEARCH_AGENT_BATCH_CONCURRENCY` batches at a time, sharing
  one MCP session. One failed batch does not cancel the others.
- **Time.** When the total time ends, stop unfinished batches and keep the finished ones.
- **Traces.** One `matching.batch` stage per batch, inside `matching.agent`, with kind,
  criterion ids, attempts, outcome and guard refusals. Masking follows ADR 0003.
- Remove `SEARCH_AGENT_MAX_MODEL_CALLS`, `SEARCH_AGENT_MAX_QUERIES` and the old
  parameters.

## Acceptance criteria

- [ ] An example for each of the 11 kinds passes the guard and runs on a test graph.
- [ ] With a scripted model: a refused `industry` query is corrected without any new call for `skill`.
- [ ] With a scripted model: batches overlap in time, and never more than the limit.
- [ ] With a scripted model: one batch that never finishes leaves the others' results intact.
- [ ] A valid query in which nobody passes is not repeated.
- [ ] After a timeout, no task or MCP session is left open.
- [ ] A trace shows which batch was slow or refused without reading the full queries.
