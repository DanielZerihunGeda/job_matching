"""Public contract tests for secure durable upload acceptance."""

from __future__ import annotations

import io
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import pytest

from job_matching.core.config import Settings, UploadSettings
from job_matching.domain import JobStage, JobState
from job_matching.main import create_app
from job_matching.repositories import AcceptanceCommand
from job_matching.schemas import AcceptedIngestion, IngestionStatus
from job_matching.security.clamav import ScanResult


class FakeRepository:
    def __init__(self) -> None:
        self.accepted: dict[tuple[str, str, str], AcceptedIngestion] = {}
        self.commands: list[AcceptanceCommand] = []

    async def find_accepted(
        self, caller_id: str, source_message_id: str, idempotency_key: str
    ) -> AcceptedIngestion | None:
        return self.accepted.get((caller_id, source_message_id, idempotency_key))

    async def accept(self, command: AcceptanceCommand) -> AcceptedIngestion:
        self.commands.append(command)
        key = (command.caller_id, command.source_message_id, command.idempotency_key)
        accepted = AcceptedIngestion(
            jobId=uuid4(), status="QUEUED", statusUrl="/placeholder"
        )
        accepted.status_url = f"/api/v1/candidate-ingestions/{accepted.job_id}"
        self.accepted[key] = accepted
        return accepted

    async def status(self, caller_id: str, job_id: UUID) -> IngestionStatus | None:
        if caller_id != "local-client":
            return None
        now = datetime.now(UTC)
        return IngestionStatus(
            jobId=job_id,
            state=JobState.QUEUED,
            stage=JobStage.ACCEPTANCE,
            acceptedAt=now,
            updatedAt=now,
            attemptCount=0,
            retryable=False,
        )


class FakeScanner:
    def __init__(self, clean: bool = True) -> None:
        self.clean = clean
        self.calls = 0
        self.last_path: Path | None = None

    async def scan(self, path: Path) -> ScanResult:
        self.calls += 1
        self.last_path = path
        return ScanResult(
            self.clean, "test-clamav", "1", "synthetic", datetime.now(UTC)
        )

    async def ready(self) -> bool:
        return True


def docx_bytes() -> bytes:
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr("word/document.xml", "<w:document/>")
    return stream.getvalue()


@pytest.fixture
def api(tmp_path: Path) -> tuple[httpx.AsyncClient, FakeRepository, FakeScanner]:
    repository, scanner = FakeRepository(), FakeScanner()
    settings = Settings(
        environment="testing",
        service_credential="test-secret",
        retention_days=30,
        upload=UploadSettings(temp_directory=tmp_path, max_bytes=1024 * 1024),
    )
    app = create_app(settings, ingestion_repository=repository, clamav_client=scanner)
    client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    )
    return client, repository, scanner


@pytest.mark.asyncio
async def test_clean_pdf_returns_202_only_after_durable_acceptance(
    api: tuple[httpx.AsyncClient, FakeRepository, FakeScanner],
) -> None:
    client, repository, scanner = api
    body = b"%PDF-1.7\nsynthetic\n%%EOF"
    response = await client.post(
        "/api/v1/candidate-ingestions",
        headers={
            "Authorization": "Bearer test-secret",
            "Idempotency-Key": "delivery-1",
            "X-Document-Size": str(len(body)),
        },
        data={"telegramId": "123456789", "sourceMessageId": "message-7"},
        files={"document": ("resume.pdf", body, "application/pdf")},
    )
    await client.aclose()
    assert response.status_code == 202
    assert response.json()["status"] == "QUEUED"
    assert len(repository.commands) == 1
    assert repository.commands[0].document.body == body
    assert scanner.calls == 1
    assert scanner.last_path is not None and not scanner.last_path.exists()


