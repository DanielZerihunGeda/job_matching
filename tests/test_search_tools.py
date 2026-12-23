import json

from langchain_core.tools import tool
from mcp.types import CallToolResult, TextContent

from job_matching.core.config import Settings
from job_matching.schemas.matching import CandidateMatchRequest
from job_matching.services.agent_search.instructions import example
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


async def test_tools_keep_vectors_private_and_rank_all_rows_without_sending_them_back():
    rows = [
        {
            "candidateId": str(i),
            "evidence": [{"criterionId": "c1", "score": i / 30, "matched": "work"}],
        }
        for i in range(31)
    ]
    session = Session(
        {"Candidate": "schema"},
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
    assert "error" in await run.get_schema()
    reply = await tool(run.set_criteria).ainvoke(
        {"criteria": [{"kind": "work", "observed": "Payments"}]}
    )
    assert reply["accepted"] == ["c1"] and "0.123456789" not in str(reply)
    assert "schema" in await run.get_schema()
    (batch,) = run.runs
    read = tool(batch.read_cypher)
    query = example("work")
    malformed = await read.ainvoke({"query": query})
    assert "error" in malformed and "private" not in str(malformed)
    assert "error" in await read.ainvoke({"query": query})
    assert await read.ainvoke({"query": query}) == {"accepted": True}
    assert run.score(list(batch.rows.values())).matches[0].candidate_id == "30"
    assert session.requests[-1][1]["omitEmbeddings"] is True
    assert len(session.requests[-1][1]["params"]["criteria"][0]["vector"]) == 1536


async def test_single_correction_preserves_valid_criteria_and_reuses_only_schema():
    cache = SchemaCache()
    first = SearchRun(
        CandidateMatchRequest(job_description="Python"), Settings(), Provider(), cache
    )
    first.session = Session({"Skill": {"name": "string"}})
    submit = tool(first.set_criteria)
    mixed = {
        "criteria": [
            {"kind": "skill", "observed": "Java"},
            {"kind": "skill", "observed": "Python"},
        ]
    }
    assert "Java" in (await submit.ainvoke(mixed))["rejected"][0]
    assert "error" in await first.get_schema()
    accepted = (await submit.ainvoke(mixed))["accepted"]
    assert accepted == ["c1"]
    assert "error" in await submit.ainvoke({"criteria": []})
    original = await first.get_schema()
    second = SearchRun(
        CandidateMatchRequest(job_description="Java"), Settings(), Provider(), cache
    )
    second.session = Session()
    await tool(second.set_criteria).ainvoke(
        {"criteria": [{"kind": "skill", "observed": "Java"}]}
    )
    assert await second.get_schema() == original
    assert second.runs[0].batch.params["criteria"] == [{"id": "c1", "terms": ["java"]}]


async def test_work_requirements_share_one_embedding_request_and_keep_input_order():
    class Embeddings:
        async def embed(self, texts):
            assert texts == ["match payments", "validate invoices"]
            return [[x] * 1536 for x in (0.1, 0.2)]

    run = SearchRun(
        CandidateMatchRequest(
            job_description="Match payments using SQL and validate invoices"
        ),
        Settings(),
        Embeddings(),
        SchemaCache(),
    )
    reply = await tool(run.set_criteria).ainvoke(
        {
            "criteria": [
                {"kind": "work", "observed": "Match payments"},
                {"kind": "skill", "observed": "SQL"},
                {"kind": "work", "observed": "validate invoices"},
            ]
        }
    )
    assert reply["accepted"] == ["c1", "c2", "c3"]
    work, skill = run.runs
    assert [(c["id"], c["vector"][0]) for c in work.batch.params["criteria"]] == [
        ("c1", 0.1),
        ("c3", 0.2),
    ]
    assert skill.batch.params["criteria"] == [{"id": "c2", "terms": ["sql"]}]
