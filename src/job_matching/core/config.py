"""Validated configuration for the single FastAPI application."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

Environment = Literal["development", "testing", "staging", "production"]


class PostgresSettings(BaseSettings):
    dsn: SecretStr = Field(
        default_factory=lambda: SecretStr(
            "postgresql://postgres:postgres@localhost/job_matching"
        )
    )
    schema_name: str = "candidate_ingestion"
    min_pool_size: int = Field(default=2, ge=1, le=100)
    max_pool_size: int = Field(default=10, ge=1, le=200)
    statement_timeout_seconds: float = Field(default=15.0, gt=0)
    lock_timeout_seconds: float = Field(default=5.0, gt=0)
    connect_timeout_seconds: float = Field(default=5.0, gt=0)

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_prefix="POSTGRES_",
        extra="ignore",
    )

    @model_validator(mode="after")
    def validate_pool(self) -> PostgresSettings:
        if self.max_pool_size < self.min_pool_size:
            raise ValueError("PostgreSQL max pool size must be >= min pool size")
        if self.schema_name != "candidate_ingestion":
            raise ValueError("the ingestion schema is fixed to candidate_ingestion")
        return self


class UploadSettings(BaseSettings):
    max_bytes: int = Field(default=10 * 1024 * 1024, ge=1024, le=100 * 1024 * 1024)
    accepted_pdf_mime: str = "application/pdf"
    accepted_docx_mime: str = (
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    )
    temp_directory: Path = Path("/tmp/candidate-ingestion")
    clamav_socket: Path = Path("/run/clamav/clamd.ctl")
    clamav_connect_timeout_seconds: float = Field(default=2.0, gt=0)
    clamav_read_timeout_seconds: float = Field(default=15.0, gt=0)
    api_timeout_seconds: float = Field(default=30.0, gt=0)

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_prefix="UPLOAD_",
        extra="ignore",
    )


class WorkerSettings(BaseSettings):
    poll_interval_seconds: float = Field(default=1.0, gt=0)
    batch_size: int = Field(default=5, ge=1, le=100)
    concurrency: int = Field(default=4, ge=1, le=100)
    llm_concurrency: int = Field(default=2, ge=1, le=100)
    graph_concurrency: int = Field(default=2, ge=1, le=100)
    lease_seconds: float = Field(default=120.0, gt=0)
    heartbeat_seconds: float = Field(default=30.0, gt=0)
    shutdown_grace_seconds: float = Field(default=30.0, ge=0)
    stage_timeout_seconds: float = Field(default=90.0, gt=0)
    max_attempts: int = Field(default=5, ge=1, le=50)
    retry_base_seconds: float = Field(default=2.0, gt=0)
    retry_max_seconds: float = Field(default=300.0, gt=0)

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_prefix="WORKER_",
        extra="ignore",
    )

    @model_validator(mode="after")
    def validate_leases(self) -> WorkerSettings:
        if self.lease_seconds <= self.heartbeat_seconds * 2:
            raise ValueError("lease duration must exceed twice the heartbeat interval")
        if self.lease_seconds <= self.stage_timeout_seconds:
            raise ValueError("lease duration must exceed the stage timeout")
        if self.retry_max_seconds < self.retry_base_seconds:
            raise ValueError("retry maximum must be >= retry base")
        return self


class ExtractionSettings(BaseSettings):
    max_pages: int = Field(default=25, ge=1, le=1000)
    max_characters: int = Field(default=200_000, ge=1_000, le=5_000_000)
    max_docx_entries: int = Field(default=5_000, ge=1, le=100_000)
    min_bbox_intersection_ratio: float = Field(default=0.5, ge=0, le=1)
    min_opacity: float = Field(default=0.15, ge=0, le=1)
    min_contrast_ratio: float = Field(default=1.2, ge=1, le=21)
    include_headers_footers: bool = True
    reject_repaired_pdf: bool = True

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_prefix="EXTRACTION_",
        extra="ignore",
    )


class ProfileSettings(BaseSettings):
    schema_version: Literal["candidate-profile-v2"] = "candidate-profile-v2"

    @field_validator("schema_version", mode="before")
    @classmethod
    def upgrade_profile_version(cls, value: str) -> str:
        return "candidate-profile-v2" if value == "candidate-profile-v1" else value


class LLMSettings(ProfileSettings):
    endpoint: str = "http://localhost:8081/v1/chat/completions"
    api_key: SecretStr = Field(default_factory=lambda: SecretStr(""))
    model: str = "configured-structured-resume-model"
    timeout_seconds: float = Field(default=45.0, gt=0)
    validation_retries: int = Field(default=2, ge=0, le=10)
    max_trusted_text_characters: int = Field(default=200_000, ge=1000)
    prompt_version: str = "resume-parse-v3"

    @field_validator("prompt_version", mode="before")
    @classmethod
    def upgrade_retired(cls, value: str) -> str:
        retired = {"resume-parse-v1", "resume-parse-v2"}
        return "resume-parse-v3" if value in retired else value

    max_output_tokens: int = Field(default=8_000, ge=256, le=16_384)

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_prefix="LLM_",
        extra="ignore",
    )


class EmbeddingSettings(BaseSettings):
    endpoint: str = "http://localhost:8081/v1/embeddings"
    api_key: SecretStr = Field(default_factory=lambda: SecretStr(""))
    model: str = "configured-embedding-model"
    dimensions: int = Field(default=1536, ge=1, le=4096)
    timeout_seconds: float = Field(default=30.0, gt=0, le=120)
    batch_size: int = Field(default=64, ge=1, le=2048)

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_prefix="EMBEDDING_",
        extra="ignore",
    )

    @field_validator("endpoint")
    @classmethod
    def validate_endpoint(cls, value: str) -> str:
        endpoint = value.strip()
        parsed = urlsplit(endpoint)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
        ):
            raise ValueError(
                "EMBEDDING_ENDPOINT must be an HTTP(S) URL without credentials"
            )
        return endpoint

    @field_validator("model")
    @classmethod
    def validate_model(cls, value: str) -> str:
        model = value.strip()
        if not model:
            raise ValueError("EMBEDDING_MODEL must not be empty")
        return model

    def validate_for_environment(self, environment: Environment) -> None:
        if (
            environment in {"staging", "production"}
            and not self.api_key.get_secret_value()
        ):
            raise ValueError("EMBEDDING_API_KEY is required in staging and production")


class SearchSettings(BaseSettings):
    engine: Literal["plan", "agent"] = "plan"
    agent_model: str = ""
    agent_batch_concurrency: int = Field(default=5, ge=1)
    agent_batch_max_queries: int = Field(default=3, ge=1)
    agent_batch_timeout_seconds: float = Field(default=25, gt=0)
    agent_timeout_seconds: float = Field(default=60, gt=0)
    agent_query_timeout_seconds: float = Field(default=10, gt=0)
    name_threshold: float = Field(default=0.85, ge=0, le=1)
    word_match_score: float = Field(default=0.85, ge=0, le=1)
    work_threshold: float = Field(default=0.70, ge=0, le=1)
    candidate_set_limit: int = Field(default=5_000, ge=1, le=100_000)
    exact_semantic_candidate_limit: int = Field(default=200, ge=1, le=10_000)
    ann_overfetch: int = Field(default=10, ge=1, le=100)
    semantic_result_limit: int = Field(default=20_000, ge=1, le=100_000)

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_prefix="SEARCH_",
        extra="ignore",
    )


def normalizer_version(levenshtein: float = 0.85, cosine: float = 0.886) -> str:
    return f"candidate-normalizer-v3-{levenshtein}-{cosine}"


class Neo4jSettings(ProfileSettings):
    mcp_url: str = "http://neo4j-mcp:8000"
    uri: str = "bolt://localhost:7687"
    username: str = "neo4j"
    password: SecretStr = Field(default_factory=lambda: SecretStr(""))
    database: str = "neo4j"
    fuzzy_candidate_limit: int = Field(default=100, ge=1, le=1000)
    levenshtein_threshold: float = Field(default=0.85, gt=0, le=1)
    project_cosine_threshold: float = Field(default=0.886, gt=0, le=1)

    @property
    def normalizer_version(self) -> str:
        return normalizer_version(
            self.levenshtein_threshold, self.project_cosine_threshold
        )

    max_connection_pool_size: int = Field(default=50, ge=1, le=1000)
    connection_acquisition_timeout_seconds: float = Field(default=10.0, gt=0)
    connection_timeout_seconds: float = Field(default=5.0, gt=0)
    max_connection_lifetime_seconds: float = Field(default=3600.0, gt=0)
    liveness_check_timeout_seconds: float = Field(default=30.0, ge=0)
    max_transaction_retry_time_seconds: float = Field(default=60.0, ge=0)
    query_timeout_seconds: float = Field(default=30.0, gt=0)
    startup_timeout_seconds: float = Field(default=60.0, gt=0)
    fetch_size: int = Field(default=1000, ge=1)
    keep_alive: bool = True

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_prefix="NEO4J_",
        extra="ignore",
    )

    @field_validator("uri")
    @classmethod
    def validate_uri(cls, value: str) -> str:
        uri = value.strip()
        parsed = urlsplit(uri)
        allowed = {"bolt", "bolt+s", "bolt+ssc", "neo4j", "neo4j+s", "neo4j+ssc"}
        if parsed.scheme not in allowed or not parsed.hostname:
            raise ValueError(
                "NEO4J_URI must use a supported driver scheme and hostname"
            )
        if parsed.username is not None or parsed.password is not None:
            raise ValueError("NEO4J_URI must not contain credentials")
        return uri

    @field_validator("username", "database")
    @classmethod
    def validate_name(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("value must not be empty")
        return value.strip()

    @property
    def uses_trusted_certificate(self) -> bool:
        return urlsplit(self.uri).scheme in {"bolt+s", "neo4j+s"}

    @property
    def uses_encrypted_transport(self) -> bool:
        return urlsplit(self.uri).scheme in {
            "bolt+s",
            "bolt+ssc",
            "neo4j+s",
            "neo4j+ssc",
        }

    def validate_for_environment(self, environment: Environment) -> None:
        if environment in {"staging", "production"}:
            if not self.uses_trusted_certificate:
                raise ValueError(
                    "certificate-verified Neo4j TLS is required in staging and production"
                )
            if not self.password.get_secret_value():
                raise ValueError("NEO4J_PASSWORD is required in staging and production")


class ObservabilitySettings(BaseSettings):
    log_format: Literal["json"] = "json"
    metric_namespace: str = "candidate_ingestion"
    trace_exporter: Literal["none", "otlp", "langfuse"] = "none"
    capture_payloads: bool = False
    redaction_key: SecretStr = SecretStr("")
    langfuse_host: str = Field("", validation_alias="LANGFUSE_HOST")
    langfuse_base_url: str = Field("", validation_alias="LANGFUSE_BASE_URL")
    langfuse_public_key: SecretStr = Field(
        SecretStr(""), validation_alias="LANGFUSE_PUBLIC_KEY"
    )
    langfuse_secret_key: SecretStr = Field(
        SecretStr(""), validation_alias="LANGFUSE_SECRET_KEY"
    )
    trace_otlp_endpoint: str | None = None
    trace_sample_ratio: float = Field(default=0.1, ge=0, le=1)
    region: str = "local"
    instance_id: str = "local"
    commit_id: str = "unknown"

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_prefix="OBSERVABILITY_",
        populate_by_name=True,
        hide_input_in_errors=True,
        extra="ignore",
    )

    @model_validator(mode="after")
    def validate_exporter(self) -> ObservabilitySettings:
        self.langfuse_host = (
            self.langfuse_host.strip() or self.langfuse_base_url.strip()
        )
        if self.capture_payloads and not self.redaction_key.get_secret_value().strip():
            raise ValueError(
                "OBSERVABILITY_REDACTION_KEY is required for payload capture"
            )
        if self.trace_exporter == "langfuse":
            host = urlsplit(self.langfuse_host)
            if (
                host.scheme != "https"
                or not host.hostname
                or host.username is not None
                or host.query
                or host.fragment
                or host.path.strip("/")
                or not self.langfuse_public_key.get_secret_value().strip()
                or not self.langfuse_secret_key.get_secret_value().strip()
            ):
                raise ValueError(
                    "Langfuse requires an HTTPS origin and both project keys"
                )
        if self.trace_exporter == "otlp" and not self.trace_otlp_endpoint:
            raise ValueError(
                "OTLP trace endpoint is required when the OTLP exporter is enabled"
            )
        return self


class Settings(BaseSettings):
    name: str = "Job Matching API"
    version: str = "0.1.0"
    environment: Environment = "development"
    debug: bool = False
    docs_enabled: bool = True
    service_credential: SecretStr = Field(
        default_factory=lambda: SecretStr("development-only")
    )
    service_identity: str = "local-client"
    retention_days: int | None = Field(default=None, ge=1, le=3650)
    health_timeout_seconds: float = Field(default=3.0, gt=0)
    postgres: PostgresSettings = Field(default_factory=PostgresSettings)
    upload: UploadSettings = Field(default_factory=UploadSettings)
    worker: WorkerSettings = Field(default_factory=WorkerSettings)
    extraction: ExtractionSettings = Field(default_factory=ExtractionSettings)
    llm: LLMSettings = Field(default_factory=LLMSettings)
    embedding: EmbeddingSettings = Field(default_factory=EmbeddingSettings)
    search: SearchSettings = Field(default_factory=SearchSettings)
    neo4j: Neo4jSettings = Field(default_factory=Neo4jSettings)
    observability: ObservabilitySettings = Field(default_factory=ObservabilitySettings)

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_prefix="APP_",
        extra="ignore",
    )

    @model_validator(mode="after")
    def validate_deployment(self) -> Settings:
        if self.environment in {"staging", "production"}:
            if not self.service_credential.get_secret_value():
                raise ValueError("APP_SERVICE_CREDENTIAL is required")
            if self.retention_days is None:
                raise ValueError("APP_RETENTION_DAYS is required before deployment")
            self.embedding.validate_for_environment(self.environment)
            self.neo4j.validate_for_environment(self.environment)
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()


__all__ = [
    "Environment",
    "EmbeddingSettings",
    "ExtractionSettings",
    "LLMSettings",
    "Neo4jSettings",
    "ObservabilitySettings",
    "PostgresSettings",
    "SearchSettings",
    "Settings",
    "UploadSettings",
    "WorkerSettings",
    "get_settings",
]
