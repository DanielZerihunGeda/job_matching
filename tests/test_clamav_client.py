"""ClamAV Unix-socket protocol failure matrix at the OS boundary."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from job_matching.core.config import UploadSettings
from job_matching.domain import ErrorCode, IngestionError
from job_matching.security.clamav import ClamAVClient


class FakeReader:
    def __init__(self, response: bytes | None) -> None:
        self.response = response

    async def readuntil(self, separator: bytes) -> bytes:
        assert separator == b"\0"
        if self.response is None:
            await asyncio.sleep(0.1)
            return b""
        return self.response


class FakeWriter:
    def __init__(self) -> None:
        self.body = bytearray()

    def write(self, value: bytes) -> None:
        self.body.extend(value)

    async def drain(self) -> None:
        pass

    def close(self) -> None:
        pass

    async def wait_closed(self) -> None:
        pass


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("response", "clean"),
    [(b"stream: OK\0", True), (b"stream: Eicar-Test-Signature FOUND\0", False)],
)
async def test_clean_and_malware_responses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, response: bytes, clean: bool
) -> None:
    document = tmp_path / "document"
    document.write_bytes(b"synthetic")
    writer = FakeWriter()

    async def connect(path: Path):
        assert path == tmp_path / "clamd.sock"
        return FakeReader(response), writer

    monkeypatch.setattr(asyncio, "open_unix_connection", connect)
    result = await ClamAVClient(
        UploadSettings(clamav_socket=tmp_path / "clamd.sock")
    ).scan(document)
    assert result.clean is clean
    assert writer.body.startswith(b"zINSTREAM\0")
    assert writer.body.endswith(b"\0\0\0\0")
    assert b"synthetic" in writer.body


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["missing", "malformed", "timeout"])
async def test_scanner_unknown_status_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    document = tmp_path / "document"
    document.write_bytes(b"synthetic")

    async def connect(path: Path):
        if mode == "missing":
            raise FileNotFoundError(path)
        return FakeReader(
            b"unexpected\0" if mode == "malformed" else None
        ), FakeWriter()

    monkeypatch.setattr(asyncio, "open_unix_connection", connect)
    settings = UploadSettings(
        clamav_socket=tmp_path / "clamd.sock",
        clamav_connect_timeout_seconds=0.05,
        clamav_read_timeout_seconds=0.01,
    )
    with pytest.raises(IngestionError) as captured:
        await ClamAVClient(settings).scan(document)
    assert captured.value.code == ErrorCode.SCANNER_UNAVAILABLE
    assert captured.value.retryable
