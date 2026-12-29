"""Upload the invented CVs to the running API in batches and watch the graph grow.

  uv run python -m scripts.feed_resumes --pause        # stop after every batch
  uv run python -m scripts.feed_resumes --graph        # only describe the graph

Unlike scripts.ingestion_eval this is real ingestion: scan, extract, parse, embed,
PostgreSQL and Neo4j. Every CV costs LLM and embedding calls. Repeating a command
resends nothing already accepted. Use a new --run to ingest the CVs again.

Synthetic Candidates get negative Telegram ids, which no real person has. Roles,
Skills, Organizations and Projects are shared, and nothing here can undo a merge
into them. The script says so when the graph already holds other Candidates.
"""

import argparse
import asyncio
import sys
import tempfile
import time
from collections import Counter
from contextlib import AsyncExitStack
from itertools import batched
from pathlib import Path

import httpx
from dotenv import dotenv_values

from job_matching.core.config import Settings
from job_matching.db import Neo4jConnector

from .ingestion_eval.__main__ import write_documents
from .ingestion_eval.resumes import RESUMES, Resume

ENDPOINT = "/api/v1/candidate-ingestions"
DONE = {"SUCCEEDED", "FAILED"}

COUNTS = """MATCH (n) UNWIND labels(n) AS name RETURN name,count(*) AS total
UNION ALL MATCH ()-[r]->() RETURN type(r) AS name,count(*) AS total"""

OTHERS = "MATCH (c:Candidate) WHERE c.telegramId >= 0 RETURN count(c) AS total"

SHARED = """MATCH (c:Candidate)-[r]->(n)
WITH c,r,n
OPTIONAL MATCH (o:Organization {organizationId:r.organizationId})
UNWIND CASE WHEN o IS NULL THEN [n] ELSE [n,o] END AS node
WITH node,count(DISTINCT c) AS people WHERE people > 1
RETURN labels(node)[0] AS label,coalesce(node.name,node.city,node.country) AS name,people
ORDER BY label,people DESC,name"""

# An Organization is read through the period, since a shared Role has many employers.
BROWSER = """Paste into http://localhost:7474
  Everything around the synthetic Candidates:
    MATCH p=(c:Candidate)-->() WHERE c.telegramId < 0 RETURN p LIMIT 500
  Careers only:
    MATCH p=(c:Candidate)-[e:HAS_EXPERIENCE_IN]->(r:Role) WHERE c.telegramId < 0
    OPTIONAL MATCH q=(r)-[:AT]->(:Organization {organizationId:e.organizationId}) RETURN p,q
  What several people have in common:
    MATCH (c:Candidate)-->(n) WITH n,collect(DISTINCT c) AS people WHERE size(people) > 1
    UNWIND people AS c MATCH p=(c)-->(n) RETURN p
  One person:
    MATCH p=(c:Candidate {fullName:'Aster Mekonnen'})-->() RETURN p"""


def telegram_id(resume: Resume) -> int:
    """The same person keeps one id, so a newer CV updates the same Candidate."""
    person = resume.person or resume.id
    return -next(
        n for n, other in enumerate(RESUMES, 1) if (other.person or other.id) == person
    )


async def upload(
    client: httpx.AsyncClient, resume: Resume, path: Path, run: str
) -> str:
    body = path.read_bytes()
    message = f"synthetic-{run}-{resume.id}"
    response = await client.post(
        ENDPOINT,
        headers={"Idempotency-Key": message, "X-Document-Size": str(len(body))},
        data={"telegramId": str(telegram_id(resume)), "sourceMessageId": message},
        files={"document": (path.name, body, "application/pdf")},
    )
    if response.is_error:
        raise RuntimeError(f"{resume.id}: HTTP {response.status_code} {response.text}")
    return response.json()["jobId"]


async def wait(
    client: httpx.AsyncClient, jobs: dict[str, str], patience: float, interval: float
) -> dict[str, str]:
    """Print each change of state until every job in the batch has ended."""
    started = time.monotonic()
    seen: dict[str, str] = {}
    while any(seen.get(name) not in DONE for name in jobs):
        for name, job in jobs.items():
            if seen.get(name) in DONE:
                continue
            response = await client.get(f"{ENDPOINT}/{job}")
            response.raise_for_status()
            status = response.json()
            if status["state"] != seen.get(name):
                seen[name] = status["state"]
                print(
                    f"  {time.monotonic() - started:6.1f}s  {name:36} {status['state']}"
                    f" {status.get('errorCode') or ''}",
                    flush=True,
                )
        if all(seen[name] in DONE for name in jobs):
            break
        if time.monotonic() - started > patience:
            print("  Gave up waiting. The API keeps working on the unfinished jobs.")
            break
        await asyncio.sleep(interval)
    return seen


