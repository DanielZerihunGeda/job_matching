"""Single-application startup, background task, and shutdown ordering."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import cast

import pytest

import job_matching.core.runtime as runtime_module
from job_matching.core.config import Settings, WorkerSettings
from job_matching.core.runtime import ApplicationRuntime
from job_matching.db import Neo4jConnector, PostgresConnector
from job_matching.repositories import IngestionRepository


class FakePostgres:
    def __init__(self, events: list[str]) -> None:
        self.events = events
        self.pool = object()

    async def start(self) -> None:
        self.events.append("postgres-start")

    async def close(self) -> None:
        self.events.append("postgres-close")


class FakeNeo4j:
    def __init__(self, events: list[str]) -> None:
        self.events = events

    async def start(self) -> None:
        self.events.append("neo4j-start")

    async def close(self) -> None:
        self.events.append("neo4j-close")


class FakeClamAV:
    def __init__(self, events: list[str], *, ready: bool = True) -> None:
        self.events = events
        self.is_ready = ready

    async def ready(self) -> bool:
        self.events.append("clamav-ready")
        return self.is_ready


class FakeWorker:
    def __init__(self, name: str, events: list[str]) -> None:
        self.name = name
        self.events = events
        self.draining = asyncio.Event()

    async def run_forever(self) -> None:
        self.events.append(f"{self.name}-start")
        await self.draining.wait()
        self.events.append(f"{self.name}-stop")

    def drain(self) -> None:
        self.events.append(f"{self.name}-drain")
        self.draining.set()


def configure_runtime_fakes(
    monkeypatch: pytest.MonkeyPatch,
    events: list[str],
    *,
    schema_error: Exception | None = None,
) -> None:
    class FakeMigrationRunner:
        def __init__(self, _postgres: object, directory: Path) -> None:
            assert directory == Path("/app/migrations/candidate_ingestion")

        async def apply(self) -> list[str]:
            events.append("migrate")
            return ["0001_candidate_ingestion.sql"]

    class FakeGraphSchema:
        def __init__(self, _neo4j: object, _dimensions: int) -> None:
            pass

        async def apply(self) -> None:
            events.append("neo4j-schema")
            if schema_error is not None:
                raise schema_error

    monkeypatch.setattr(runtime_module, "MigrationRunner", FakeMigrationRunner)
    monkeypatch.setattr(runtime_module, "CandidateGraphSchema", FakeGraphSchema)
    monkeypatch.setattr(
        runtime_module,
        "PostgresProcessingRepository",
        lambda *_args, **_kwargs: events.append("processing-repository") or object(),
    )
    monkeypatch.setattr(
        runtime_module,
        "ParsingWorker",
        lambda *_args: FakeWorker("parsing", events),
    )
    monkeypatch.setattr(
        runtime_module,
        "GraphProjectorWorker",
        lambda *_args: FakeWorker("graph", events),
    )
    monkeypatch.setattr(runtime_module, "ResumeParsingService", lambda *_args: object())
    monkeypatch.setattr(
        runtime_module, "HTTPStructuredResumeLLM", lambda *_args: object()
    )
    monkeypatch.setattr(
        runtime_module, "CandidateGraphProjector", lambda *_args: object()
    )


@pytest.mark.asyncio
async def test_runtime_orders_startup_and_graceful_shutdown(monkeypatch) -> None:
    events: list[str] = []
    configure_runtime_fakes(monkeypatch, events)
    runtime = ApplicationRuntime(
        Settings(
            environment="testing",
            worker=WorkerSettings(shutdown_grace_seconds=0.1),
        ),
        postgres=cast(PostgresConnector, FakePostgres(events)),
        neo4j=cast(Neo4jConnector, FakeNeo4j(events)),
        ingestion_repository=cast(IngestionRepository, object()),
        clamav=FakeClamAV(events),
        migration_directory=Path("/app/migrations/candidate_ingestion"),
    )

    await runtime.start()
    await asyncio.sleep(0)

    assert events[:5] == [
        "postgres-start",
        "migrate",
        "processing-repository",
        "clamav-ready",
        "neo4j-start",
    ]
    assert events[5] == "neo4j-schema"
    assert runtime.workers_ready

    await runtime.close()

    assert events[-2:] == ["neo4j-close", "postgres-close"]
    assert "parsing-drain" in events
    assert "graph-drain" in events
    assert not runtime.workers_ready


@pytest.mark.asyncio
async def test_runtime_cleans_up_after_partial_startup_failure(monkeypatch) -> None:
    events: list[str] = []
    configure_runtime_fakes(monkeypatch, events, schema_error=RuntimeError("schema"))
    runtime = ApplicationRuntime(
        Settings(environment="testing"),
        postgres=cast(PostgresConnector, FakePostgres(events)),
        neo4j=cast(Neo4jConnector, FakeNeo4j(events)),
        ingestion_repository=cast(IngestionRepository, object()),
        clamav=FakeClamAV(events),
        migration_directory=Path("/app/migrations/candidate_ingestion"),
    )

    with pytest.raises(RuntimeError, match="schema"):
        await runtime.start()

    assert events[-2:] == ["neo4j-close", "postgres-close"]
    assert not runtime.workers_ready


@pytest.mark.asyncio
async def test_runtime_cleans_up_when_clamav_is_unavailable(monkeypatch) -> None:
    events: list[str] = []
    configure_runtime_fakes(monkeypatch, events)
    runtime = ApplicationRuntime(
        Settings(environment="testing"),
        postgres=cast(PostgresConnector, FakePostgres(events)),
        neo4j=cast(Neo4jConnector, FakeNeo4j(events)),
        ingestion_repository=cast(IngestionRepository, object()),
        clamav=FakeClamAV(events, ready=False),
        migration_directory=Path("/app/migrations/candidate_ingestion"),
    )

    with pytest.raises(RuntimeError, match="ClamAV"):
        await runtime.start()

    assert "neo4j-start" not in events
    assert events[-1] == "postgres-close"
