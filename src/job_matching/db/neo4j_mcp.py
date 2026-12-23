"""Request-scoped Neo4j MCP transport. Keep the protocol error flag intact."""

import base64
from collections.abc import AsyncGenerator
from contextlib import AbstractAsyncContextManager, AsyncExitStack, asynccontextmanager
from typing import Protocol
from urllib.parse import quote

from langchain_mcp_adapters.client import MultiServerMCPClient
from mcp import ClientSession
from mcp.types import CallToolResult

from job_matching.core.config import Neo4jSettings
from job_matching.domain import ErrorCode, IngestionError


class GraphSession(Protocol):
    async def call_tool(self, name: str, arguments: dict, /) -> CallToolResult: ...


class SearchGraph(Protocol):
    def session(self) -> AbstractAsyncContextManager[GraphSession]: ...


class Neo4jMCP:
    def __init__(self, settings: Neo4jSettings, timeout: float):
        credentials = f"{settings.username}:{settings.password.get_secret_value()}"
        token = base64.b64encode(credentials.encode()).decode()
        database = quote(settings.database, safe="")
        self.client = MultiServerMCPClient(
            {
                "graph": {
                    "transport": "streamable_http",
                    "url": f"{settings.mcp_url.rstrip('/')}/db/{database}/mcp",
                    "headers": {
                        "Authorization": f"Basic {token}",
                        "X-Neo4j-MCP-URI": settings.uri,
                        "X-Neo4j-MCP-ReadOnly": "true",
                        "X-Neo4j-MCP-Request-Timeout": f"{timeout:g}s",
                    },
                    "timeout": timeout,
                }
            }
        )

    @asynccontextmanager
    async def session(self) -> AsyncGenerator[ClientSession]:
        # Exit without passing application exceptions to the transport task group.
        stack = AsyncExitStack()
        try:
            session = await stack.enter_async_context(self.client.session("graph"))
        except Exception:
            raise IngestionError(ErrorCode.NEO4J_UNAVAILABLE, True) from None
        try:
            yield session
        finally:
            await stack.aclose()
