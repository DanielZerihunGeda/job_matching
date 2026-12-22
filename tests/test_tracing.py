import json

from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from job_matching.core.config import ObservabilitySettings, Settings
from job_matching.tracing import Tracing, set_trace, stage


def settings(capture=True, ratio=1):
    return Settings(
        environment="testing",
        observability=ObservabilitySettings(
            _env_file=None,
            capture_payloads=capture,
            trace_sample_ratio=ratio,
            redaction_key="synthetic",
        ),
    )


def test_generation_attributes_and_trace_versions():
    spans = InMemorySpanExporter()
    with Tracing(settings(), spans):
        with stage("extract", kind="generation", model="model") as call:
            set_trace("candidate-match", prompt_version="p1")
            call.input({"prompt": "hello"})
            call.output({"answer": 42})
            call.usage(10, 20)
    attrs = spans.get_finished_spans()[0].attributes
    assert attrs["langfuse.observation.type"] == "generation"
    assert json.loads(attrs["langfuse.observation.input"]) == {"prompt": "hello"}
    assert json.loads(attrs["langfuse.observation.output"]) == {"answer": 42}
    assert attrs["gen_ai.request.model"] == "model"
    assert attrs["gen_ai.usage.input_tokens"] == 10
    assert attrs["gen_ai.usage.output_tokens"] == 20
    assert attrs["langfuse.trace.name"] == "candidate-match"
    assert attrs["langfuse.trace.metadata.pipeline_version"] == "v1"
    assert attrs["langfuse.trace.metadata.prompt_version"] == "p1"
    assert attrs["langfuse.environment"] == "testing"


def test_payload_switch_and_single_hook():
    for capture in (False, True):
        spans = InMemorySpanExporter()
        seen = []

        def sentinel(value, seen=seen):
            seen.append(value)
            return "safe"

        with Tracing(settings(capture), spans, privacy=sentinel):
            with stage("parse") as call:
                call.input("private1")
                call.output("private2")
                call.metadata(response="private3")
                call.parameters({"prompt": "private4"})
                call.counts(items=3)
        span = spans.get_finished_spans()[0]
        assert seen == (
            ["private1", "private2", "private3", {"prompt": "private4"}]
            if capture
            else []
        )
        assert "private" not in str(span.attributes)
        assert span.attributes["items"] == 3
        assert span.end_time >= span.start_time
        assert span.status.is_ok
        assert ("langfuse.observation.input" in span.attributes) == capture


def test_export_configuration(monkeypatch):
    import pytest
    from pydantic import ValidationError

    from job_matching.tracing.adapter import otlp_options

    with pytest.raises(ValidationError):
        ObservabilitySettings(_env_file=None, capture_payloads=True)
    monkeypatch.setenv("OBSERVABILITY_TRACE_EXPORTER", "langfuse")
    with pytest.raises(ValidationError):
        ObservabilitySettings(_env_file=None)
    monkeypatch.setenv("LANGFUSE_HOST", "https://example.org/")
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "public")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "private")
    config = ObservabilitySettings(_env_file=None)
    endpoint, headers = otlp_options(config)
    assert endpoint == "https://example.org/api/public/otel/v1/traces"
    assert headers["Authorization"] == "Basic cHVibGljOnByaXZhdGU="
    assert "private" not in repr(config)


def test_langfuse_base_url_works_with_blank_or_missing_host(monkeypatch):
    monkeypatch.setenv("LANGFUSE_BASE_URL", "https://cloud.example.org")
    monkeypatch.delenv("LANGFUSE_HOST", raising=False)
    assert (
        ObservabilitySettings(_env_file=None).langfuse_host
        == "https://cloud.example.org"
    )
    monkeypatch.setenv("LANGFUSE_HOST", "")
    assert (
        ObservabilitySettings(_env_file=None).langfuse_host
        == "https://cloud.example.org"
    )
    monkeypatch.setenv("LANGFUSE_HOST", "https://regional.example.org")
    assert (
        ObservabilitySettings(_env_file=None).langfuse_host
        == "https://regional.example.org"
    )


