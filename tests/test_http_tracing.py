import asyncio
import json

import httpx
from fastapi import Request
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import SpanKind

from job_matching.main import create_app
from job_matching.tracing import Tracing
from tests.test_tracing import settings


async def test_request_context_and_client_privacy(capsys):
    async def respond(reader, writer):
        await reader.readuntil(b"\r\n\r\n")
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n")
        await writer.drain()
        writer.close()

    spans = InMemorySpanExporter()
    server = await asyncio.start_server(respond, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    raw = InMemorySpanExporter()
    with Tracing(settings(), spans) as tracing:
        tracing.provider.add_span_processor(SimpleSpanProcessor(raw))
        app = create_app(settings())

        @app.get("/probe/{key}")
        async def probe(request: Request):
            async with httpx.AsyncClient(trust_env=False) as client:
                await client.post(
                    f"http://127.0.0.1:{port}/provider?secret=forbidden",
                    headers={"Authorization": "Bearer forbidden"},
                    content="forbidden",
                )
            return request.state.trace_id

        async with (
            server,
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client,
        ):
            for path in (
                "/health",
                "/health/metrics",
                "/api/v1/health/live",
                "/api/v1/health/metrics",
                "/docs",
                "/openapi.json",
            ):
                await client.get(path)
            await client.post("/api/v1/candidate-ingestions")
            await client.post("/api/v1/candidate-matches")
            response = await client.get(
                "/probe/forbidden?email=forbidden@example.org",
                headers={"traceparent": f"00-{'a' * 32}-{'b' * 16}-01"},
            )
    assert len(raw.get_finished_spans()) == 4
    for span in raw.get_finished_spans():
        assert "forbidden" not in str(span.attributes)
    events = [
        json.loads(line)
        for line in capsys.readouterr().err.splitlines()
        if line.startswith("{")
    ]
    upload, match, outgoing, root = spans.get_finished_spans()
    assert upload.attributes["langfuse.trace.name"] == "candidate-ingestion"
    assert match.attributes["langfuse.trace.name"] == "candidate-match"
    assert upload.name == "POST /api/v1/candidate-ingestions"
    assert match.name == "POST /api/v1/candidate-matches"
    assert upload.parent is match.parent is None
    assert root.kind == SpanKind.SERVER and root.name == "GET /probe/{key}"
    assert root.parent.span_id == int("b" * 16, 16)
    assert (
        events[-1]["traceId"]
        == response.json()
        == format(root.context.trace_id, "032x")
        == "a" * 32
    )
    assert events[-2]["traceId"] == format(match.context.trace_id, "032x")
    assert (
        outgoing.kind == SpanKind.CLIENT
        and outgoing.parent.span_id == root.context.span_id
    )
    assert outgoing.attributes["http.status_code"] == 200
    assert "/provider" in str(outgoing.attributes)
    assert "forbidden" not in str([s.attributes for s in (outgoing, root)])
