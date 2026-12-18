"""Security branch tests at the scanner boundary."""

from datetime import UTC, datetime
from pathlib import Path

import pytest

from job_matching.security.clamav import ScanResult
from tests.test_upload_api import FakeRepository, FakeScanner


def test_synthetic_malware_scan_result_carries_no_scanner_payload() -> None:
    result = ScanResult(False, "ClamAV", "1", "synthetic-signatures", datetime.now(UTC))
    assert result.clean is False
    assert not hasattr(result, "payload")


@pytest.mark.asyncio
async def test_scanner_fake_is_an_external_boundary(tmp_path: Path) -> None:
    scanner = FakeScanner(clean=False)
    path = tmp_path / "synthetic.bin"
    path.write_bytes(b"synthetic-malware-test-signature")
    result = await scanner.scan(path)
    assert not result.clean
    assert FakeRepository().commands == []
