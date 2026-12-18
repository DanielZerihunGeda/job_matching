"""FastAPI lifespan ownership for the single application runtime."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from job_matching.observability import enrich_event


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    await app.state.runtime.start()
    app.state.ingestion_repository = app.state.runtime.ingestion_repository
    enrich_event(outcome="started")
    try:
        yield
    finally:
        await app.state.runtime.close()


__all__ = ["lifespan"]