@pytest.mark.asyncio
async def test_duplicate_delivery_returns_original_without_rescan(
    api: tuple[httpx.AsyncClient, FakeRepository, FakeScanner],
) -> None:
    client, repository, scanner = api
    headers = {"Authorization": "Bearer test-secret", "Idempotency-Key": "duplicate-1"}
    data = {"telegramId": "99", "sourceMessageId": "message-99"}
    first = await client.post(
        "/api/v1/candidate-ingestions",
        headers=headers,
        data=data,
        files={
            "document": (
                "resume.docx",
                docx_bytes(),
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        },
    )
    second = await client.post(
        "/api/v1/candidate-ingestions",
        headers=headers,
        data=data,
        files={"document": ("anything.pdf", b"not-a-pdf", "application/pdf")},
    )
    await client.aclose()
    assert first.status_code == second.status_code == 202
    assert first.json()["jobId"] == second.json()["jobId"]
    assert len(repository.commands) == scanner.calls == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("filename", "mime", "body", "code"),
    [
        ("resume.exe", "application/pdf", b"%PDF-", "UNSUPPORTED_EXTENSION"),
        ("resume.pdf.exe.pdf", "application/pdf", b"%PDF-", "UNSUPPORTED_EXTENSION"),
        ("resume.pdf", "text/plain", b"%PDF-", "INVALID_MIME"),
        ("resume.pdf", "application/pdf", b"PK-not-pdf", "SIGNATURE_MISMATCH"),
        (
            "resume.docx",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            b"PK-invalid",
            "SIGNATURE_MISMATCH",
        ),
    ],
)
async def test_format_mismatch_matrix_is_rejected_without_persistence(
    api: tuple[httpx.AsyncClient, FakeRepository, FakeScanner],
    filename: str,
    mime: str,
    body: bytes,
    code: str,
) -> None:
    client, repository, _ = api
    response = await client.post(
        "/api/v1/candidate-ingestions",
        headers={
            "Authorization": "Bearer test-secret",
            "Idempotency-Key": f"case-{code}",
        },
        data={"telegramId": "42", "sourceMessageId": f"message-{code}"},
        files={"document": (filename, body, mime)},
    )
    await client.aclose()
    assert response.status_code == 422
    assert response.json()["error"]["code"] == code
    assert repository.commands == []


@pytest.mark.asyncio
async def test_authentication_and_status_are_safe(
    api: tuple[httpx.AsyncClient, FakeRepository, FakeScanner],
) -> None:
    client, _, _ = api
    unauthorized = await client.get(f"/api/v1/candidate-ingestions/{uuid4()}")
    status_response = await client.get(
        f"/api/v1/candidate-ingestions/{uuid4()}",
        headers={"Authorization": "Bearer test-secret"},
    )
    await client.aclose()
    assert unauthorized.status_code == 401
    assert unauthorized.headers["www-authenticate"] == "Bearer"
    assert status_response.status_code == 200
    text = status_response.text
    assert "telegram" not in text.lower()
    assert "candidate" not in text.lower()


@pytest.mark.asyncio
async def test_malware_and_false_declared_size_never_persist(
    api: tuple[httpx.AsyncClient, FakeRepository, FakeScanner],
) -> None:
    client, repository, scanner = api
    scanner.clean = False
    body = b"%PDF-1.7\nsynthetic"
    malware = await client.post(
        "/api/v1/candidate-ingestions",
        headers={"Authorization": "Bearer test-secret", "Idempotency-Key": "malware"},
        data={"telegramId": "1", "sourceMessageId": "malware-message"},
        files={"document": ("resume.pdf", body, "application/pdf")},
    )
    mismatch = await client.post(
        "/api/v1/candidate-ingestions",
        headers={
            "Authorization": "Bearer test-secret",
            "Idempotency-Key": "size",
            "X-Document-Size": str(len(body) + 1),
        },
        data={"telegramId": "1", "sourceMessageId": "size-message"},
        files={"document": ("resume.pdf", body, "application/pdf")},
    )
    await client.aclose()
    assert malware.status_code == 400
    assert malware.json()["error"]["code"] == "MALWARE_DETECTED"
    assert mismatch.status_code == 422
    assert mismatch.json()["error"]["code"] == "FILE_TOO_LARGE"
    assert repository.commands == []
    assert scanner.last_path is not None and not scanner.last_path.exists()


@pytest.mark.asyncio
async def test_request_body_guard_rejects_before_multipart_parsing(
    api: tuple[httpx.AsyncClient, FakeRepository, FakeScanner],
) -> None:
    client, repository, scanner = api
    response = await client.post(
        "/api/v1/candidate-ingestions",
        headers={
            "Authorization": "Bearer test-secret",
            "Idempotency-Key": "oversized-body",
        },
        data={"telegramId": "1", "sourceMessageId": "oversized"},
        files={
            "document": (
                "resume.pdf",
                b"%PDF-" + b"x" * (2 * 1024 * 1024),
                "application/pdf",
            )
        },
    )
    await client.aclose()
    assert response.status_code == 413
    assert response.json()["error"]["code"] == "FILE_TOO_LARGE"
    assert repository.commands == []
    assert scanner.calls == 0
