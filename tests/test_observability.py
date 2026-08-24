"""Wide-event, bounded metrics, and redaction contract tests."""

import json

import pytest

from job_matching.observability import (
    MetricRegistry,
    pseudonymous_candidate,
    safe_event,
)


def test_allowlist_serializer_drops_pii_and_document_content() -> None:
    sentinel = "SYNTHETIC_SECRET_PII_SENTINEL"
    event = safe_event(
        {
            "eventType": "durable_attempt_complete",
            "requestId": "request-1",
            "telegramId": 123,
            "filename": sentinel,
            "trustedText": sentinel,
            "prompt": sentinel,
            "credentials": sentinel,
            "errorMessage": sentinel,
        }
    )
    serialized = json.dumps(event)
    assert event == {"eventType": "durable_attempt_complete", "requestId": "request-1"}
    assert sentinel not in serialized


def test_candidate_correlation_is_keyed_and_not_the_telegram_id() -> None:
    reference = pseudonymous_candidate(123456789, b"test-key")
    assert reference == pseudonymous_candidate(123456789, b"test-key")
    assert "123456789" not in reference
    assert reference != pseudonymous_candidate(123456789, b"other-key")


def test_metrics_reject_high_cardinality_labels() -> None:
    registry = MetricRegistry()
    registry.increment("attempts_total", role="api", outcome="success")
    with pytest.raises(ValueError):
        registry.increment("attempts_total", job_id="1")


def test_embedding_events_allow_metadata_but_drop_text_vectors_and_secrets() -> None:
    sentinel = "embedding-sensitive-sentinel"
    event = safe_event(
        {
            "eventType": "durable_attempt_complete",
            "embeddingModel": "owned-model",
            "embeddingDimensions": 768,
            "embeddingEntityCount": 3,
            "embeddingText": sentinel,
            "embedding": [0.1, 0.2],
            "providerResponse": sentinel,
            "apiKey": sentinel,
        }
    )

    assert event == {
        "eventType": "durable_attempt_complete",
        "embeddingModel": "owned-model",
        "embeddingDimensions": 768,
        "embeddingEntityCount": 3,
    }
    assert sentinel not in json.dumps(event)
