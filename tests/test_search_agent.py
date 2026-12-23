import asyncio
import json
from contextlib import asynccontextmanager

import httpx
import pytest
from langchain_openai import ChatOpenAI
from mcp.types import CallToolResult, TextContent
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from job_matching.core.config import ObservabilitySettings, SearchSettings, Settings
from job_matching.domain import ErrorCode, IngestionError
from job_matching.schemas.matching import CandidateMatchRequest
from job_matching.services.agent_search.agent import AgentMatcher
from job_matching.services.agent_search.instructions import example
from job_matching.tracing import Tracing

SET = ("set_criteria", {"criteria": [{"kind": "skill", "observed": "Python"}]})
BAD = ("read_cypher", {"query": "MATCH (c) RETURN c.email LIMIT 20"})
GOOD = ("read_cypher", {"query": example("skill")})


class Graph:
    def __init__(self, delay=0):
        self.open = False
        self.delay = delay
        self.reads = []

    @asynccontextmanager
    async def session(self):
        self.open = True
        try:
            yield self
        finally:
            self.open = False

    async def call_tool(self, name, arguments):
        if name == "get-schema":
            return CallToolResult(content=[TextContent(type="text", text="Candidate")])
        self.reads.append(arguments["query"])
        await asyncio.sleep(self.delay)
        rows = [
            {
                "candidateId": "one",
                "evidence": [{"criterionId": "c1", "matched": "Python", "score": 1}],
            }
        ]
        return CallToolResult(content=[TextContent(type="text", text=json.dumps(rows))])


def tool_response(i, name, args):
    return httpx.Response(
        200,
        json={
            "id": "test",
            "object": "chat.completion",
            "created": 1,
            "model": "test",
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "tool_calls",
                    "message": {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {
                                "id": f"call_{i}",
                                "type": "function",
                                "function": {
                                    "name": name,
                                    "arguments": json.dumps(args),
                                },
                            }
                        ],
                    },
                }
            ],
            "usage": {
                "prompt_tokens": 10,
                "completion_tokens": 5,
                "total_tokens": 15,
            },
        },
    )


def scripted(*steps, graph=None, inputs=None, **limits):
    calls = iter(enumerate(steps))

    def respond(request):
        i, (name, args) = next(calls)
        data = json.loads(request.content)
        assert [t["function"]["name"] for t in data["tools"]] == [name]
        assert data["parallel_tool_calls"] is False
        assert data["tool_choice"] == (
            {"type": "function", "function": {"name": "set_criteria"}}
            if not i
            else "required"
        )
        if inputs is not None:
            inputs.append(data["messages"])
        return tool_response(i, name, args)

    model = ChatOpenAI(
        api_key="test",
        http_async_client=httpx.AsyncClient(transport=httpx.MockTransport(respond)),
        max_retries=0,
    )
    return AgentMatcher(
        Settings(search=SearchSettings(**limits)), model=model, graph=graph or Graph()
    )


@pytest.mark.parametrize("capture", [True, False])
async def test_refusal_then_success_in_one_masked_trace(capture):
    graph = Graph()
    service = scripted(SET, BAD, GOOD, graph=graph)
    spans = InMemorySpanExporter()
    settings = Settings(
        observability=ObservabilitySettings(
            _env_file=None,
            capture_payloads=capture,
            redaction_key="synthetic",
            trace_sample_ratio=1,
        )
    )
    with Tracing(settings, spans):
        result = await service.match(
            CandidateMatchRequest(
                job_description="Python test@abc.org " + "x" * 2200 + "hidden-tail"
            )
        )
    assert result.outcome == "matched" and result.matches[0].candidate_id == "one"
    assert graph.reads == [GOOD[1]["query"]] and not graph.open
    records = spans.get_finished_spans()
    assert len({s.context.trace_id for s in records}) == 1
    assert [s.name for s in records].count("llm.search_agent") == 3
    (batch,) = [s for s in records if s.name == "matching.batch"]
    assert batch.attributes["attempts"] == 2
    assert batch.attributes["guardRefusals"] == 1
    payload = str([s.attributes for s in records])
    assert ("c.email" in payload) == capture
    assert ("Python" in payload) == capture
    assert "test@abc.org" not in payload and "hidden-tail" not in payload


