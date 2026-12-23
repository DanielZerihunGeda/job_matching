"""Bounded LangChain tool loop for a single Candidate Search."""

import asyncio
import json
from contextlib import AsyncExitStack

import openai
from langchain.agents import create_agent
from langchain.agents.middleware import wrap_model_call
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_openai import ChatOpenAI
from langsmith import tracing_context

from job_matching.core.config import Settings
from job_matching.db.neo4j_mcp import Neo4jMCP, SearchGraph
from job_matching.domain import ErrorCode, IngestionError
from job_matching.schemas.matching import (
    CandidateMatchRequest,
    CandidateMatchResponse,
    UnsupportedRequirement,
)
from job_matching.services.embeddings import (
    EmbeddingProvider,
    OpenAICompatibleEmbeddingProvider,
)
from job_matching.tracing import DocumentText, set_trace, stage

from .instructions import INSTRUCTIONS
from .ranking import rank
from .tools import SchemaCache, SearchRun

SCHEMA_VERSION = "candidate-search-criteria-v1"
AGENT_VERSION = "candidate-search-agent-v1"


def _messages(messages):
    for message in messages:
        if isinstance(message, HumanMessage):
            yield {"role": "user", "content": DocumentText(message.text)}
        elif isinstance(message, AIMessage):
            yield {"role": "assistant", "tool_calls": message.tool_calls}
        elif isinstance(message, ToolMessage):
            try:
                content = json.loads(message.text)
            except ValueError:
                content = "Invalid tool input"
            yield {"role": "tool", "name": message.name, "content": content}


def _provider_failure(exc: openai.APIError) -> IngestionError:
    if isinstance(exc, openai.APITimeoutError):
        return IngestionError(ErrorCode.LLM_TIMEOUT, True)
    if isinstance(exc, openai.RateLimitError):
        return IngestionError(ErrorCode.LLM_RATE_LIMITED, True)
    if isinstance(exc, openai.APIStatusError) and exc.status_code < 500:
        return IngestionError(ErrorCode.LLM_REQUEST_REJECTED, False)
    return IngestionError(ErrorCode.LLM_UNAVAILABLE, True)


def _middleware(run: SearchRun, model_name: str):
    @wrap_model_call
    async def generate(request, handler):
        if run.calls >= run.settings.search.agent_max_model_calls:
            raise TimeoutError
        run.calls += 1
        choice = "set_criteria" if run.calls == 1 else "required"
        with stage("llm.search_agent", kind="generation", model=model_name) as call:
            if call.capturing:
                call.input(
                    {
                        "system": INSTRUCTIONS,
                        "messages": list(_messages(request.messages)),
                    }
                )
            try:
                response = await handler(
                    request.override(
                        tool_choice=choice,
                        model_settings={"parallel_tool_calls": False},
                    )
                )
            except openai.APIError as exc:
                raise _provider_failure(exc) from None
            message = response.result[0]
            if not isinstance(message, AIMessage) or len(message.tool_calls) != 1:
                raise IngestionError(ErrorCode.LLM_INVALID_OUTPUT, False)
            call.output({"tool_calls": message.tool_calls})
            usage = message.usage_metadata or {}
            call.usage(usage.get("input_tokens"), usage.get("output_tokens"))
            return response

    return generate


class AgentMatcher:
    def __init__(
        self,
        settings: Settings,
        *,
        model: BaseChatModel | None = None,
        graph: SearchGraph | None = None,
        provider: EmbeddingProvider | None = None,
    ):
        self.settings = settings
        self.name = settings.search.agent_model or settings.llm.model
        self.model = model or ChatOpenAI(
            model=self.name,
            api_key=settings.llm.api_key,
            base_url=settings.llm.endpoint.rstrip("/").removesuffix(
                "/chat/completions"
            ),
            temperature=0,
            timeout=settings.llm.timeout_seconds,
            max_retries=0,
        )
        self.graph = graph or Neo4jMCP(
            settings.neo4j, settings.search.agent_query_timeout_seconds
        )
        self.provider = provider or OpenAICompatibleEmbeddingProvider(
            settings.embedding
        )
        self.cache = SchemaCache()

    async def _run(self, run: SearchRun) -> None:
        agent = create_agent(
            self.model,
            run.tools(),
            system_prompt=INSTRUCTIONS,
            middleware=[_middleware(run, self.name)],
        )
        state = {"messages": [HumanMessage(content=run.request.job_description)]}
        limits = self.settings.search
        async with AsyncExitStack() as stack:
            while (
                run.calls < limits.agent_max_model_calls
                and run.queries < limits.agent_max_queries
            ):
                if run.params and run.session is None:
                    run.session = await stack.enter_async_context(self.graph.session())
                state = await agent.ainvoke(state)
                if run.params and not run.criteria:
                    return
                if run.result and run.result.has_score:
                    return

    async def match(self, request: CandidateMatchRequest) -> CandidateMatchResponse:
        run = SearchRun(request, self.settings, self.provider, self.cache)
        with (
            tracing_context(enabled=False),
            stage("matching.agent", kind="chain") as search,
        ):
            set_trace(
                intent_schema_version=SCHEMA_VERSION,
                search_plan_version=AGENT_VERSION,
                llm_model=self.name,
            )
            search.input(DocumentText(request.job_description))
            try:
                async with asyncio.timeout(self.settings.search.agent_timeout_seconds):
                    await self._run(run)
            except TimeoutError:
                pass
            finally:
                search.counts(
                    modelCalls=run.calls, queries=run.queries, attempts=run.attempts
                )
                search.metadata(accepted=run.criteria, rejected=run.rejections)
            if run.result is None and (run.criteria or not run.params):
                raise IngestionError(ErrorCode.SEARCH_AGENT_FAILED, True)
            with stage("matching.score") as scoring:
                result = run.result or rank([], [], request)
                scoring.input(
                    {
                        "criteria": run.criteria,
                        "scoreThreshold": request.score_threshold,
                        "resultLimit": request.result_limit,
                    }
                )
                scoring.metadata(
                    raw_scores=[
                        {
                            "id": r.candidate_id,
                            "scores": {e.criterion_id: e.score for e in r.evidence},
                            "present": [
                                e.criterion_id
                                for e in r.evidence
                                if e.matched is not None
                            ],
                        }
                        for r in run.rows
                    ]
                )
                scoring.output_rows(result.considered)
                scoring.counts(
                    candidatePoolSize=len(run.rows),
                    returnedMatchCount=len(result.matches),
                )
            provisional = bool(result.unmet) or not run.criteria
            outcome = (
                "matched"
                if result.matches
                else "no_matches"
                if run.criteria
                else "no_criteria"
            )
            search.outcome(outcome)
            search.output(
                {
                    "outcome": outcome,
                    "criteria": run.criteria,
                    "rejected": run.rejections,
                }
            )
            return CandidateMatchResponse(
                intent_schema_version=SCHEMA_VERSION,
                search_plan_version=AGENT_VERSION,
                alias_catalog_version="not-used",
                normalizer_version=self.settings.neo4j.normalizer_version,
                plan_complete=not provisional,
                provisional=provisional,
                outcome=outcome,
                criteria=list(run.criteria),
                unresolved_mandatory_requirements=[
                    UnsupportedRequirement(
                        requirement_type="unsupported",
                        source_text=c.observed,
                        raw_value=c.observed,
                        strength=c.strength,
                        reason="not_in_graph",
                    )
                    for c in result.unmet
                ],
                matches=result.matches,
            )
