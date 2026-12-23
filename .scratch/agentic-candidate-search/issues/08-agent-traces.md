# 08 — Agent traces

Status: ready-for-agent
Blocked by: 06

Spec: `.scratch/agentic-candidate-search/spec.md` · ADR: `docs/adr/0005-agent-written-cypher-for-candidate-search.md`

## What to build

Trace the agent through the stage API (`job_matching.tracing.stage`), not LangChain's
Langfuse callback, which would skip the masking required by ADR 0003.

| Span | Shows |
|---|---|
| `matching.agent` | Criteria accepted and rejected, number of attempts, outcome |
| `llm.search_agent` | One per model call: messages, tool calls, tokens |
| `embedding.query` | As today |
| `mcp.get_schema` | Whether the cache was used |
| `mcp.read_cypher` | The query, the guard's verdict, row count, error |
| `matching.score` | Every Candidate considered, as today |

Send values as objects, not as JSON inside strings, so Langfuse can show them as a tree.

## Acceptance criteria

- [ ] One search is one trace, with every generated query visible, including refused ones.
- [ ] With `OBSERVABILITY_CAPTURE_PAYLOADS=false`, no query, criteria or text is exported.
- [ ] The Job Description is masked and cut at 2,000 characters.
- [ ] No vector appears in a span.