async def test_limits_are_retryable_and_close_the_session():
    for limits, delay in [
        ({"agent_batch_max_queries": 1}, 0),
        ({"agent_timeout_seconds": 0.3}, 5),
    ]:
        graph = Graph(delay)
        with pytest.raises(IngestionError) as error:
            await scripted(SET, GOOD if delay else BAD, graph=graph, **limits).match(
                CandidateMatchRequest(job_description="Python")
            )
        assert (
            error.value.code == ErrorCode.SEARCH_AGENT_FAILED and error.value.retryable
        )
        assert not graph.open


async def test_no_criteria_after_one_correction():
    result = await scripted(SET, SET).match(
        CandidateMatchRequest(job_description="find")
    )
    assert result.outcome == "no_criteria" and result.provisional and not result.matches


async def test_http_no_matches_stops_after_first_valid_read_and_excludes_raw_evidence():
    from job_matching.main import create_app

    class MissingJava(Graph):
        async def call_tool(self, name, arguments):
            if name == "get-schema":
                return await super().call_tool(name, arguments)
            rows = [
                {
                    "candidateId": "one",
                    "evidence": [
                        {"criterionId": "c1", "matched": "JavaScript", "score": 0.4}
                    ],
                }
            ]
            return CallToolResult(
                content=[TextContent(type="text", text=json.dumps(rows))]
            )

    java = ("set_criteria", {"criteria": [{"kind": "skill", "observed": "Java"}]})
    inputs = []
    service = scripted(java, GOOD, BAD, graph=MissingJava(), inputs=inputs)
    app = create_app(
        Settings(environment="testing", service_credential="test"),
        candidate_matching_service=service,
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.post(
            "/api/v1/candidate-matches",
            headers={"Authorization": "Bearer test"},
            json={"jobDescription": "Java"},
        )
    assert len(inputs) == 2
    assert response.status_code == 200
    public = response.json()
    assert public["intentSchemaVersion"] == "candidate-search-criteria-v2"
    assert public["searchPlanVersion"] == "candidate-search-agent-v2"
    assert public["outcome"] == "no_matches" and public["provisional"]
    assert public["unresolvedMandatoryRequirements"][0]["reason"] == "not_in_graph"
    assert public["criteria"] == [
        {
            "id": "c1",
            "kind": "skill",
            "observed": "Java",
            "strength": "mandatory",
            "threshold": 0.85,
            "weight": 1.0,
            "searched": True,
        }
    ]
    assert "JavaScript" not in response.text and "MATCH" not in response.text


async def test_concurrent_searches_do_not_share_results():
    def respond(request):
        data = json.loads(request.content)
        text = data["messages"][1]["content"]
        step = 1 if data["tools"][0]["function"]["name"] == "set_criteria" else 2
        name, args = (
            ("set_criteria", {"criteria": [{"kind": "skill", "observed": text}]})
            if step == 1
            else GOOD
        )
        return tool_response(step, name, args)

    class ConcurrentGraph(Graph):
        async def call_tool(self, name, arguments):
            if name == "get-schema":
                return await super().call_tool(name, arguments)
            await asyncio.sleep(0)
            value = arguments["params"]["criteria"][0]["terms"][0]
            rows = [
                {
                    "candidateId": value,
                    "evidence": [{"criterionId": "c1", "matched": value, "score": 1}],
                }
            ]
            return CallToolResult(
                content=[TextContent(type="text", text=json.dumps(rows))]
            )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        service = AgentMatcher(
            Settings(),
            model=ChatOpenAI(api_key="test", http_async_client=http, max_retries=0),
            graph=ConcurrentGraph(),
        )
        results = await asyncio.gather(
            *(
                service.match(CandidateMatchRequest(job_description=text))
                for text in ["Python", "Java"]
            )
        )
    assert [result.matches[0].candidate_id for result in results] == ["python", "java"]


@pytest.mark.parametrize(
    "status,code,retryable",
    [
        (429, ErrorCode.LLM_RATE_LIMITED, True),
        (400, ErrorCode.LLM_REQUEST_REJECTED, False),
        (503, ErrorCode.LLM_UNAVAILABLE, True),
    ],
)
async def test_provider_failures_do_not_escape(status, code, retryable):
    def respond(request):
        return httpx.Response(
            status, json={"error": {"message": "private provider error"}}
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        model = ChatOpenAI(api_key="test", http_async_client=client, max_retries=0)
        with pytest.raises(IngestionError) as failure:
            await AgentMatcher(Settings(), model=model).match(
                CandidateMatchRequest(job_description="find")
            )
    assert (failure.value.code, failure.value.retryable) == (code, retryable)
    assert "private" not in str(failure.value)


async def test_response_does_not_expose_contact_data_quoted_as_a_skill():
    call = (
        "set_criteria",
        {"criteria": [{"kind": "skill", "observed": "test@example.org"}]},
    )
    result = await scripted(call, call).match(
        CandidateMatchRequest(job_description="test@example.org")
    )
    assert (
        result.outcome == "no_criteria"
        and "test@example.org" not in result.model_dump_json()
    )


class BatchGraph(Graph):
    def __init__(self, rows):
        super().__init__()
        self.rows = rows
        self.active = self.peak = 0

    async def call_tool(self, name, arguments):
        if name == "get-schema":
            return await super().call_tool(name, arguments)
        params = arguments["params"]
        (criterion,) = params["criteria"]
        self.active += 1
        self.peak = max(self.peak, self.active)
        self.reads.append(params)
        try:
            await asyncio.sleep(0.05)
            scores = self.rows[criterion["id"]]
            if scores is None:
                await asyncio.sleep(30)
            ids = params["candidateIds"]
            rows = [
                {
                    "candidateId": cid,
                    "evidence": [
                        {
                            "criterionId": criterion["id"],
                            "matched": "fact",
                            "score": scores[cid],
                        }
                    ],
                }
                for cid in (ids if ids is not None else list(scores)[:200])
            ]
            return CallToolResult(
                content=[TextContent(type="text", text=json.dumps(rows))]
            )
        finally:
            self.active -= 1


def batched(graph, criteria, calls, *, refuse=None, **limits):
    def respond(request):
        data = json.loads(request.content)
        if data["tools"][0]["function"]["name"] == "set_criteria":
            return tool_response(0, "set_criteria", {"criteria": criteria})
        values = json.loads(data["messages"][1]["content"])
        kind = criteria[int(values[0]["id"][1:]) - 1]["kind"]
        calls.append(kind)
        if kind == refuse and calls.count(kind) == 1:
            return tool_response(len(calls), *BAD)
        return tool_response(len(calls), "read_cypher", {"query": example(kind)})

    model = ChatOpenAI(
        api_key="test",
        http_async_client=httpx.AsyncClient(transport=httpx.MockTransport(respond)),
        max_retries=0,
    )
    return AgentMatcher(
        Settings(search=SearchSettings(**limits)), model=model, graph=graph
    )


async def test_batches_overlap_retry_independently_and_merge_disjoint_rows():
    graph = BatchGraph({"c1": {"a": 1}, "c2": {"b": 1}, "c3": {"a": 0.1}})
    calls = []
    service = batched(
        graph,
        [
            {"kind": "skill", "observed": "Python"},
            {"kind": "industry", "observed": "Banking"},
            {"kind": "language", "observed": "English"},
        ],
        calls,
        refuse="industry",
        agent_batch_concurrency=2,
    )
    result = await service.match(
        CandidateMatchRequest(job_description="Python Banking English")
    )
    assert sorted(calls) == ["industry", "industry", "language", "skill"]
    assert graph.peak == 2 and not graph.active and not graph.open
    assert [m.candidate_id for m in result.matches] == ["a", "b"]
    assert [m.final_score for m in result.matches] == [0.4, 0.3]
    assert all(len(m.structured_signals) == 3 for m in result.matches)


@pytest.mark.parametrize(
    ("failed", "strength"),
    [("skill", "mandatory"), ("city", "mandatory"), ("city", "preferred")],
)
async def test_request_deadline_keeps_completed_batches_except_mandatory_place(
    failed, strength
):
    graph = BatchGraph({"c1": {"a": 1}, "c2": None})
    service = batched(
        graph,
        [
            {"kind": "language", "observed": "English"},
            {"kind": failed, "observed": "Addis", "strength": strength},
        ],
        [],
        agent_timeout_seconds=2.5,
    )
    request = CandidateMatchRequest(job_description="English Addis")
    if failed == "city" and strength == "mandatory":
        with pytest.raises(IngestionError) as failure:
            await service.match(request)
        assert failure.value.code == ErrorCode.SEARCH_AGENT_FAILED
    else:
        result = await service.match(request)
        assert result.provisional and not result.plan_complete
        assert [c.searched for c in result.criteria] == [True, False]
        assert result.matches[0].final_score == pytest.approx(0.75 / 1.75)
        assert [r.reason for r in result.unresolved_mandatory_requirements] == (
            ["not_searched"] if strength == "mandatory" else []
        )
    assert not graph.open and graph.active == 0


@pytest.mark.parametrize("fail_fill", [True, False])
async def test_capped_query_is_reused_before_applying_mandatory_city(fail_fill):
    cities = {f"candidate{i}": 1 for i in range(200 if fail_fill else 250)}
    graph = BatchGraph({"c1": cities, "c2": {"candidate249": 1}})
    calls = []
    service = batched(
        graph,
        [
            {"kind": "city", "observed": "Addis"},
            {"kind": "skill", "observed": "Java"},
        ],
        calls,
        agent_batch_concurrency=1,
    )
    request = CandidateMatchRequest(job_description="Addis Java")
    spans = InMemorySpanExporter()
    settings = Settings(
        observability=ObservabilitySettings(
            _env_file=None,
            trace_sample_ratio=1,
        )
    )
    with Tracing(settings, spans):
        if fail_fill:
            with pytest.raises(IngestionError) as failure:
                await service.match(request)
            assert failure.value.code == ErrorCode.SEARCH_AGENT_FAILED
        else:
            result = await service.match(request)
            assert result.matches[0].candidate_id == "candidate249"
            assert result.matches[0].final_score == 1
    batches = [
        span for span in spans.get_finished_spans() if span.name == "matching.batch"
    ]
    assert sorted(str(span.attributes["outcome"]) for span in batches) == [
        "failed" if fail_fill else "success",
        "success",
    ]
    assert all(
        span.parent is not None
        and span.parent.span_id in {b.context.span_id for b in batches}
        for span in spans.get_finished_spans()
        if span.name == "mcp.read_cypher"
    )
    assert sorted(calls) == ["city", "skill"]
    assert graph.reads[-1]["candidateIds"] == ["candidate249"]


@pytest.mark.parametrize("status,attempts", [(401, 1), (429, 3), (503, 3)])
async def test_only_retryable_provider_failures_consume_batch_retries(status, attempts):
    calls = []

    def respond(request):
        calls.append(request)
        if len(calls) == 1:
            return tool_response(0, *SET)
        if len(calls) == 4:
            return tool_response(3, *GOOD)
        return httpx.Response(status, json={"error": {"message": "unavailable"}})

    graph = Graph()
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        model = ChatOpenAI(api_key="test", http_async_client=client, max_retries=0)
        agent = AgentMatcher(Settings(), model=model, graph=graph)
        request = CandidateMatchRequest(job_description="Python")
        if status == 401:
            with pytest.raises(IngestionError) as failure:
                await agent.match(request)
            assert failure.value.code == ErrorCode.LLM_REQUEST_REJECTED
        else:
            assert (await agent.match(request)).outcome == "matched"
        assert len(calls) == 1 + attempts and not graph.open


async def test_unexpected_tool_name_cannot_bypass_the_batch_attempt_limit():
    calls = []

    def respond(request):
        calls.append(request)
        if len(calls) == 1:
            return tool_response(0, *SET)
        if len(calls) == 2:
            return tool_response(1, "get_schema", {})
        return tool_response(2, *GOOD)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        model = ChatOpenAI(api_key="test", http_async_client=client, max_retries=0)
        agent = AgentMatcher(
            Settings(search=SearchSettings(agent_batch_max_queries=1)),
            model=model,
            graph=Graph(),
        )
        with pytest.raises(IngestionError) as failure:
            await agent.match(CandidateMatchRequest(job_description="Python"))
        assert failure.value.code == ErrorCode.SEARCH_AGENT_FAILED
        assert len(calls) == 2
