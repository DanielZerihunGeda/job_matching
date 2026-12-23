# 05 — Agent tools

Status: ready-for-agent
Blocked by: 01, 02, 03, 04

Spec: `.scratch/agentic-candidate-search/spec.md` · ADR: `docs/adr/0005-agent-written-cypher-for-candidate-search.md`

## What to build

Three LangChain tools that share the state of one search.

| Tool | Does |
|---|---|
| `set_criteria(criteria)` | Runs issue 02. Embeds `work` criteria in one batch with the existing provider. Returns ids, parameter names and rejections. |
| `get_schema()` | MCP `get-schema`. Cached in the process for 10 minutes. |
| `read_cypher(query)` | Guard, fill in parameters, MCP `read-cypher` with `omitEmbeddings: true`, remove personal data, check rows. |

- `read_cypher` is refused until criteria are accepted.
- It takes no parameters from the agent. Code supplies them all.
- A result in the row contract must use every Criterion's parameter in its query. This
  stops a query that writes a score as a constant.
- Rows in the contract where nobody passes a threshold are kept as the fallback result,
  and the agent is told it may try again.

## Acceptance criteria

- [ ] A vector never appears in a message to or from the LLM.
- [ ] A query returning whole Candidate nodes reaches the agent without personal data.
- [ ] A guard refusal or a Cypher error returns as a message, not an exception.
- [ ] A contract result that ignores `$c1Terms` is refused.
- [ ] The agent sees 20 rows; ranking gets all of them.
- [ ] Two searches at the same time do not share criteria or results.
