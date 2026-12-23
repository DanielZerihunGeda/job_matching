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
from job_matching.services.agent_search.guard import guard_query
from job_matching.services.agent_search.instructions import EXAMPLE
from job_matching.tracing import Tracing

SET = ("set_criteria", {"criteria": [{"kind": "skill", "observed": "Python"}]})
SCHEMA = ("get_schema", {})
BAD = ("read_cypher", {"query": "MATCH (c) RETURN c.email LIMIT 20"})
GOOD = ("read_cypher", {"query": "MATCH (c) RETURN c, $c1Terms LIMIT 20"})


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


def scripted(*steps, graph=None, **limits):
    calls = iter(enumerate(steps))

    def respond(request):
        i, (name, args) = next(calls)
        data = json.loads(request.content)
        assert data["parallel_tool_calls"] is False
        assert data["tool_choice"] == (
            {"type": "function", "function": {"name": "set_criteria"}}
            if not i
            else "required"
        )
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

    model = ChatOpenAI(
        api_key="test",
        http_async_client=httpx.AsyncClient(transport=httpx.MockTransport(respond)),
        max_retries=0,
    )
    return AgentMatcher(
        Settings(search=SearchSettings(**limits)), model=model, graph=graph or Graph()
    )


def test_instruction_example_passes_guard():
    assert guard_query(EXAMPLE) == {
        "c1Terms",
        "c2Vector",
        "c3Years",
        "wordScore",
        "embeddingModel",
    }


@pytest.mark.parametrize("capture", [True, False])
async def test_refusal_then_success_in_one_masked_trace(capture):
    graph = Graph()
    service = scripted(SET, SCHEMA, BAD, GOOD, graph=graph)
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
    assert [s.name for s in records].count("llm.search_agent") == 4
    payload = str([s.attributes for s in records])
    assert ("c.email" in payload) == capture
    assert ("Python" in payload) == capture
    assert "test@abc.org" not in payload and "hidden-tail" not in payload


async def test_limits_are_retryable_and_close_the_session():
    for limits, delay in [
        ({"agent_max_queries": 1}, 0),
        ({"agent_timeout_seconds": 0.3}, 5),
    ]:
        graph = Graph(delay)
        with pytest.raises(IngestionError) as error:
            await scripted(
                SET, SCHEMA, GOOD if delay else BAD, graph=graph, **limits
            ).match(CandidateMatchRequest(job_description="Python"))
        assert (
            error.value.code == ErrorCode.SEARCH_AGENT_FAILED and error.value.retryable
        )
        assert not graph.open


async def test_no_criteria_after_one_correction():
    result = await scripted(SET, SET).match(
        CandidateMatchRequest(job_description="find")
    )
    assert result.outcome == "no_criteria" and result.provisional and not result.matches


async def test_http_fallback_is_provisional_and_excludes_raw_evidence():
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
    service = scripted(
        java, SCHEMA, GOOD, BAD, graph=MissingJava(), agent_max_queries=2
    )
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
    assert response.status_code == 200
    public = response.json()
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
        }
    ]
    assert "JavaScript" not in response.text and "MATCH" not in response.text


async def test_concurrent_searches_do_not_share_results():
    def respond(request):
        data = json.loads(request.content)
        text = data["messages"][1]["content"]
        step = len(data["messages"]) // 2
        name, args = [
            ("set_criteria", {"criteria": [{"kind": "skill", "observed": text}]}),
            SCHEMA,
            GOOD,
        ][step - 1]
        return httpx.Response(
            200,
            json={
                "id": "test",
                "model": "test",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "tool_calls",
                        "message": {
                            "role": "assistant",
                            "tool_calls": [
                                {
                                    "id": f"call_{step}",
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
            },
        )

    class ConcurrentGraph(Graph):
        async def call_tool(self, name, arguments):
            if name == "get-schema":
                return await super().call_tool(name, arguments)
            await asyncio.sleep(0)
            value = arguments["params"]["c1Terms"][0]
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
