"""Opt in with TEST_NEO4J_MCP_URL pointing to the disposable evaluation stack."""

import json
import os

import pytest
from mcp.types import TextContent

from job_matching.core.config import EmbeddingSettings, Neo4jSettings
from job_matching.db.neo4j_mcp import Neo4jMCP
from job_matching.domain import ErrorCode, IngestionError
from job_matching.services.agent_search.instructions import EXAMPLE

URL = os.getenv("TEST_NEO4J_MCP_URL", "")
pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not URL, reason="Requires the synthetic search graph"),
]


async def test_read_only_example_with_real_parameters():
    settings = Neo4jSettings(mcp_url=URL)
    async with Neo4jMCP(settings, 10).session() as session:
        result = await session.call_tool("get-schema", {})
        assert isinstance(result.content[0], TextContent)
        assert not result.isError and "Candidate" in result.content[0].text
        params = {
            "c1Terms": ["java"],
            "c2Vector": [1.0] * 1536,
            "c3Years": 4,
            "wordScore": 0.85,
            "embeddingModel": EmbeddingSettings().model,
        }
        result = await session.call_tool(
            "read-cypher", {"query": EXAMPLE, "params": params, "omitEmbeddings": True}
        )
        assert isinstance(result.content[0], TextContent)
        assert not result.isError
        rows = json.loads(result.content[0].text)
        assert len(rows) == 15
        evidence = next(row["evidence"] for row in rows if row["candidateId"] == "a")
        assert (
            evidence[0]["score"] == 1
            and evidence[1]["score"] > 0
            and evidence[2]["matched"] == "5"
        )
        assert (
            await session.call_tool(
                "read-cypher", {"query": "MATCH (n) WHERE false SET n.example = 0"}
            )
        ).isError


async def test_other_graph_target_is_refused():
    graph = Neo4jMCP(Neo4jSettings(mcp_url=URL, uri="bolt://other:7687"), 10)
    with pytest.raises(IngestionError) as error:
        async with graph.session():
            raise AssertionError("unexpected connection")
    assert error.value.code == ErrorCode.NEO4J_UNAVAILABLE
