import json

import pytest
from mcp.types import CallToolResult, TextContent

from job_matching.core.config import Settings
from job_matching.schemas.matching import CandidateMatchRequest
from job_matching.services.agent_search.tools import SchemaCache, SearchRun


class Session:
    def __init__(self, *results):
        self.results = iter(results)
        self.requests = []

    async def call_tool(self, name, arguments):
        self.requests.append((name, arguments))
        data = next(self.results)
        return CallToolResult(
            content=[TextContent(type="text", text=json.dumps(data))],
            isError=data == "error",
        )


class Provider:
    async def embed(self, texts):
        assert texts == ["payments"]
        return [[0.123456789] * 1536]


@pytest.mark.asyncio
async def test_tools_keep_vectors_private_and_rank_beyond_preview():
    rows = [
        {
            "candidateId": str(i),
            "evidence": [{"criterionId": "c1", "score": i / 30, "matched": "work"}],
        }
        for i in range(31)
    ]
    session = Session(
        [{"c": {"fullName": "private", "phone": "123", "candidateId": "foo"}}],
        "error",
        rows,
    )
    run = SearchRun(
        CandidateMatchRequest(job_description="Payments"),
        Settings(),
        Provider(),
        SchemaCache(),
    )
    run.session = session
    set_criteria, schema, read = run.tools()
    query = "MATCH (p:Project) RETURN vector.similarity.cosine(p.embedding,$c1Vector) AS score LIMIT 200"
    assert "error" in await read.ainvoke({"query": query})
    reply = await set_criteria.ainvoke(
        {"criteria": [{"kind": "work", "observed": "Payments"}]}
    )
    assert "c1Vector" in str(reply) and "0.123456789" not in str(reply)
    assert "error" in await read.ainvoke({"query": "RETURN '$c1Vector' LIMIT 1"})
    preview = await read.ainvoke({"query": query})
    assert preview["rows"] == [{"c": {"candidateId": "foo"}}]
    assert "error" in await read.ainvoke({"query": query})
    reply = await read.ainvoke({"query": query})
    assert len(reply["rows"]) == 20
    assert run.result is not None
    assert run.result.matches[0].candidate_id == "30"
    assert session.requests[-1][1]["omitEmbeddings"] is True
    assert len(session.requests[-1][1]["params"]["c1Vector"]) == 1536