async def feed(
    client: httpx.AsyncClient,
    paths: dict[str, Path],
    run: str,
    batch_size: int,
    patience: float,
    interval: float,
    after_batch,
) -> Counter:
    chosen = [resume for resume in RESUMES if resume.id in paths]
    groups = list(batched(chosen, batch_size, strict=False))
    outcome: Counter = Counter()
    for number, group in enumerate(groups, 1):
        print(f"\nBatch {number} of {len(groups)}")
        jobs = {
            resume.id: await upload(client, resume, paths[resume.id], run)
            for resume in group
        }
        states = await wait(client, jobs, patience, interval)
        outcome.update(states.values())
        await after_batch(number < len(groups))
    return outcome


async def rows(graph: Neo4jConnector, query: str) -> list[dict]:
    return [dict(record) for record in (await graph.execute_read(query)).records]


async def counts(graph: Neo4jConnector) -> Counter:
    return Counter({row["name"]: row["total"] for row in await rows(graph, COUNTS)})


def show(now: Counter, before: Counter) -> None:
    print("\n  Graph now")
    for name, total in sorted(now.items()):
        added = total - before[name]
        print(f"    {name:20} {total:5} {f'+{added}' if added > 0 else ''}")


async def describe(graph: Neo4jConnector) -> None:
    show(await counts(graph), await counts(graph))
    print("\n  Shared by more than one Candidate")
    for row in await rows(graph, SHARED):
        print(f"    {row['label']:14} {row['name']}  x{row['people']}")
    print("\n" + BROWSER)


async def main(args: argparse.Namespace) -> bool:
    settings = Settings()
    port = dotenv_values(".env").get("API_PORT") or "8000"
    graph = Neo4jConnector(
        settings.neo4j.model_copy(update={"uri": args.bolt}),
        environment=settings.environment,
    )
    async with AsyncExitStack() as stack:
        await graph.start()
        stack.push_async_callback(graph.close)
        if args.graph:
            await describe(graph)
            return True

        unknown = set(args.only) - {resume.id for resume in RESUMES}
        if unknown:
            raise SystemExit(f"Unknown CVs: {', '.join(sorted(unknown))}")
        others = (await rows(graph, OTHERS))[0]["total"]
        if others:
            print(
                f"Note: the graph also holds {others} Candidate(s) that are not"
                " synthetic. Shared nodes will be merged."
            )
        pause = args.pause and sys.stdin.isatty()
        if args.pause and not pause:
            print("Note: no keyboard here, so batches will not pause.")
        client = await stack.enter_async_context(
            httpx.AsyncClient(
                base_url=args.api or f"http://localhost:{port}",
                headers={
                    "Authorization": "Bearer "
                    + settings.service_credential.get_secret_value()
                },
                timeout=settings.upload.api_timeout_seconds,
            )
        )
        ready = await client.get("/api/v1/health/ready")
        ready.raise_for_status()
        if ready.json()["status"] != "ready":
            raise SystemExit(f"The API is not ready: {ready.json()['dependencies']}")

        paths = write_documents(
            Path(stack.enter_context(tempfile.TemporaryDirectory()))
        )
        if args.only:
            paths = {name: paths[name] for name in args.only}
        before = await counts(graph)

        async def after_batch(more: bool) -> None:
            nonlocal before
            now = await counts(graph)
            show(now, before)
            before = now
            if more and pause:
                await asyncio.to_thread(input, "\n  Enter for the next batch ")

        outcome = await feed(
            client, paths, args.run, args.batch_size, args.timeout, 1.0, after_batch
        )
        await describe(graph)
        print("\n" + ", ".join(f"{total} {state}" for state, total in outcome.items()))
        return set(outcome) == {"SUCCEEDED"}


def positive(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return number


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        prog="python -m scripts.feed_resumes",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--batch-size", type=positive, default=5)
    parser.add_argument("--pause", action="store_true", help="wait between batches")
    parser.add_argument("--only", nargs="+", default=[], metavar="CV")
    parser.add_argument("--run", default="1", help="new name to ingest again")
    parser.add_argument("--graph", action="store_true", help="describe, send nothing")
    parser.add_argument("--timeout", type=float, default=600, help="seconds per batch")
    parser.add_argument("--api", help="default http://localhost:$API_PORT")
    parser.add_argument("--bolt", default="bolt://localhost:7687")
    sys.exit(not asyncio.run(main(parser.parse_args())))
