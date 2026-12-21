"""Apply the HTTP allowlist before auto-instrumentation writes to an SDK span."""

from urllib.parse import urlsplit

from fastapi import FastAPI
from opentelemetry import trace
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor

from . import adapter, pipeline_tracer

_HTTP_FIELDS = {
    "http.method",
    "http.request.method",
    "http.route",
    "http.status_code",
    "http.response.status_code",
}


class _HTTPSpan(trace.Span):
    """ASGI writes request attributes again after start_span, including the full URL."""

    def __init__(self, span: trace.Span, kind: trace.SpanKind):
        self.span = span
        self.kind = kind

    def set_attribute(self, key, value):
        if key in _HTTP_FIELDS or adapter.is_pipeline_key(key):
            self.span.set_attribute(key, value)
        elif self.kind == trace.SpanKind.CLIENT and key in {"url.full", "http.url"}:
            url = urlsplit(str(value))
            self.span.set_attribute("server.address", url.hostname or "")
            self.span.set_attribute("url.path", url.path)

    def set_attributes(self, attributes):
        for key, value in (attributes or {}).items():
            self.set_attribute(key, value)

    def set_status(self, status, description=None):
        self.span.set_status(
            status.status_code if isinstance(status, trace.Status) else status
        )

    # Framework exceptions and events can contain raw request or provider data.
    def record_exception(self, *args, **kwargs):
        pass

    def add_event(self, *args, **kwargs):
        pass

    def update_name(self, name):
        self.span.update_name(name)

    def get_span_context(self):
        return self.span.get_span_context()

    def is_recording(self):
        return self.span.is_recording()

    def end(self, end_time=None):
        self.span.end(end_time)


class _HTTPTracer(trace.Tracer):
    def __init__(self, scope: str):
        self.scope = scope

    def start_span(
        self,
        name,
        context=None,
        kind=trace.SpanKind.INTERNAL,
        attributes=None,
        links=None,
        start_time=None,
        record_exception=True,
        set_status_on_exception=True,
        **kwargs,
    ):
        span = pipeline_tracer(self.scope).start_span(
            name,
            context=context,
            kind=kind,
            links=links,
            start_time=start_time,
            record_exception=False,
            set_status_on_exception=False,
        )
        safe = _HTTPSpan(span, kind)
        if safe.is_recording():
            safe.set_attributes(attributes)
        return safe

    def start_as_current_span(self, *args, **kwargs):
        end = kwargs.pop("end_on_exit", True)
        return trace.use_span(self.start_span(*args, **kwargs), end_on_exit=end)


class _HTTPProvider(trace.TracerProvider):
    def get_tracer(self, instrumenting_module_name, *args, **kwargs):
        return _HTTPTracer(instrumenting_module_name)


def instrument(app: FastAPI) -> None:
    provider = _HTTPProvider()
    FastAPIInstrumentor.instrument_app(
        app,
        tracer_provider=provider,
        excluded_urls=r"^https?://[^/]+/(?:api/v1/)?(?:health|docs|redoc|openapi\.json)(?:[/?]|$)",
        exclude_spans=["receive", "send"],
    )
    httpx = HTTPXClientInstrumentor()
    if not httpx.is_instrumented_by_opentelemetry:
        httpx.instrument(tracer_provider=provider)
