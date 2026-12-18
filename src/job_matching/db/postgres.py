"""Application-scoped async PostgreSQL pool and ordered migration runner."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import asyncpg

from job_matching.core.config import PostgresSettings


class PostgresConnector:
    def __init__(self, settings: PostgresSettings) -> None:
        self.settings = settings
        self._pool: asyncpg.Pool | None = None

    @property
    def pool(self) -> asyncpg.Pool:
        if self._pool is None:
            raise RuntimeError("PostgreSQL connector has not been started")
        return self._pool

    async def start(self) -> None:
        if self._pool is not None:
            return

        async def initialize(connection: asyncpg.Connection[Any]) -> None:
            await connection.execute(
                "SELECT set_config('statement_timeout', $1, false), "
                "set_config('lock_timeout', $2, false), "
                "set_config('search_path', 'pg_catalog', false)",
                f"{int(self.settings.statement_timeout_seconds * 1000)}ms",
                f"{int(self.settings.lock_timeout_seconds * 1000)}ms",
            )

        async with asyncio.timeout(self.settings.connect_timeout_seconds):
            self._pool = await asyncpg.create_pool(
                dsn=self.settings.dsn.get_secret_value(),
                min_size=self.settings.min_pool_size,
                max_size=self.settings.max_pool_size,
                init=initialize,
            )

    async def close(self) -> None:
        pool, self._pool = self._pool, None
        if pool is not None:
            await pool.close()

    async def verify_connectivity(self) -> None:
        await self.pool.fetchval("SELECT 1")


class MigrationRunner:
    """Apply each SQL file exactly once under a PostgreSQL advisory lock."""

    def __init__(self, connector: PostgresConnector, directory: Path) -> None:
        self.connector = connector
        self.directory = directory

    async def apply(self) -> list[str]:
        applied: list[str] = []
        async with self.connector.pool.acquire() as connection:
            await connection.execute("SELECT pg_advisory_lock(864219047)")
            try:
                await connection.execute(
                    "CREATE SCHEMA IF NOT EXISTS candidate_ingestion;"
                    "CREATE TABLE IF NOT EXISTS candidate_ingestion.schema_migrations ("
                    "version text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT clock_timestamp())"
                )
                existing = set(
                    await connection.fetchval(
                        "SELECT coalesce(array_agg(version), ARRAY[]::text[]) "
                        "FROM candidate_ingestion.schema_migrations"
                    )
                )
                for path in sorted(self.directory.glob("[0-9][0-9][0-9][0-9]_*.sql")):
                    if path.name in existing:
                        continue
                    async with connection.transaction():
                        await connection.execute(path.read_text(encoding="utf-8"))
                        await connection.execute(
                            "INSERT INTO candidate_ingestion.schema_migrations(version) VALUES($1)",
                            path.name,
                        )
                    applied.append(path.name)
            finally:
                await connection.execute("SELECT pg_advisory_unlock(864219047)")
        return applied


__all__ = ["MigrationRunner", "PostgresConnector"]
