"""Bounded upload validation and durable acceptance service."""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
import tempfile
import zipfile
from collections.abc import Callable
from pathlib import Path, PurePath
from typing import Any, Protocol

from fastapi import UploadFile

from job_matching.core.config import Settings
from job_matching.domain import ErrorCode, IngestionError
from job_matching.observability import enrich_event, metrics, pseudonymous_candidate
from job_matching.repositories import (
    AcceptanceCommand,
    IngestionRepository,
    ValidatedDocument,
)
from job_matching.schemas import AcceptedIngestion, SubmissionMetadata
from job_matching.security.clamav import ScanResult
from job_matching.tracing import set_trace, stage

_SAFE_FILENAME = re.compile(r"[^A-Za-z0-9._ -]+")
_DANGEROUS_INNER_SUFFIXES = {
    ".pdf",
    ".docx",
    ".exe",
    ".com",
    ".bat",
    ".cmd",
    ".js",
    ".sh",
    ".scr",
}


class Scanner(Protocol):
    async def scan(self, path: Path) -> ScanResult: ...


class UploadService:
    def __init__(
        self, settings: Settings, repository: IngestionRepository, scanner: Scanner
    ) -> None:
        self.settings = settings
        self.repository = repository
        self.scanner = scanner

    async def submit(
        self,
        *,
        caller_id: str,
        metadata: SubmissionMetadata,
        idempotency_key: str,
        upload: UploadFile,
        declared_size: int | None,
        request_id: str,
        trace_id: str,
    ) -> AcceptedIngestion:
        path = None
        try:
            with stage("upload.validate") as validation:
                validation.input(
                    {
                        "declared_mime": upload.content_type,
                        "declared_size": declared_size,
                    }
                )
                replay = await self.repository.find_accepted(
                    caller_id, metadata.source_message_id, idempotency_key
                )
                if replay is not None:
                    validation.output({"idempotent_replay": True})
                    validation.outcome("idempotent_replay")
                    set_trace(jobId=replay.job_id)
                    enrich_event(jobId=str(replay.job_id), outcome="idempotent_replay")
                    return replay
                if declared_size is not None and (
                    declared_size <= 0 or declared_size > self.settings.upload.max_bytes
                ):
                    raise IngestionError(ErrorCode.FILE_TOO_LARGE, False)
                if (
                    upload.size is not None
                    and upload.size > self.settings.upload.max_bytes
                ):
                    raise IngestionError(ErrorCode.FILE_TOO_LARGE, False)

                display_filename, format_name = self._validate_name(upload.filename)
                expected_mime = (
                    self.settings.upload.accepted_pdf_mime
                    if format_name == "PDF"
                    else self.settings.upload.accepted_docx_mime
                )
                if upload.content_type != expected_mime:
                    raise IngestionError(ErrorCode.INVALID_MIME, False)

                self.settings.upload.temp_directory.mkdir(
                    mode=0o700, parents=True, exist_ok=True
                )
                descriptor, raw_path = tempfile.mkstemp(
                    prefix="upload-", dir=self.settings.upload.temp_directory
                )
                path = Path(raw_path)
                os.chmod(path, 0o600)
                digest = hashlib.sha256()
                byte_count = 0
                with os.fdopen(descriptor, "wb") as target:
                    while chunk := await upload.read(64 * 1024):
                        byte_count += len(chunk)
                        if byte_count > self.settings.upload.max_bytes:
                            raise IngestionError(ErrorCode.FILE_TOO_LARGE, False)
                        digest.update(chunk)
                        await self._blocking(target.write, chunk)
                    await self._blocking(target.flush)
                if byte_count == 0:
                    raise IngestionError(ErrorCode.SIGNATURE_MISMATCH, False)
                if declared_size is not None and declared_size != byte_count:
                    raise IngestionError(
                        ErrorCode.FILE_TOO_LARGE, False, "declared size mismatch"
                    )
                await self._blocking(
                    self._validate_signature,
                    path,
                    format_name,
                    self.settings.upload.max_bytes,
                )
                validation.counts(byteCount=byte_count)
                validation.output(
                    {
                        "extension": "." + format_name.lower(),
                        "sniffed_mime": expected_mime,
                        "size": byte_count,
                        "sha256": digest.hexdigest(),
                        "idempotent_replay": False,
                    }
                )
            with stage("clamav.scan") as scan_stage:
                scan_stage.input({"size":byte_count,"mime":expected_mime})
                scan = await self.scanner.scan(path)
                verdict = "clean" if scan.clean else "infected"
                scan_stage.outcome(verdict)
                scan_stage.output({"verdict": verdict})
            if not scan.clean:
                metrics.increment(
                    "uploads_total",
                    outcome="rejected",
                    error_code=ErrorCode.MALWARE_DETECTED.value,
                    format=format_name,
                )
                raise IngestionError(ErrorCode.MALWARE_DETECTED, False)
            body = await self._blocking(path.read_bytes)
            command = AcceptanceCommand(
                caller_id=caller_id,
                source_message_id=metadata.source_message_id,
                idempotency_key=idempotency_key,
                telegram_id=metadata.telegram_id,
                request_id=request_id,
                trace_id=trace_id,
                retention_days=self.settings.retention_days or 30,
                document=ValidatedDocument(
                    display_filename=display_filename,
                    format=format_name,
                    mime_type=expected_mime,
                    body=body,
                    sha256=digest.digest(),
                    scan_engine=scan.engine,
                    scan_engine_version=scan.engine_version,
                    scan_signature_version=scan.signature_version,
                    scanned_at=scan.scanned_at,
                ),
            )
            try:
                with stage("postgresql.accept") as acceptance:
                    acceptance.input({"size":byte_count,"format":format_name,"scan":verdict})
                    accepted = await self.repository.accept(command)
                    set_trace(jobId=accepted.job_id)
            except IngestionError:
                raise
            except Exception as exc:
                raise IngestionError(
                    ErrorCode.PERSISTENCE_FAILURE, True, type(exc).__name__
                ) from exc
            enrich_event(
                jobId=str(accepted.job_id),
                candidateRef=pseudonymous_candidate(
                    metadata.telegram_id,
                    self.settings.service_credential.get_secret_value().encode(),
                ),
                format=format_name,
                byteCount=byte_count,
                scanOutcome="clean",
            )
            metrics.increment("uploads_total", outcome="accepted", format=format_name)
            return accepted
        finally:
            await upload.close()
            try:
                if path:
                    await self._blocking(path.unlink, missing_ok=True)
            except OSError:
                # No path is logged. Failure is surfaced as a safe operational signal.
                metrics.increment("temporary_file_cleanup_total", outcome="error")

    @staticmethod
    def _validate_name(raw_name: str | None) -> tuple[str, str]:
        if not raw_name:
            raise IngestionError(ErrorCode.UNSUPPORTED_EXTENSION, False)
        basename = raw_name.replace("\\", "/").rsplit("/", 1)[-1]
        suffixes = [suffix.lower() for suffix in PurePath(basename).suffixes]
        if not suffixes or suffixes[-1] not in {".pdf", ".docx"}:
            raise IngestionError(ErrorCode.UNSUPPORTED_EXTENSION, False)
        if any(suffix in _DANGEROUS_INNER_SUFFIXES for suffix in suffixes[:-1]):
            raise IngestionError(ErrorCode.UNSUPPORTED_EXTENSION, False)
        sanitized = _SAFE_FILENAME.sub("_", basename).strip(" .")[:160]
        if not sanitized:
            sanitized = f"resume{suffixes[-1]}"
        return sanitized, "PDF" if suffixes[-1] == ".pdf" else "DOCX"

    async def _blocking(self, function: Callable[...,Any], *args: object, **kwargs: object):
        """Isolate blocking filesystem/container work outside deterministic tests."""

        if self.settings.environment == "testing":
            return function(*args, **kwargs)
        return await asyncio.to_thread(function, *args, **kwargs)

    @staticmethod
    def _validate_signature(path: Path, format_name: str, max_bytes: int) -> None:
        if format_name == "PDF":
            with path.open("rb") as source:
                if not source.read(5) == b"%PDF-":
                    raise IngestionError(ErrorCode.SIGNATURE_MISMATCH, False)
            return
        try:
            with zipfile.ZipFile(path) as archive:
                entries = archive.infolist()
                names = {entry.filename for entry in entries}
                if (
                    "[Content_Types].xml" not in names
                    or "word/document.xml" not in names
                ):
                    raise IngestionError(ErrorCode.SIGNATURE_MISMATCH, False)
                total = 0
                for entry in entries:
                    normalized = PurePath(entry.filename)
                    if (
                        normalized.is_absolute()
                        or ".." in normalized.parts
                        or entry.flag_bits & 1
                    ):
                        raise IngestionError(ErrorCode.SIGNATURE_MISMATCH, False)
                    total += entry.file_size
                    if total > max_bytes * 20:
                        raise IngestionError(ErrorCode.SIGNATURE_MISMATCH, False)
                archive.testzip()
        except (zipfile.BadZipFile, OSError, RuntimeError) as exc:
            raise IngestionError(
                ErrorCode.SIGNATURE_MISMATCH, False, type(exc).__name__
            ) from exc


__all__ = ["Scanner", "UploadService"]