def test_parent_sampling_and_export_failure():
    from opentelemetry import trace
    from opentelemetry.trace.propagation.tracecontext import (
        TraceContextTextMapPropagator,
    )

    for ratio, flag in [(0, "01"), (1, "00")]:
        spans = InMemorySpanExporter()
        with Tracing(settings(ratio=ratio), spans):
            with stage("root"):
                pass
            parent = TraceContextTextMapPropagator().extract(
                {"traceparent": f"00-{'1' * 32}-{'2' * 16}-{flag}"}
            )
            with trace.use_span(trace.get_current_span(parent)), stage("child"):
                pass
        assert [s.name for s in spans.get_finished_spans()] == (
            ["root"] if ratio else ["child"]
        )

    class Unavailable(InMemorySpanExporter):
        def export(self, spans):
            raise TimeoutError

    with Tracing(settings(), Unavailable()), stage("safe"):
        pass


def test_adapter_owns_attribute_names():
    from pathlib import Path

    assert [
        p.name
        for p in Path("src/job_matching").rglob("*.py")
        if "langfuse." in p.read_text()
    ] == ["adapter.py"]


def test_masking_before_truncation_and_trace_local_names():
    import hashlib
    import re

    from pydantic import BaseModel

    from job_matching.tracing import DocumentText, register_name

    class Contact(BaseModel):
        full_name: str
        telegramId: int
        links: list[str]

    text = "x " * 998 + "one@example.org" + " " * 5989
    spans = InMemorySpanExporter()
    with Tracing(settings(), spans):
        for _ in range(2):
            with stage("attempt") as parent:
                parent.input(
                    [
                        DocumentText(text),
                        "instruction" * 400,
                        "Ada Blue",
                        "one@example.org",
                    ]
                )
                register_name("Ada Blue")
                with stage("nested") as call:
                    call.input(
                        {
                            "contact": Contact(
                                full_name="Ada Blue", telegramId=456, links=["private"]
                            ),
                            "text": "ADA BLUE one@example.org +251 91 555 1212 (212) 555-1212 091-234-5678 https://example.org/path @ada_dev Telegram ID: 12345 github.com/ada",
                        }
                    )
                    call.output({"detail": "界" * 40000})
    a, b, c, _ = spans.get_finished_spans()
    payload = a.attributes["langfuse.observation.input"]
    assert not any(
        v in payload
        for v in (
            "Ada Blue",
            "ADA BLUE",
            "private",
            "456,",
            "one@",
            "555-1212",
            "091-",
            "example.org",
            "@ada",
            "ID: 12345",
            "github.com",
        )
    )
    assert "[TELEGRAM_" in payload and "[URL_" in payload
    assert payload.count("[NAME_") == 2
    assert (
        re.search(r"\[EMAIL_[0-9a-f]+\]", payload)[0]
        != re.search(
            r"\[EMAIL_[0-9a-f]+\]", c.attributes["langfuse.observation.input"]
        )[0]
    )
    doc, instruction, before, email = json.loads(
        b.attributes["langfuse.observation.input"]
    )
    assert email in payload and before == "Ada Blue"
    assert len(instruction) == 4400
    assert "one" not in doc
    assert (
        doc[2000:]
        == f"…[truncated 2000 of 8000 chars, sha256={hashlib.sha256(text.encode()).hexdigest()}]"
    )
    capped = a.attributes["langfuse.observation.output"]
    assert "truncated" in capped and len(capped.encode()) <= 32768


def test_synthetic_contacts_never_reach_span_attributes():
    import re
    from pathlib import Path

    from job_matching.core.config import ExtractionSettings
    from job_matching.services.extraction import extractor_for
    from job_matching.tracing import DocumentText

    contacts = set()
    spans = InMemorySpanExporter()
    with Tracing(settings(), spans):
        for path in Path("tests/fixtures/candidate_ingestion/valid").glob("*"):
            text = (
                extractor_for(path.suffix[1:].upper(), ExtractionSettings())
                .extract(path.read_bytes())
                .trusted_text
            )
            contacts.update(
                re.findall(r"[\w.-]+@[\w.-]+|https?://\S+|\+1 202-555-\d+", text)
            )
            with stage("extract") as call:
                call.output(DocumentText(text))
                call.metadata(full=text)
    assert len(contacts) >= 8
    for span in spans.get_finished_spans():
        assert all(contact not in str(span.attributes) for contact in contacts)


def test_metadata_field_names_and_nested_contact_values_are_private():
    spans = InMemorySpanExporter()
    with Tracing(settings(), spans), stage("generation") as call:
        call.metadata(full_name="Private Alias", telegramId=1245, phone="private")
        call.output(
            {
                "telegram_id": 1245,
                "email": "a@b.test",
                "text": "Telegram ID 1245 a@b.test portfolio.example.design/resume",
            }
        )
    attrs = spans.get_finished_spans()[0].attributes
    assert all(
        t not in str(attrs)
        for t in ("Private Alias", "private", "a@b.test", "portfolio.example.design")
    )
    payload = json.loads(attrs["langfuse.observation.output"])
    assert payload["telegram_id"].startswith("[TELEGRAM_")
    assert payload["telegram_id"] in payload["text"]
    assert payload["email"] in payload["text"]


