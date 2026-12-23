"""One search owns its criteria, parameter values, graph session and results."""

import asyncio
import json
from dataclasses import dataclass
from time import monotonic
from typing import Any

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

from .batches import Batch, batches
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
        self.calls = 0
        self.ready = False
        self.runs: list[BatchRun] = []

    async def set_criteria(self, criteria: list[ProposedCriterion]) -> dict:
        """Submit all quoted criteria together. Resubmit the full list once if rejected."""
        if self.attempts >= 2 or self.ready:
            return {"error": "Criteria are final."}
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
        self.runs = [
            BatchRun(self, batch)
            for batch in batches(self.criteria, vectors, self.settings)
        ]
        self.ready = True
        return {"accepted": [c.id for c in self.criteria], "rejected": errors}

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
        if not self.criteria or not self.ready:
            return {"error": "Submit valid criteria first"}
        with stage("mcp.get_schema", kind="retriever") as call:
            cached = monotonic() < self.cache.expires
            call.counts(cacheHit=int(cached))
            if not cached:
                try:
                    self.cache.value = await self._call("get-schema", {})
                except (ValueError, TimeoutError):
                    raise IngestionError(ErrorCode.NEO4J_UNAVAILABLE, True) from None
                self.cache.expires = monotonic() + 600
            call.output(self.cache.value)
            return {"schema": self.cache.value}

    def pool(self) -> set[str]:
        return {cid for run in self.runs for cid in run.rows}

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


class BatchRun:
    """One conversation, ending on the first contract-valid read, including zero rows."""

    def __init__(self, search: SearchRun, batch: Batch):
        self.search = search
        self.batch = batch
        self.calls = 0
        self.queries = 0
        self.refusals = 0
        self.initial_read_done = asyncio.Event()
        self.query: str | None = None
        self.rows: dict[str, Row] = {}

    async def read_cypher(self, query: str) -> dict:
        """Submit one bounded Cypher read. Code supplies all parameter values."""
        if (
            self.query is not None
            or self.queries >= self.search.settings.search.agent_batch_max_queries
        ):
            return {"error": "The batch has ended"}
        try:
            rows = await self.execute(query, None)
        except (ValueError, TimeoutError, IngestionError) as exc:
            return {"error": str(exc) or "Query timed out"}
        self.query = query
        self.rows = {row.candidate_id: row for row in rows}
        return {"accepted": True}

    async def execute(self, query: str, ids: list[str] | None) -> list[Row]:
        with stage("mcp.read_cypher", kind="retriever") as call:
            call.input({"query": query})
            self.queries += 1
            verdict = "refused"
            try:
                guard_query(query, self.batch.kind)
                verdict = "allowed"
                data = await self.search._call(
                    "read-cypher",
                    {
                        "query": query,
                        "params": dict(self.batch.params, candidateIds=ids),
                        "omitEmbeddings": True,
                    },
                )
                if isinstance(data, list):
                    call.counts(rowCount=len(data))
                rows = check_rows(data, self.batch.criteria)
                if ids is not None and {r.candidate_id for r in rows} != set(ids):
                    raise ValueError("Return all and only the requested Candidates")
            except (ValueError, TimeoutError, IngestionError) as exc:
                self.refusals += int(verdict == "refused")
                call.output({"guard": verdict, "error": str(exc) or "Query timed out"})
                raise
            call.output({"guard": verdict, "rowCount": len(rows)})
            return rows

    def missing(self, pool: set[str]) -> set[str]:
        return pool.difference(self.rows) if len(self.rows) >= 200 else set()

    async def fill_gaps(self, limit: asyncio.Semaphore) -> bool:
        if self.query is None:
            return False
        if len(self.rows) < 200:
            return True
        # Wait outside the concurrency limit so queued batches can still run.
        for other in self.search.runs:
            await other.initial_read_done.wait()
        ids = sorted(self.missing(self.search.pool()))
        async with limit:
            for start in range(0, len(ids), 200):
                try:
                    rows = await self.execute(self.query, ids[start : start + 200])
                except (ValueError, TimeoutError, IngestionError):
                    # Leave the gap visible. An incomplete batch is discarded in full.
                    return False
                self.rows.update((row.candidate_id, row) for row in rows)
        return True
