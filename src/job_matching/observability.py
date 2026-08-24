"""PII-safe wide events, bounded metrics, and durable trace correlation."""

from __future__ import annotations

import contextvars
import hashlib
import hmac
import json
import logging
import re
import time
from collections import Counter
from dataclasses import dataclass, field
from typing import Any
from uuid import uuid4

from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from starlette.datastructures import Headers
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from job_matching.core.config import Settings

logger = logging.getLogger("job_matching")
audit_logger = logging.getLogger("job_matching.security_audit")
tracer = trace.get_tracer("job_matching.candidate_ingestion")
_tracing_configured = False

_SAFE_FIELDS = frozenset(
    {
        "timestamp",
        "eventType",
        "requestId",
        "traceId",
        "jobId",
        "candidateRef",
        "method",
        "path",
        "workerRole",
        "stage",
        "state",
        "outcome",
        "errorCode",
        "exceptionType",
        "statusCode",
        "retryCount",
        "durationMs",
        "environment",
        "region",
        "instanceId",
        "serviceVersion",
        "commitId",
        "format",
        "byteCount",
        "scanOutcome",
        "dependency",
        "dependencyDurationMs",
        "attemptNumber",
        "leaseDurationMs",
        "claimedAgeMs",
        "retryable",
        "modelId",
        "embeddingModel",
        "embeddingDimensions",
        "embeddingEntityCount",
        "schemaVersion",
        "inputTokens",
        "outputTokens",
        "pageCount",
        "sectionCount",
        "trustedCharacterCount",
        "discardedCounts",
        "outboxId",
        "snapshotId",
        "projectionVersion",
        "createdCounts",
        "reusedCounts",
        "fuzzyDecisions",
        "indexReadiness",
        "migrationCount",
        "telemetryClass",
        "documentId",
        "securityOutcome",
        "searchPlanVersion",
        "aliasCatalogVersion",
        "requirementCounts",
        "resolutionStatusCounts",
        "resolutionMethodCounts",
        "candidatePoolSize",
        "semanticPath",
        "returnedMatchCount",
        "extractionDurationMs",
        "resolutionDurationMs",
        "neo4jDurationMs",
        "scoringDurationMs",
    }
)
_SAFE_ID = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
_current_event: contextvars.ContextVar[dict[str, Any] | None] = contextvars.ContextVar(
    "wide_event", default=None
)


def configure_logging() -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(_JsonFormatter())
    logger.handlers.clear()
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False
    audit_handler = logging.StreamHandler()
    audit_handler.setFormatter(_JsonFormatter())
    audit_logger.handlers.clear()
    audit_logger.addHandler(audit_handler)
    audit_logger.setLevel(logging.INFO)
    audit_logger.propagate = False


def configure_tracing(settings: Settings) -> None:
    """Configure one safe process tracer; span callers add allowlisted metadata only."""

    global tracer, _tracing_configured
    if _tracing_configured:
        return
    provider = TracerProvider(
        resource=Resource.create(
            {
                "service.name": "job-matching",
                "service.version": settings.version,
                "deployment.environment": settings.environment,
                "deployment.region": settings.observability.region,
                "service.instance.id": settings.observability.instance_id,
            }
        )
    )
    if settings.observability.trace_exporter == "otlp":
        exporter = OTLPSpanExporter(endpoint=settings.observability.trace_otlp_endpoint)
        provider.add_span_processor(BatchSpanProcessor(exporter))
    trace.set_tracer_provider(provider)
    tracer = trace.get_tracer("job_matching.candidate_ingestion")
    _tracing_configured = True


class _JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = (
            record.msg
            if isinstance(record.msg, dict)
            else {"eventType": "invalid_log_shape"}
        )
        return json.dumps(safe_event(payload), separators=(",", ":"), default=str)


def safe_event(values: dict[str, Any]) -> dict[str, Any]:
    """Allowlist event serialization so domain models cannot leak through logging."""

    safe: dict[str, Any] = {}
    for key, value in values.items():
        if key not in _SAFE_FIELDS:
            continue
        if isinstance(value, (str, int, float, bool)) or value is None:
            safe[key] = value
        elif isinstance(value, dict) and key in {
            "discardedCounts",
            "createdCounts",
            "reusedCounts",
            "fuzzyDecisions",
            "indexReadiness",
            "requirementCounts",
            "resolutionStatusCounts",
            "resolutionMethodCounts",
        }:
            safe[key] = {
                str(k)[:64]: v
                for k, v in value.items()
                if isinstance(v, (int, float, bool, str))
            }
    return safe


def enrich_event(**values: Any) -> None:
    event = _current_event.get()
    if event is not None:
        event.update(safe_event(values))


def pseudonymous_candidate(telegram_id: int, key: bytes) -> str:
    return hmac.new(key, str(telegram_id).encode(), hashlib.sha256).hexdigest()[:24]


