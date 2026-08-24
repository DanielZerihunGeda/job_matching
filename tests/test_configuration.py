"""Environment-variable contracts shared by local and Compose deployments."""

import pytest
from pydantic import ValidationError

from job_matching.core.config import EmbeddingSettings, PostgresSettings, Settings


def test_application_settings_use_app_prefix(monkeypatch) -> None:
    monkeypatch.setenv("APP_NAME", "Configured API")
    monkeypatch.setenv("APP_ENVIRONMENT", "testing")

    settings = Settings(_env_file=None)

    assert settings.name == "Configured API"
    assert settings.environment == "testing"


def test_postgres_settings_use_component_prefix(monkeypatch) -> None:
    dsn = "postgresql://app:password@postgres:5432/jobs"
    monkeypatch.setenv("POSTGRES_DSN", dsn)
    monkeypatch.setenv("POSTGRES_MIN_POOL_SIZE", "3")
    monkeypatch.setenv("POSTGRES_MAX_POOL_SIZE", "12")

    settings = PostgresSettings(_env_file=None)

    assert settings.dsn.get_secret_value() == dsn
    assert settings.min_pool_size == 3
    assert settings.max_pool_size == 12


def test_function_specific_postgres_prefix_is_not_accepted(monkeypatch) -> None:
    monkeypatch.delenv("POSTGRES_DSN", raising=False)
    monkeypatch.setenv(
        "INGESTION_POSTGRES_DSN",
        "postgresql://legacy:legacy@legacy:5432/legacy",
    )

    settings = PostgresSettings(_env_file=None)

    assert settings.dsn.get_secret_value() == (
        "postgresql://postgres:postgres@localhost/job_matching"
    )


def test_valid_embedding_configuration_loads_and_redacts_secret(monkeypatch) -> None:
    secret = "synthetic-embedding-secret"  # noqa: S105 - redaction sentinel
    monkeypatch.setenv("EMBEDDING_ENDPOINT", "https://embed.example/v1/embeddings")
    monkeypatch.setenv("EMBEDDING_API_KEY", secret)
    monkeypatch.setenv("EMBEDDING_MODEL", "embed-model")
    monkeypatch.setenv("EMBEDDING_DIMENSIONS", "768")
    monkeypatch.setenv("EMBEDDING_TIMEOUT_SECONDS", "12")
    monkeypatch.setenv("EMBEDDING_BATCH_SIZE", "32")

    settings = EmbeddingSettings(_env_file=None)

    assert settings.endpoint == "https://embed.example/v1/embeddings"
    assert settings.model == "embed-model"
    assert settings.dimensions == 768
    assert settings.batch_size == 32
    assert secret not in repr(settings)


@pytest.mark.parametrize(
    ("field", "value"),
    [("dimensions", 0), ("dimensions", 4097), ("batch_size", 0), ("batch_size", 2049)],
)
def test_invalid_embedding_bounds_are_rejected(field: str, value: int) -> None:
    with pytest.raises(ValidationError):
        EmbeddingSettings(_env_file=None, **{field: value})


def test_production_requires_independent_embedding_credentials() -> None:
    with pytest.raises(ValueError, match="EMBEDDING_API_KEY"):
        Settings(
            _env_file=None,
            environment="production",
            service_credential="service-secret",
            retention_days=30,
            neo4j={
                "uri": "neo4j+s://graph.example.com",
                "password": "graph-secret",
            },
            embedding={"api_key": ""},
        )
