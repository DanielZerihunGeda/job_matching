"""Bounded LangChain tool loop for a single Candidate Search."""

import asyncio
import json

import openai
from langchain.agents import create_agent
from langchain.agents.middleware import wrap_model_call
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.tools import tool
from langchain_openai import ChatOpenAI
from langsmith import tracing_context
from pydantic import SecretStr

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

from .instructions import CRITERIA, instructions
from .ranking import merge_rows
from .tools import BatchRun, SchemaCache, SearchRun

SCHEMA_VERSION = "candidate-search-criteria-v2"
AGENT_VERSION = "candidate-search-agent-v2"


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


def _middleware(run: SearchRun | BatchRun, model_name: str, prompt: str):
    criteria = isinstance(run, SearchRun)
    expected = "set_criteria" if criteria else "read_cypher"
    attempts = (
        2
        if isinstance(run, SearchRun)
        else run.search.settings.search.agent_batch_max_queries
    )

    @wrap_model_call
    async def generate(request, handler):
        # LangChain may re-enter the model for a malformed tool call within
        # a single ainvoke. Bound generations at the provider boundary too.
        if run.calls >= attempts:
            raise IngestionError(ErrorCode.SEARCH_AGENT_FAILED, True)
        run.calls += 1
        choice = "set_criteria" if criteria and run.calls == 1 else "required"
        with stage("llm.search_agent", kind="generation", model=model_name) as call:
            if call.capturing:
                call.input(
                    {
                        "system": prompt,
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
            if message.tool_calls[0]["name"] != expected:
                raise IngestionError(ErrorCode.LLM_INVALID_OUTPUT, False)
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
            api_key=settings.llm.api_key or SecretStr("local"),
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

    async def _criteria(self, run: SearchRun) -> None:
        agent = create_agent(
            self.model,
            [tool(run.set_criteria, return_direct=True)],
            system_prompt=CRITERIA,
            middleware=[_middleware(run, self.name, CRITERIA)],
        )
        state = {"messages": [HumanMessage(content=run.request.job_description)]}
        for _ in range(2):
            state = await agent.ainvoke(state)
            if run.ready:
                return
        raise IngestionError(ErrorCode.SEARCH_AGENT_FAILED, True)

    async def _generate(self, run: BatchRun, schema: dict) -> None:
        batch = run.batch
        prompt = instructions(batch.kind, schema)
        agent = create_agent(
            self.model,
            [tool(run.read_cypher, return_direct=True)],
            system_prompt=prompt,
            middleware=[_middleware(run, self.name, prompt)],
        )
        values = [{"id": c.id, "terms": c.terms} for c in batch.criteria]
        state = {"messages": [HumanMessage(content=json.dumps(values))]}
        while run.calls < self.settings.search.agent_batch_max_queries:
            try:
                state = await agent.ainvoke(state)
            except IngestionError as exc:
                if exc.code == ErrorCode.LLM_REQUEST_REJECTED:
                    raise
                continue
            if run.query is not None:
                return

    async def _batch(
        self, run: BatchRun, schema: dict, limit: asyncio.Semaphore
    ) -> None:
        with stage("matching.batch", kind="chain") as span:
            span.metadata(
                kind=run.batch.kind, criterionIds=[c.id for c in run.batch.criteria]
            )
            try:
                async with (
                    limit,
                    asyncio.timeout(self.settings.search.agent_batch_timeout_seconds),
                ):
                    await self._generate(run, schema)
                span.outcome("success" if run.query is not None else "failed")
            except TimeoutError:
                span.outcome("timeout")
            finally:
                span.counts(attempts=run.calls, guardRefusals=run.refusals)

    async def _run(self, run: SearchRun) -> None:
        await self._criteria(run)
        if not run.criteria:
            return
        limit = asyncio.Semaphore(self.settings.search.agent_batch_concurrency)
        async with self.graph.session() as session:
            run.session = session
            schema = await run.get_schema()
            try:
                async with asyncio.TaskGroup() as tasks:
                    for batch in run.runs:
                        tasks.create_task(self._batch(batch, schema, limit))
            except* IngestionError as errors:
                raise errors.exceptions[0] from None
            pool = run.pool()
            async with asyncio.TaskGroup() as tasks:
                for batch in run.runs:
                    if batch.missing(pool):
                        tasks.create_task(batch.fill_gaps(pool, limit))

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
                pool = run.pool()
                for batch in run.runs:
                    if batch.missing(pool):
                        batch.query = None
                        batch.rows.clear()
                    for criterion in batch.batch.criteria:
                        criterion.searched = batch.query is not None
                search.counts(
                    modelCalls=run.calls + sum(b.calls for b in run.runs),
                    queries=sum(b.queries for b in run.runs),
                    attempts=run.attempts,
                )
                search.metadata(accepted=run.criteria, rejected=run.rejections)
            failed = [c for c in run.criteria if not c.searched]
            if (
                not run.ready
                or (run.criteria and len(failed) == len(run.criteria))
                or any(
                    c.kind in {"city", "country"} and c.strength == "mandatory"
                    for c in failed
                )
            ):
                raise IngestionError(ErrorCode.SEARCH_AGENT_FAILED, True)
            result = run.score(merge_rows([b.rows for b in run.runs], run.criteria))
            provisional = bool(result.unmet or failed) or not run.criteria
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
                        reason="not_in_graph" if c.searched else "not_searched",
                    )
                    for c in result.unmet
                ],
                matches=result.matches,
            )