@dataclass(slots=True)
class MetricRegistry:
    """Small bounded-label registry with Prometheus text exposition."""

    counters: Counter[tuple[str, tuple[tuple[str, str], ...]]] = field(
        default_factory=Counter
    )
    gauges: dict[tuple[str, tuple[tuple[str, str], ...]], float] = field(
        default_factory=dict
    )
    sums: Counter[tuple[str, tuple[tuple[str, str], ...]]] = field(
        default_factory=Counter
    )
    counts: Counter[tuple[str, tuple[tuple[str, str], ...]]] = field(
        default_factory=Counter
    )

    _allowed_labels = frozenset(
        {"role", "stage", "state", "outcome", "error_code", "format", "dependency"}
    )

    def _key(
        self, name: str, labels: dict[str, str]
    ) -> tuple[str, tuple[tuple[str, str], ...]]:
        if any(key not in self._allowed_labels for key in labels):
            raise ValueError(
                "metric label is not bounded by the observability contract"
            )
        if any(not _SAFE_ID.fullmatch(value) for value in labels.values()):
            raise ValueError("metric label contains an unsafe value")
        return name, tuple(sorted(labels.items()))

    def increment(self, name: str, **labels: str) -> None:
        self.counters[self._key(name, labels)] += 1

    def observe(self, name: str, value: float, **labels: str) -> None:
        key = self._key(name, labels)
        self.sums[key] += value
        self.counts[key] += 1

    def gauge(self, name: str, value: float, **labels: str) -> None:
        self.gauges[self._key(name, labels)] = value

    def render(self, namespace: str) -> str:
        lines: list[str] = []
        for (name, labels), value in sorted(self.counters.items()):
            lines.append(f"{namespace}_{name}{_format_labels(labels)} {value}")
        for (name, labels), value in sorted(self.gauges.items()):
            lines.append(f"{namespace}_{name}{_format_labels(labels)} {value}")
        for (name, labels), value in sorted(self.sums.items()):
            lines.append(f"{namespace}_{name}_sum{_format_labels(labels)} {value}")
            lines.append(
                f"{namespace}_{name}_count{_format_labels(labels)} {self.counts[(name, labels)]}"
            )
        return "\n".join(lines) + "\n"


def _format_labels(labels: tuple[tuple[str, str], ...]) -> str:
    return (
        ""
        if not labels
        else "{" + ",".join(f'{key}="{value}"' for key, value in labels) + "}"
    )


metrics = MetricRegistry()


class WideEventMiddleware:
    def __init__(self, app: ASGIApp, settings: Settings) -> None:
        self.app = app
        self.settings = settings

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started = time.perf_counter()
        headers = Headers(scope=scope)
        request_id = headers.get("x-request-id")
        if request_id is None or not _SAFE_ID.fullmatch(request_id):
            request_id = str(uuid4())
        trace_id = _trace_id(headers.get("traceparent")) or uuid4().hex
        state = scope.setdefault("state", {})
        state["request_id"] = request_id
        state["trace_id"] = trace_id
        event = {
            "eventType": "http_request_complete",
            "requestId": request_id,
            "traceId": trace_id,
            "method": scope.get("method"),
            "path": scope.get("path"),
            "environment": self.settings.environment,
            "region": self.settings.observability.region,
            "instanceId": self.settings.observability.instance_id,
            "serviceVersion": self.settings.version,
            "commitId": self.settings.observability.commit_id,
        }
        token = _current_event.set(event)

        async def observe_send(message: Message) -> None:
            if message["type"] == "http.response.start":
                status_code = int(message["status"])
                event.update(
                    statusCode=status_code,
                    outcome="success" if status_code < 400 else "rejected",
                )
            await send(message)

        try:
            await self.app(scope, receive, observe_send)
        except BaseException:
            event.update(statusCode=500, outcome="error", errorCode="INTERNAL_ERROR")
            raise
        finally:
            event["durationMs"] = round((time.perf_counter() - started) * 1000, 3)
            metrics.observe(
                "http_request_duration_seconds",
                (time.perf_counter() - started),
                outcome=str(event.get("outcome", "error")),
            )
            logger.info(safe_event(event))
            _current_event.reset(token)


def _trace_id(traceparent: str | None) -> str | None:
    if traceparent and re.fullmatch(r"00-[0-9a-f]{32}-[0-9a-f]{16}-0[01]", traceparent):
        return traceparent.split("-")[1]
    return None


__all__ = [
    "MetricRegistry",
    "WideEventMiddleware",
    "audit_logger",
    "configure_logging",
    "configure_tracing",
    "enrich_event",
    "logger",
    "metrics",
    "pseudonymous_candidate",
    "safe_event",
    "tracer",
]
