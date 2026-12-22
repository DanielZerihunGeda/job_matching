"""Operator commands for v2 cutover and ordered, resumable projection."""

import argparse
import asyncio
from contextlib import AsyncExitStack
from urllib.parse import urlsplit

from job_matching.core.config import Settings
from job_matching.db import Neo4jConnector, PostgresConnector
from job_matching.db.neo4j_schema import CandidateGraphSchema
from job_matching.repositories.processing import PostgresProcessingRepository
from job_matching.services.projection import CandidateGraphProjector
from job_matching.tracing import Tracing, set_trace, stage


def arguments(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest="command", required=True)
    wipe = commands.add_parser(
        "wipe",
        help="Delete ingestion data and the entire Neo4j graph",
        allow_abbrev=False,
    )
    wipe.add_argument("--confirm", action="store_true", required=True)
    commands.add_parser(
        "replay",
        help="Project snapshots in order into an empty or interrupted v2 rebuild",
    )
    return parser.parse_args(argv)


async def wipe(postgres: PostgresConnector, graph: Neo4jConnector) -> None:
    # Keep the migration ledger and avoid cascading into other schemas.
    tables = await postgres.pool.fetch("""SELECT quote_ident(tablename) AS name
        FROM pg_tables WHERE schemaname='candidate_ingestion' AND tablename<>'schema_migrations'
        ORDER BY tablename""")
    if tables:
        targets = ", ".join("candidate_ingestion." + row["name"] for row in tables)
        print("Truncating", targets, flush=True)
        await postgres.pool.execute("TRUNCATE TABLE " + targets + " RESTART IDENTITY")
    print("Removing every Neo4j node and relationship", flush=True)
    while True:
        result = await graph.execute_write(
            "CYPHER 25 MATCH (n) WITH n LIMIT 1000 DETACH DELETE n RETURN count(*) AS removed"
        )
        if result.records[0]["removed"] == 0:
            break


async def replay(
    postgres: PostgresConnector, projector: CandidateGraphProjector
) -> int:
    repository = PostgresProcessingRepository(postgres.pool)
    rows = await postgres.pool.fetch(
        "SELECT snapshot_id FROM candidate_ingestion.parsed_snapshots ORDER BY created_at,snapshot_id"
    )
    for position, row in enumerate(rows, 1):
        snapshot_id = row["snapshot_id"]
        with stage("replay.project", kind="chain") as call:
            set_trace(
                "replay.project",
                snapshotId=snapshot_id,
                position=position,
                normalizer_version=projector.settings.normalizer_version,
            )
            call.input({"snapshotId": snapshot_id, "position": position})
            profile = await repository.load_snapshot(snapshot_id)
            result = await projector.project(
                profile,
                snapshot_id=snapshot_id,
                projection_version=projector.settings.schema_version,
            )
            call.output(result.counts)
    return len(rows)


async def run(args: argparse.Namespace) -> None:
    config = Settings()
    postgres = PostgresConnector(config.postgres)
    graph = Neo4jConnector(config.neo4j, environment=config.environment)
    async with AsyncExitStack() as stack:
        await postgres.start()
        stack.push_async_callback(postgres.close)
        await graph.start()
        stack.push_async_callback(graph.close)
        pg = urlsplit(config.postgres.dsn.get_secret_value())
        uri = urlsplit(config.neo4j.uri)
        database = await postgres.pool.fetchval("SELECT current_database()")
        print(f"PostgreSQL {pg.hostname}:{pg.port or 5432}/{database}", flush=True)
        print(
            f"Neo4j {uri.hostname}:{uri.port or 7687}/{config.neo4j.database}",
            flush=True,
        )
        schema = CandidateGraphSchema(graph, config.embedding.dimensions)
        if args.command == "wipe" and args.confirm:
            await wipe(postgres, graph)
            await schema.apply()
            print("Neo4j schema ready")
        elif args.command == "replay":
            await schema.apply()
            with Tracing(config):
                count = await replay(
                    postgres, CandidateGraphProjector(graph, config.neo4j)
                )
            print(f"Replayed {count} snapshots")


if __name__ == "__main__":
    asyncio.run(run(arguments()))
