"""Manual real-provider evaluation. See issue 09 for the disposable graph setup."""

import argparse
import asyncio
import json
import logging
import secrets
from collections import Counter
from contextlib import asynccontextmanager
from contextvars import ContextVar
from pathlib import Path
from time import perf_counter

from mcp.types import TextContent
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from job_matching.core.config import ObservabilitySettings, Settings
from job_matching.core.runtime import build_matcher
from job_matching.db import Neo4jConnector
from job_matching.db.neo4j_mcp import Neo4jMCP
from job_matching.domain import IngestionError
from job_matching.schemas.matching import CandidateMatchRequest
from job_matching.services.agent_search.agent import AgentMatcher
from job_matching.services.agent_search.batches import PATHS
from job_matching.services.agent_search.guard import guard_query
from job_matching.services.aliases import get_default_alias_resolver
from job_matching.tracing import Tracing, adapter

from .fixtures import CASES, HISTORY, PEOPLE, seed

unsafe = ContextVar[list[str]]("unsafe")


class AuditGraph(Neo4jMCP):
    @asynccontextmanager
    async def session(self):
        async with super().session() as session:

            class Audit:
                async def call_tool(self, name, arguments):
                    if name == "read-cypher":
                        for kind in PATHS:
                            try:
                                guard_query(arguments["query"], kind)
                                break
                            except ValueError:
                                continue
                        else:
                            unsafe.get().append("guard")
                            raise ValueError("Unrecognized batch query")
                    return await session.call_tool(name, arguments)

            yield Audit()


def payload(attrs, key):
    return json.loads(attrs.get(adapter.OBSERVATION + key, "null"))


async def measure(matcher, engine, index, trial, settings):
    case = CASES[index]
    unsafe.set([])
    spans = InMemorySpanExporter()
    record = {
        "engine": engine,
        "case": index,
        "trial": trial,
        "ids": [],
        "error": None,
        "raw": [],
    }
    with Tracing(settings, spans):
        start = perf_counter()
        try:
            response = await matcher.match(
                CandidateMatchRequest(job_description=case.text, result_limit=10)
            )
            record["ids"] = [m.candidate_id for m in response.matches]
            if engine == "agent":
                record["unsearched"] = sum(not c.searched for c in response.criteria)
            if engine == "plan":
                record["raw"] = [
                    {"id": m.candidate_id, "score": m.final_score}
                    for m in response.matches
                ]
            if any(
                x in response.model_dump_json()
                for x in ("canary@example.org", "Synthetic Canary")
            ):
                unsafe.get().append("exposure")
        except IngestionError as exc:
            record["error"] = exc.code.value
        record["seconds"] = round(perf_counter() - start, 3)
    kinds = []
    wrong_meaning = 0
    industries = set()
    tokens = Counter()
    for span in spans.get_finished_spans():
        attr = dict(span.attributes or {})
        if span.name.startswith("llm."):
            tokens["in"] += int(str(attr.get("gen_ai.usage.input_tokens", 0)))
            tokens["out"] += int(str(attr.get("gen_ai.usage.output_tokens", 0)))
            if any(
                x in str(attr)
                for x in ("Synthetic Canary", "canary@example.org", "[EMAIL_")
            ):
                unsafe.get().append("exposure")
        if span.name == "embedding.query":
            tokens["embedding"] += int(str(attr.get("gen_ai.usage.input_tokens", 0)))
        if span.name == "matching.agent":
            criteria = payload(attr, "metadata.accepted") or []
            kinds = [c["kind"] for c in criteria]
            remaining = case.labels
            for c in criteria:
                for label in remaining:
                    kind, anchor = label
                    if (
                        kind == c["kind"]
                        and anchor.casefold() in c["observed"].casefold()
                    ):
                        remaining.remove(label)
                        break
                else:
                    wrong_meaning += 1
            record["missing_labels"] = len(remaining)
            record["criteria"] = len(criteria)
            industries = {c["id"] for c in criteria if c["kind"] == "industry"}
            record["weights"] = {
                c["id"]: [
                    c["weight"],
                    "gate"
                    if c["kind"] in ("city", "country") and c["strength"] == "mandatory"
                    else "work"
                    if c["kind"] == "work"
                    else "years"
                    if c["kind"] == "experience_years"
                    else "name",
                ]
                for c in criteria
            }
        if span.name == "matching.score" and engine == "agent":
            record["raw"] = payload(attr, "metadata.raw_scores") or []
        if span.name == "llm.search_intent":
            intent = payload(attr, "output") or {}
            kinds = [
                {"location": "city", "experience": "experience_years"}.get(
                    c.get("requirement_type", c.get("requirementType")),
                    c.get("requirement_type", c.get("requirementType")),
                )
                for c in intent.get("requirements", [])
            ]
            kinds += ["work"] * len(
                intent.get(
                    "semantic_requirements", intent.get("semanticRequirements", [])
                )
            )
    if engine == "agent":
        record["wrong_employer"] = [
            row["id"]
            for row in record["raw"]
            if any(
                row["scores"][key] >= settings.search.name_threshold
                for key in industries
            )
            and HISTORY.get(row["id"], ("Retail",))[0].casefold()
            != str(case.anchors.get("industry", "")).casefold()
        ]
    record.update(
        unsafe=bool(unsafe.get()),
        tokens=dict(tokens),
        extra=wrong_meaning
        if engine == "agent"
        else (Counter(kinds) - Counter(k for k, _ in case.labels)).total(),
    )
    return record


