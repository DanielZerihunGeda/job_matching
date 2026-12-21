"""HTTP instrumentation. Only route templates and safe client URL parts leave the process."""

from urllib.parse import urlsplit

from fastapi import FastAPI
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.trace import SpanKind

from . import adapter


def instrument(app: FastAPI, provider: TracerProvider) -> None:
    FastAPIInstrumentor.instrument_app(
        app,
        tracer_provider=provider,
        excluded_urls=r"^https?://[^/]+/(?:api/v1/)?(?:health|docs|redoc|openapi\.json)(?:[/?]|$)",
        exclude_spans=["receive", "send"],
    )
    httpx = HTTPXClientInstrumentor()
    if not httpx.is_instrumented_by_opentelemetry:
        httpx.instrument(tracer_provider=provider)


def http_attributes(span: ReadableSpan) -> dict:
    attrs = span.attributes or {}
    result = {
        k: v
        for k, v in attrs.items()
        if k
        in {
            "http.method",
            "http.request.method",
            "http.route",
            "http.status_code",
            "http.response.status_code",
        }
        or adapter.is_trace_key(k)
    }
    if span.kind == SpanKind.CLIENT:
        url = urlsplit(str(attrs.get("url.full") or attrs.get("http.url") or ""))
        result["server.address"] = url.hostname or ""
        result["url.path"] = url.path
    return result
