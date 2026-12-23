"""Application-scoped infrastructure and background processing lifecycle."""

from __future__ import annotations

import asyncio
import socket
from pathlib import Path
from typing import cast

from job_matching.core.config import Settings
from job_matching.db import MigrationRunner, Neo4jConnector, PostgresConnector
from job_matching.db.neo4j_schema import CandidateGraphSchema
from job_matching.observability import logger, safe_event
from job_matching.repositories import (
    IngestionRepository,
    PostgresIngestionRepository,
    PostgresProcessingRepository,
)
from job_matching.repositories.matching import CandidateMatchRepository
from job_matching.security.clamav import ClamAVClient
from job_matching.services import HTTPStructuredResumeLLM, ResumeParsingService
from job_matching.services.aliases import AliasResolver, get_default_alias_resolver
from job_matching.services.embeddings import (
    EmbeddingEnrichmentService,
    OpenAICompatibleEmbeddingProvider,
)
from job_matching.services.matching import (
    CandidateMatcher,
    CandidateMatchingService,
    MatchingLimits,
)
from job_matching.services.projection import CandidateGraphProjector
from job_matching.services.search_extraction import (
    HTTPStructuredSearchLLM,
    SearchIntentExtractionService,
)
from job_matching.services.search_intent import SearchIntentResolver
from job_matching.workers import GraphProjectorWorker, ParsingWorker


def build_matcher(
    settings: Settings, neo4j: Neo4jConnector, aliases: AliasResolver
) -> CandidateMatcher:
    if settings.search.engine == "agent":
        from job_matching.services.agent_search.agent import AgentMatcher

        return AgentMatcher(settings)
    return CandidateMatchingService(
        SearchIntentExtractionService(
            settings.llm,
            HTTPStructuredSearchLLM(settings.llm),
        ),
        SearchIntentResolver(
            aliases,
            normalizer_version=settings.neo4j.normalizer_version,
        ),
        CandidateMatchRepository(
            neo4j,
            candidate_set_limit=settings.search.candidate_set_limit,
            settings=settings.neo4j,
        ),
        OpenAICompatibleEmbeddingProvider(settings.embedding),
        settings.embedding,
        MatchingLimits(
            exact_semantic_candidate_limit=settings.search.exact_semantic_candidate_limit,
            ann_overfetch=settings.search.ann_overfetch,
            semantic_result_limit=settings.search.semantic_result_limit,
        ),
    )


class ApplicationRuntime:
    """Own all resources and durable loops used by the single application."""

    def __init__(
        self,
        settings: Settings,
        *,
        postgres: PostgresConnector | None = None,
        neo4j: Neo4jConnector | None = None,
        ingestion_repository: IngestionRepository | None = None,
        clamav: ClamAVClient | None = None,
        migration_directory: Path | None = None,
    ) -> None:
        self.settings = settings
        self.postgres = postgres or PostgresConnector(settings.postgres)
        self.neo4j = neo4j or Neo4jConnector(
            settings.neo4j,
            environment=settings.environment,
            user_agent=f"job-matching/{settings.version}",
        )
        self.clamav = clamav or ClamAVClient(settings.upload)
        self.ingestion_repository = ingestion_repository
        self.migration_directory = migration_directory or (
            Path.cwd() / "migrations" / "candidate_ingestion"
        )
        self.processing_repository: PostgresProcessingRepository | None = None
        self.parsing_worker: ParsingWorker | None = None
        self.graph_worker: GraphProjectorWorker | None = None
        self.alias_resolver: AliasResolver | None = None
        self.candidate_matching_service: CandidateMatcher | None = None
        self._worker_tasks: tuple[asyncio.Task[None], ...] = ()
        self._postgres_started = False
        self._neo4j_started = False
        self._started = False

    @property
    def workers_ready(self) -> bool:
        return len(self._worker_tasks) == 2 and all(
            not task.done() for task in self._worker_tasks
        )

    async def start(self) -> None:
        if self._started:
            return
        try:
            await self.postgres.start()
            self._postgres_started = True
            applied = await MigrationRunner(
                self.postgres, self.migration_directory
            ).apply()
            logger.info(
                safe_event(
                    {
                        "eventType": "migration_complete",
                        "migrationCount": len(applied),
                        "outcome": "success",
                        "environment": self.settings.environment,
                        "serviceVersion": self.settings.version,
                        "commitId": self.settings.observability.commit_id,
                    }
                )
            )

            if self.ingestion_repository is None:
                self.ingestion_repository = PostgresIngestionRepository(
                    self.postgres.pool
                )
            self.processing_repository = PostgresProcessingRepository(
                self.postgres.pool,
                normalizer_version=self.settings.neo4j.normalizer_version,
                embedding_dimensions=self.settings.embedding.dimensions,
            )

            if not await self.clamav.ready():
                raise RuntimeError("ClamAV is unavailable during application startup")

            await self.neo4j.start()
            self._neo4j_started = True
            await CandidateGraphSchema(
                self.neo4j, self.settings.embedding.dimensions
            ).apply()
            self.alias_resolver = get_default_alias_resolver()

            owner = f"{socket.gethostname()}:application"
            self.parsing_worker = ParsingWorker(
                self.settings,
                cast(PostgresIngestionRepository, self.ingestion_repository),
                self.processing_repository,
                ResumeParsingService(
                    self.settings.llm,
                    HTTPStructuredResumeLLM(self.settings.llm),
                ),
                EmbeddingEnrichmentService(
                    self.settings.embedding,
                    OpenAICompatibleEmbeddingProvider(self.settings.embedding),
                ),
                owner,
            )
            self.graph_worker = GraphProjectorWorker(
                self.settings,
                self.processing_repository,
                CandidateGraphProjector(
                    self.neo4j, self.settings.neo4j, self.alias_resolver
                ),
                owner,
            )
            self.candidate_matching_service = build_matcher(
                self.settings, self.neo4j, self.alias_resolver
            )
            self._worker_tasks = (
                asyncio.create_task(
                    self.parsing_worker.run_forever(), name="parsing-worker"
                ),
                asyncio.create_task(
                    self.graph_worker.run_forever(), name="graph-projector"
                ),
            )
            self._started = True
        except BaseException:
            await self.close()
            raise

    async def close(self) -> None:
        for worker in (self.parsing_worker, self.graph_worker):
            if worker is not None:
                worker.drain()

        if self._worker_tasks:
            _, pending = await asyncio.wait(
                self._worker_tasks,
                timeout=self.settings.worker.shutdown_grace_seconds,
            )
            for task in pending:
                task.cancel()
            await asyncio.gather(*self._worker_tasks, return_exceptions=True)
            self._worker_tasks = ()

        if self._neo4j_started:
            await self.neo4j.close()
            self._neo4j_started = False
        if self._postgres_started:
            await self.postgres.close()
            self._postgres_started = False
        self._started = False
        self.candidate_matching_service = None


__all__ = ["ApplicationRuntime"]
