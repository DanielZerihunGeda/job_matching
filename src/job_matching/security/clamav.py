"""ClamAV INSTREAM client over a local Unix socket."""

from __future__ import annotations

import asyncio
import struct
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from job_matching.core.config import UploadSettings
from job_matching.domain import ErrorCode, IngestionError


@dataclass(frozen=True, slots=True)
class ScanResult:
    clean: bool
    engine: str
    engine_version: str | None
    signature_version: str | None
    scanned_at: datetime


class ClamAVClient:
    def __init__(self, settings: UploadSettings) -> None:
        self.settings = settings

    async def scan(self, path: Path) -> ScanResult:
        try:
            async with asyncio.timeout(self.settings.clamav_connect_timeout_seconds):
                reader, writer = await asyncio.open_unix_connection(
                    self.settings.clamav_socket
                )
            try:
                writer.write(b"zINSTREAM\0")
                with path.open("rb") as source:
                    while chunk := source.read(64 * 1024):
                        writer.write(struct.pack(">I", len(chunk)))
                        writer.write(chunk)
                        await writer.drain()
                writer.write(struct.pack(">I", 0))
                await writer.drain()
                async with asyncio.timeout(self.settings.clamav_read_timeout_seconds):
                    response = (await reader.readuntil(b"\0")).decode(
                        "utf-8", "replace"
                    )
            finally:
                writer.close()
                await writer.wait_closed()
        except (
            OSError,
            TimeoutError,
            asyncio.IncompleteReadError,
            asyncio.LimitOverrunError,
        ) as exc:
            raise IngestionError(
                ErrorCode.SCANNER_UNAVAILABLE, True, type(exc).__name__
            ) from exc
        if response.endswith(" FOUND\0"):
            return ScanResult(False, "ClamAV", None, None, datetime.now(UTC))
        if not response.endswith(" OK\0"):
            raise IngestionError(
                ErrorCode.SCANNER_UNAVAILABLE, True, "malformed scanner response"
            )
        return ScanResult(True, "ClamAV", None, None, datetime.now(UTC))

    async def ready(self) -> bool:
        try:
            async with asyncio.timeout(self.settings.clamav_connect_timeout_seconds):
                reader, writer = await asyncio.open_unix_connection(
                    self.settings.clamav_socket
                )
                writer.write(b"zPING\0")
                await writer.drain()
                response = await reader.readuntil(b"\0")
                writer.close()
                await writer.wait_closed()
            return response == b"PONG\0"
        except (OSError, TimeoutError, asyncio.IncompleteReadError):
            return False


__all__ = ["ClamAVClient", "ScanResult"]