def test_large_candidate_pool_preserves_every_row_under_the_per_value_cap():
    spans = InMemorySpanExporter()
    with Tracing(settings(), spans), stage("matching.score") as call:
        call.output_rows(
            {"rank": i, "email": "test@example.org", "detail": "a" * 150}
            for i in range(500)
        )
    attrs = spans.get_finished_spans()[0].attributes
    pages = [
        v
        for k, v in attrs.items()
        if k == "langfuse.observation.output"
        or k.startswith("langfuse.observation.metadata.output_page_")
    ]
    assert all(len(v.encode()) <= 32768 and "test@example.org" not in v for v in pages)
    assert [row["rank"] for page in pages for row in json.loads(page)] == list(
        range(500)
    )


def test_contacts_with_punctuation_and_nonbreaking_spaces():
    spans = InMemorySpanExporter()
    with Tracing(settings(), spans), stage("contacts") as call:
        call.input(
            {
                "url": "https://ada.design/work",
                "text": "https://ada.design/work. ada.design/work phone-091-234-5678 +251 911 23 45 67 Telegram ID (12345)",
            }
        )
    data = json.loads(
        spans.get_finished_spans()[0].attributes["langfuse.observation.input"]
    )
    assert data["url"] + "." in data["text"]
    assert data["text"].count("[PHONE_") == 2
    assert "[TELEGRAM_" in data["text"] and "ada.design" not in data["text"]


def test_long_dotted_document_keeps_its_prefix_and_digest():
    import hashlib

    from job_matching.tracing import DocumentText

    original = "A." * 100_000
    spans = InMemorySpanExporter()
    with Tracing(settings(), spans), stage("extract") as call:
        call.output(DocumentText(original))
    text = json.loads(
        spans.get_finished_spans()[0].attributes["langfuse.observation.output"]
    )
    assert text.startswith("A." * 1000 + "…[truncated 2000 of 200000 chars")
    assert hashlib.sha256(original.encode()).hexdigest() in text


def test_export_failure_does_not_log_exception_content(caplog):
    from job_matching.observability import metrics

    before = metrics.render("test")

    class Unavailable(InMemorySpanExporter):
        def export(self, spans):
            raise TimeoutError("sensitive-provider-detail")

    with Tracing(settings(), Unavailable()), stage("safe"):
        pass
    assert "sensitive-provider-detail" not in caplog.text
    assert "test_trace_export_failures_total" in metrics.render("test")
    assert before != metrics.render("test")


def test_date_exemption_keeps_local_numbers_private():
    from job_matching.tracing.privacy import Privacy

    masked = Privacy(b"test", 1)(
        "0911-12-3456 and 0911-10-11-12 between 2021-06-2023-01"
    )
    assert masked.count("[PHONE_") == 2 and "0911" not in masked
    assert "2021-06-2023-01" in masked


def test_entity_names_dates_and_metrics_stay_readable():
    from job_matching.tracing.privacy import Privacy

    privacy = Privacy(b"test", 1)
    privacy.register_name("Ada Blue")
    public = [
        "Python",
        "Upwork",
        "Ease Engineering",
        "2024-03-01",
        "2024-03",
        "2021-06 – 2023-01",
        "Recall@5",
        "P@10",
        "user@domain",
    ]
    masked = json.loads(
        privacy(
            {
                "candidate": {
                    "full_name": "Ada Blue",
                    "email": "a@b.com",
                    "phone": "0911234567",
                },
                "entities": [{"name": v} for v in public],
                "project": {"name": "Ada Blue Portfolio"},
                "contacts": [
                    "+251 911 234 567",
                    "0911234567",
                    "(415) 555-0100",
                    "@daniel_dev",
                    "a@b.com",
                ],
            }
        )
    )
    assert [v["name"] for v in masked["entities"]] == public
    assert masked["project"]["name"] == masked["candidate"]["full_name"] + " Portfolio"
    assert "Ada Blue" not in str(masked)
    assert [v.split("_")[0] for v in masked["contacts"]] == ["[PHONE"] * 3 + [
        "[TELEGRAM",
        "[EMAIL",
    ]
