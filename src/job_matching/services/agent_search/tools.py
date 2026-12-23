"""One search owns its criteria, parameter values, graph session and results."""

import asyncio
import json
from dataclasses import dataclass
from time import monotonic
from typing import Any

from langchain_core.tools import BaseTool, tool
from mcp.types import TextContent

from job_matching.core.config import Settings
from job_matching.db.neo4j_mcp import GraphSession
from job_matching.domain import ErrorCode, IngestionError
from job_matching.schemas.matching import CandidateMatchRequest
from job_matching.services.embeddings import (
    EmbeddingProvider,
    embedding_input,
    embedding_output,
)
from job_matching.tracing import stage

from .criteria import ProposedCriterion, SearchCriterion, accept_criteria
from .guard import PRIVATE_FIELDS, guard_query
from .ranking import Ranking, Row, check_rows, rank


@dataclass
class SchemaCache:
    value: Any = None
    expires: float = 0


def _public(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            k: _public(v)
            for k, v in value.items()
            if k.lower() not in PRIVATE_FIELDS | {"embedding", "vector"}
        }
    if isinstance(value, list):
        if len(value) >= 128 and all(isinstance(v, (float, int)) for v in value):
            return "[omitted]"
        return [_public(v) for v in value]
    return value


class SearchRun:
    def __init__(
        self,
        request: CandidateMatchRequest,
        settings: Settings,
        provider: EmbeddingProvider,
        cache: SchemaCache,
    ):
        self.request = request
        self.settings = settings
        self.provider = provider
        self.cache = cache
        self.session: GraphSession | None = None
        self.criteria: list[SearchCriterion] = []
        self.rejections: list[str] = []
        self.attempts = 0
        self.schema_read = False
        self.queries = 0
        self.calls = 0
        self.params: dict[str, Any] = {}
        self.rows: list[Row] = []
        self.result: Ranking | None = None

    def tools(self) -> list[BaseTool]:
        # Return control after each tool so no extra generation can rewrite graph rows.
        return [
            tool(f, return_direct=True)
            for f in (self.set_criteria, self.get_schema, self.read_cypher)
        ]

    async def set_criteria(self, criteria: list[ProposedCriterion]) -> dict:
        """Submit all quoted criteria together. Resubmit the full list once if rejected."""
        if self.attempts >= 2 or self.params:
            return {"error": "Criteria are final. Use get_schema and read_cypher."}
        self.attempts += 1
        self.criteria, errors = accept_criteria(
            self.request.job_description, criteria, self.settings.search
        )
        self.rejections.extend(errors)
        if errors and self.attempts == 1:
            return {
                "rejected": errors,
                "retry": "Resubmit the full corrected list once.",
            }
        work = [c.terms[0] for c in self.criteria if c.kind == "work"]
        vectors = []
        if work:
            config = self.settings.embedding
            with stage(
                "embedding.query", kind="generation", model=config.model
            ) as call:
                embedding_input(call, config, work)
                vectors = await self.provider.embed(work)
                if len(vectors) != len(work) or any(
                    len(v) != config.dimensions for v in vectors
                ):
                    raise IngestionError(ErrorCode.EMBEDDING_INVALID_RESPONSE, True)
                embedding_output(call, vectors)
        embeddings = iter(vectors)
        for c in self.criteria:
            self.params[c.parameter] = (
                next(embeddings) if c.kind == "work" else c.minimum_years or c.terms
            )
        self.params.update(
            wordScore=self.settings.search.word_match_score,
            embeddingModel=self.settings.embedding.model,
        )
        return {
            "accepted": [
                {
                    "id": c.id,
                    "kind": c.kind,
                    "observed": c.observed,
                    "parameter": "$" + c.parameter,
                }
                for c in self.criteria
            ],
            "rejected": errors,
        }

    async def _call(self, name: str, arguments: dict) -> Any:
        if self.session is None:
            raise ValueError("Submit valid criteria first")
        try:
            async with asyncio.timeout(
                self.settings.search.agent_query_timeout_seconds
            ):
                result = await self.session.call_tool(name, arguments)
        except TimeoutError:
            raise
        except Exception:
            raise IngestionError(ErrorCode.NEO4J_UNAVAILABLE, True) from None
        if result.isError:
            # Provider diagnostics can echo parameters, including vectors.
            raise ValueError(
                "Neo4j rejected the query. Check syntax, labels and property types against the schema."
            )
        text = "\n".join(
            block.text for block in result.content if isinstance(block, TextContent)
        )
        try:
            return _public(json.loads(text))
        except json.JSONDecodeError:
            if name == "get-schema":
                return text
            raise ValueError("Expected a JSON array of records") from None

    async def get_schema(self) -> dict:
        """Read the graph schema before composing a query."""
        if not self.criteria or not self.params:
            return {"error": "Submit valid criteria first"}
        with stage("mcp.get_schema", kind="retriever") as call:
            cached = monotonic() < self.cache.expires
            call.counts(cacheHit=int(cached))
            if not cached:
                try:
                    self.cache.value = await self._call("get-schema", {})
                except ValueError:
                    raise IngestionError(ErrorCode.NEO4J_UNAVAILABLE, True) from None
                self.cache.expires = monotonic() + 600
            self.schema_read = True
            call.output(self.cache.value)
            return {"schema": self.cache.value}

    async def read_cypher(self, query: str) -> dict:
        """Submit one bounded read query using the assigned $parameters. Supply no values."""
        with stage("mcp.read_cypher", kind="retriever") as call:
            call.input({"query": query})
            self.queries += 1
            verdict = "refused"
            preview = []
            try:
                if not self.params or not self.criteria:
                    raise ValueError("Set criteria before querying")
                if not self.schema_read:
                    raise ValueError("Call get_schema before reading the graph")
                if self.queries > self.settings.search.agent_max_queries:
                    raise ValueError("Query limit reached")
                used = guard_query(query)
                missing = {c.parameter for c in self.criteria} - used
                if missing:
                    raise ValueError(
                        "Use all criterion parameters including "
                        + ", ".join(sorted(missing))
                    )
                if used - self.params.keys():
                    raise ValueError(
                        "Use only the assigned parameters, $wordScore and $embeddingModel"
                    )
                verdict = "allowed"
                data = await self._call(
                    "read-cypher",
                    {"query": query, "params": self.params, "omitEmbeddings": True},
                )
                if isinstance(data, list):
                    preview = data[:20]
                    call.counts(rowCount=len(data))
                rows = check_rows(data, self.criteria)
            except ValueError as exc:
                call.outcome("refused" if verdict == "refused" else "error")
                call.output({"guard": verdict, "error": str(exc)})
                return {"error": str(exc), "rows": preview}
            call.output({"guard": verdict, "rowCount": len(rows)})
        self.rows = rows
        self.result = self.score(rows)
        if not self.result.has_score:
            return {
                "rows": preview,
                "retry": "Nobody passed. Check paths and retry without changing criteria.",
            }
        return {"rows": preview}

    def score(self, rows: list[Row]) -> Ranking:
        with stage("matching.score") as scoring:
            result = rank(rows, self.criteria, self.request)
            scoring.input(
                {
                    "criteria": self.criteria,
                    "scoreThreshold": self.request.score_threshold,
                    "resultLimit": self.request.result_limit,
                }
            )
            scoring.metadata(
                raw_scores=[
                    {
                        "id": r.candidate_id,
                        "scores": {e.criterion_id: e.score for e in r.evidence},
                        "present": [
                            e.criterion_id for e in r.evidence if e.matched is not None
                        ],
                    }
                    for r in rows
                ]
            )
            scoring.output_rows(result.considered)
            scoring.counts(
                candidatePoolSize=len(rows),
                returnedMatchCount=len(result.matches),
            )
        return result
