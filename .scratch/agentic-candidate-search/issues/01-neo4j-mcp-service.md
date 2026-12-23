# 01 — Neo4j MCP service, dependencies and connection

Status: ready-for-agent
Blocked by: —

Spec: `.scratch/agentic-candidate-search/spec.md` · ADR: `docs/adr/0005-agent-written-cypher-for-candidate-search.md`

## What to build

- **Compose service** `neo4j-mcp`, image `neo4j/mcp:v2.2.0`, on the `backend` network
  only, with no published port. Settings confirmed in a live test:

  | Variable | Value |
  |---|---|
  | `NEO4J_MCP_TRANSPORT_MODE` | `http` |
  | `NEO4J_MCP_HTTP_HOST`, `NEO4J_MCP_HTTP_PORT` | `0.0.0.0`, `8000` |
  | `NEO4J_MCP_HTTP_ALLOWED_URIS` | `neo4j:7687`. Required: the server exits without it |
  | `NEO4J_MCP_READ_ONLY` | `true` |
  | `NEO4J_MCP_TOOLS` | `get-schema,read-cypher` |
  | `NEO4J_MCP_TELEMETRY` | `false` |
  | `NEO4J_MCP_REQUEST_TIMEOUT` | `30s` |

  The image has no shell, so it cannot run a shell health check. The API must start
  without it.
- **Dependencies.** `langchain>=1.7,<2`, `langchain-openai>=1.8,<2`,
  `langchain-mcp-adapters>=0.3.2,<0.4`. Raise `uvicorn` from `0.30.6` to `0.31.1`:
  every `mcp` version the adapter needs requires it. Version 0.3.0 of the adapter
  installs with the old pin but fails on import.
- **Connection** in `src/job_matching/db/neo4j_mcp.py`. URL
  `{NEO4J_MCP_URL}/db/{database}/mcp`, with the headers `Authorization: Basic …`,
  `X-Neo4j-MCP-URI`, `X-Neo4j-MCP-ReadOnly: true` and `X-Neo4j-MCP-Request-Timeout`.
  Open one session per search and reuse it for every call in that search.
- Keep errors apart from results using the MCP result's error flag. The adapter's tool
  wrapper returns errors as ordinary text.
- Set `LANGSMITH_TRACING=false` for the API, so LangChain sends nothing to LangSmith.

## Acceptance criteria

- [ ] The API image builds, and `langchain_mcp_adapters.client` imports in it.
- [ ] `get-schema` and `read-cypher` work against the compose graph. A write is refused.
- [ ] A 1,536-number vector passed as a parameter works in `vector.similarity.cosine`.
- [ ] The service has no host port, and a connection to any other database is refused.
- [ ] With the service stopped, the API starts and the current matcher still works.
- [ ] A failed connection becomes a retryable `NEO4J_UNAVAILABLE`, with no credentials in logs.
