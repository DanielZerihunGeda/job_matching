"""Process tracing and the vendor-neutral pipeline stage API."""

from collections.abc import Callable, Generator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Literal, Self

from opentelemetry import trace
from opentelemetry.context import Context
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExporter
from opentelemetry.sdk.trace.sampling import ParentBased, TraceIdRatioBased
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

from job_matching.core.config import Settings

from . import adapter
from .http import http_attributes
from .privacy import DocumentText as DocumentText
from .privacy import Privacy

_active = ContextVar["Tracing | None"]("tracing", default=None)


class PipelineProcessor(BatchSpanProcessor):
    def on_end(self, span: ReadableSpan) -> None:
        current = _current.get()
        if current and current.pending is not None:
            current.pending.append((self, span))
            return
        self.submit(span, current.attributes if current else {})

    def submit(self, span: ReadableSpan, metadata: dict[str, str]) -> None:
        http = span.kind in (trace.SpanKind.CLIENT, trace.SpanKind.SERVER)
        if http or metadata:
            # Auto-instrumentation can include query strings and exception messages.
            attributes = http_attributes(span) if http else dict(span.attributes or {})
            attributes.update(metadata)
            span = ReadableSpan(
                name=span.name,
                context=span.context,
                parent=span.parent,
                resource=span.resource,
                kind=span.kind,
                start_time=span.start_time,
                end_time=span.end_time,
                instrumentation_scope=span.instrumentation_scope,
                status=trace.Status(span.status.status_code),
                attributes=attributes,
            )
        super().on_end(span)


class Tracing:
    def __init__(
        self,
        settings: Settings,
        exporter: SpanExporter | None = None,
        *,
        privacy: Callable[[object], str] | None = None,
    ):
        self.privacy = privacy
        self.settings = settings
        config = settings.observability
        self.provider = TracerProvider(
            sampler=ParentBased(TraceIdRatioBased(config.trace_sample_ratio)),
            resource=Resource.create(
                {
                    "service.name": "job-matching",
                    "service.version": settings.version,
                    "deployment.environment": settings.environment,
                    "deployment.region": config.region,
                    "service.instance.id": config.instance_id,
                }
            ),
        )
        if exporter is None and config.trace_exporter != "none":
            endpoint, headers = adapter.otlp_options(config)
            exporter = OTLPSpanExporter(
                endpoint=endpoint, headers=headers or None, timeout=5
            )
        if exporter:
            self.provider.add_span_processor(PipelineProcessor(exporter))

    def __enter__(self) -> Self:
        self.token = _active.set(self)
        return self

    def __exit__(self, *args: object) -> None:
        _active.reset(self.token)
        self.provider.shutdown()


_default: Tracing | None = None


def configure_tracing(settings: Settings) -> Tracing:
    global _default
    if override := _active.get():
        return override
    if _default is None:
        _default = Tracing(settings)
        trace.set_tracer_provider(_default.provider)
    return _default


@dataclass
class Trace:
    root: trace.Span
    attributes: dict[str, str]
    privacy: Privacy
    pending: list[tuple[PipelineProcessor, ReadableSpan]] | None = None


_current = ContextVar[Trace | None]("pipeline_trace", default=None)


def register_name(name: str) -> None:
    if current := _current.get():
        current.privacy.register_name(name)


def set_trace(name: str | None = None, **versions: object) -> None:
    if current := _current.get():
        adapter.describe(current.attributes, name, **versions)
        current.root.set_attributes(current.attributes)


class Stage:
    def __init__(self, span: trace.Span):
        self._span = span

    @property
    def capturing(self) -> bool:
        runtime = _active.get() or _default
        return bool(
            runtime
            and runtime.settings.observability.capture_payloads
            and self._span.is_recording()
        )

    def _payload(self, field: str, value: object) -> None:
        runtime = _active.get() or _default
        if runtime and self.capturing:
            current = _current.get()
            if current:
                try:
                    safe = (runtime.privacy or current.privacy)(value)
                except Exception:
                    # Unserializable data must never fall back to an unmasked repr.
                    safe = "[omitted]"
                self._span.set_attribute(adapter.OBSERVATION + field, safe)

    def outcome(self, value: str, error_code: str | None = None) -> None:
        self._span.set_attribute("outcome", value)
        if error_code:
            self._span.set_attribute("errorCode", error_code)
            self._span.set_status(trace.StatusCode.ERROR)

    def counts(self, **counts: int) -> None:
        self._span.set_attributes(counts)

    def metadata(self, **values: object) -> None:
        for key, value in values.items():
            self._payload("metadata." + key, value)

    def parameters(self, value: object) -> None:
        self._payload("model.parameters", value)

    def input(self, value: object) -> None:
        self._payload("input", value)

    def output(self, value: object) -> None:
        self._payload("output", value)

    def usage(self, inputs: int | None, outputs: int | None = None) -> None:
        adapter.usage(self._span, inputs, outputs)


@contextmanager
def trace_scope(
    span: trace.Span | None = None, *, defer: bool = False
) -> Generator[None]:
    span = span or trace.get_current_span()
    current = _current.get()
    if current:
        span.set_attributes(current.attributes)
        yield
        return
    runtime = _active.get() or _default
    attrs = adapter.trace_attributes(
        runtime.settings.environment if runtime else "development"
    )
    key = (
        runtime.settings.observability.redaction_key.get_secret_value().encode()
        if runtime
        else b""
    )
    # Only the short upload path needs to wait for its database-assigned job ID.
    scope = Trace(
        span,
        attrs,
        Privacy(key, span.get_span_context().trace_id),
        [] if defer else None,
    )
    token = _current.set(scope)
    span.set_attributes(attrs)
    try:
        yield
    finally:
        _current.reset(token)
        for processor, finished in scope.pending or ():
            processor.submit(finished, attrs)


def traceparent() -> str | None:
    current = _current.get()
    parent = trace.set_span_in_context(current.root) if current else None
    carrier: dict[str, str] = {}
    TraceContextTextMapPropagator().inject(carrier, context=parent)
    return carrier.get("traceparent")


@contextmanager
def worker_stage(
    name: str, parent: str | None, job_id: str, role: str, attempt: int
) -> Generator[Stage]:
    context = TraceContextTextMapPropagator().extract(
        {"traceparent": parent or ""}, context=Context()
    )
    with trace.use_span(
        trace.get_current_span(context),
        record_exception=False,
        set_status_on_exception=False,
    ):
        with stage(name) as call:
            set_trace("candidate-ingestion", jobId=job_id)
            call.counts(attemptNumber=attempt)
            trace.get_current_span().set_attribute("workerRole", role)
            yield call


def current_stage() -> Stage:
    return Stage(trace.get_current_span())


def trace_id() -> str | None:
    context = trace.get_current_span().get_span_context()
    return trace.format_trace_id(context.trace_id) if context.is_valid else None


@contextmanager
def stage(
    name: str, *, kind: Literal["span", "generation"] = "span", model: str | None = None
) -> Generator[Stage]:
    runtime = _active.get() or _default
    tracer = trace.get_tracer(
        "job_matching", tracer_provider=runtime.provider if runtime else None
    )
    with tracer.start_as_current_span(
        name, record_exception=False, set_status_on_exception=False
    ) as span:
        with trace_scope(span):
            adapter.observation(span, kind, model)
            span.set_attribute("outcome", "success")
            try:
                yield Stage(span)
            except BaseException:
                span.set_attribute("outcome", "error")
                span.set_status(trace.StatusCode.ERROR)
                raise
