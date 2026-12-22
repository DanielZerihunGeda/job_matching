"""Langfuse's OTLP attribute vocabulary and transport configuration."""

from base64 import b64encode

from opentelemetry import trace

from job_matching.core.config import ObservabilitySettings

PIPELINE_VERSION = "v1"
OBSERVATION = "langfuse.observation."


def trace_attributes(environment: str) -> dict[str, str]:
    return {
        "langfuse.environment": environment,
        "langfuse.trace.metadata.pipeline_version": PIPELINE_VERSION,
    }


def describe(attributes: dict[str, str], name: str | None, **versions: object) -> None:
    if name:
        attributes["langfuse.trace.name"] = name
    for key, value in versions.items():
        attributes[f"langfuse.trace.metadata.{key}"] = str(value)


def observation(span: trace.Span, kind: str, model: str | None) -> None:
    span.set_attribute(OBSERVATION + "type", kind)
    if model:
        span.set_attribute("gen_ai.request.model", model)


def error_status(span: trace.Span, message: str) -> None:
    span.set_attribute(OBSERVATION + "level", "ERROR")
    span.set_attribute(OBSERVATION + "status_message", message)


def usage(span: trace.Span, inputs: int | None, outputs: int | None) -> None:
    for key, count in (("input", inputs), ("output", outputs)):
        if isinstance(count, int):
            span.set_attribute(f"gen_ai.usage.{key}_tokens", count)


def otlp_options(config: ObservabilitySettings) -> tuple[str | None, dict[str, str]]:
    if config.trace_exporter != "langfuse":
        return config.trace_otlp_endpoint, {}
    credentials = f"{config.langfuse_public_key.get_secret_value()}:{config.langfuse_secret_key.get_secret_value()}"
    return config.langfuse_host.rstrip("/") + "/api/public/otel/v1/traces", {
        "Authorization": "Basic " + b64encode(credentials.encode()).decode(),
        "x-langfuse-ingestion-version": "4",
    }


def is_pipeline_key(key: str) -> bool:
    return key.startswith("langfuse.trace.") or key in {
        "langfuse.environment",
        OBSERVATION + "input",
        OBSERVATION + "output",
    }


def output_page(span: trace.Span, number: int, rows: list[str]) -> None:
    field = "output" if number == 1 else f"metadata.output_page_{number}"
    span.set_attribute(OBSERVATION + field, "[" + ",".join(rows) + "]")