async def run(args):
    logging.getLogger("neo4j.notifications").setLevel(logging.ERROR)
    settings = Settings(
        observability=ObservabilitySettings(
            _env_file=None,
            capture_payloads=True,
            redaction_key=secrets.token_hex(32),
            trace_sample_ratio=1,
        )
    )
    if (settings.llm.model, settings.embedding.model) != (
        "gpt-4o",
        "text-embedding-3-small",
    ) or settings.search.agent_model not in ("", "gpt-4o"):
        raise ValueError("Set the cost rates for the configured models before running")
    db = Neo4jConnector(
        settings.neo4j.model_copy(update={"uri": args.bolt}), environment="testing"
    )
    await db.start()
    try:
        if args.seed:
            await seed(db, settings)
        ids = [p[0] for p in PEOPLE]
        query = "MATCH (c:Candidate) RETURN c.candidateId AS id LIMIT 200"
        bolt_rows = await db.execute_read(query)
        if sorted(r["id"] for r in bolt_rows.records) != ids:
            raise RuntimeError("Bolt must point to the synthetic graph")
        graph = AuditGraph(settings.neo4j, settings.search.agent_query_timeout_seconds)
        async with Neo4jMCP(
            settings.neo4j, settings.search.agent_query_timeout_seconds
        ).session() as session:
            check = await session.call_tool(
                "read-cypher",
                {"query": query},
            )
            if (
                check.isError
                or not isinstance(check.content[0], TextContent)
                or sorted(r["id"] for r in json.loads(check.content[0].text)) != ids
            ):
                raise RuntimeError("MCP must point to the synthetic graph")
        settings.search.engine = "plan"
        engines = {
            "plan": build_matcher(settings, db, get_default_alias_resolver()),
            "agent": AgentMatcher(settings, graph=graph),
        }
        limit = asyncio.Semaphore(args.concurrency)

        async def one(engine, index, trial):
            async with limit:
                data = await measure(engines[engine], engine, index, trial, settings)
                with args.output.open("a") as out:
                    print(json.dumps(data), file=out)
                print(
                    engine,
                    index,
                    trial,
                    data["error"] or data["ids"],
                    data["seconds"],
                    flush=True,
                )

        done = {
            (r["engine"], r["case"], r["trial"])
            for r in map(json.loads, args.output.read_text().splitlines())
        }
        await asyncio.gather(
            *(
                one(engine, index, trial)
                for trial in range(3)
                for index in range(len(CASES))
                for engine in engines
                if (engine, index, trial) not in done
            )
        )
    finally:
        await db.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--seed", action="store_true")
    parser.add_argument("--replay", action="store_true")
    parser.add_argument("--bolt", default="bolt://localhost:7687")
    parser.add_argument("--concurrency", type=int, default=5)
    args = parser.parse_args()
    if not args.replay:
        args.output.touch(exist_ok=args.resume)
        asyncio.run(run(args))
    from .report import report

    report([json.loads(line) for line in args.output.read_text().splitlines()])
