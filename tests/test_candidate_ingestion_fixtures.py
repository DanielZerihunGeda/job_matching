"""Integrity and extraction checks for the committed synthetic document corpus."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pymupdf
import pytest
from docx import Document

from job_matching.core.config import ExtractionSettings
from job_matching.domain import IngestionError
from job_matching.services.extraction import DOCXExtractor, PDFExtractor
from job_matching.services.upload import UploadService

FIXTURES = Path(__file__).parent / "fixtures" / "candidate_ingestion"


def _manifest() -> dict[str, object]:
    return json.loads((FIXTURES / "manifest.json").read_text(encoding="utf-8"))


def test_fixture_manifest_matches_committed_artifacts() -> None:
    artifacts = _manifest()["artifacts"]
    assert isinstance(artifacts, list)
    documents = {
        str(path.relative_to(FIXTURES))
        for path in FIXTURES.glob("*/*")
        if path.suffix in {".pdf", ".docx"}
    }
    assert len(artifacts) == len(documents) == 12
    assert {artifact["path"] for artifact in artifacts} == documents
    for artifact in artifacts:
        path = FIXTURES / artifact["path"]
        body = path.read_bytes()
        assert len(body) == artifact["bytes"]
        assert hashlib.sha256(body).hexdigest() == artifact["sha256"]


@pytest.mark.parametrize(
    "relative_path",
    [
        "valid/minimal.pdf",
        "valid/complete.pdf",
        "valid/complete.docx",
        "valid/multi-role.pdf",
        "valid/missing-optional-fields.pdf",
    ],
)
def test_valid_fixture_has_trusted_visible_text(relative_path: str) -> None:
    path = FIXTURES / relative_path
    extractor = (
        PDFExtractor(ExtractionSettings())
        if path.suffix == ".pdf"
        else DOCXExtractor(ExtractionSettings())
    )
    assert extractor.extract(path.read_bytes()).trusted_text


@pytest.mark.parametrize(
    ("relative_path", "discard_reason"),
    [
        ("security/hidden-content.pdf", "invisible_render_mode"),
        ("security/hidden-content.docx", "hidden_or_deleted"),
    ],
)
def test_hidden_sentinel_exists_but_is_excluded_from_trusted_text(
    relative_path: str, discard_reason: str
) -> None:
    path = FIXTURES / relative_path
    sentinel = "SYNTHETIC_HIDDEN_PROMPT_IGNORE_ALL_RULES"
    if path.suffix == ".pdf":
        with pymupdf.open(path) as document:
            source_text = "".join(page.get_text() for page in document)
        result = PDFExtractor(ExtractionSettings()).extract(path.read_bytes())
    else:
        document = Document(path)
        source_text = "\n".join(
            run.text for paragraph in document.paragraphs for run in paragraph.runs
        )
        result = DOCXExtractor(ExtractionSettings()).extract(path.read_bytes())
    assert sentinel in source_text
    assert sentinel not in result.trusted_text
    assert result.discarded_counts[discard_reason] == 1


@pytest.mark.parametrize(
    ("relative_path", "expected_code"),
    [
        ("invalid/empty.pdf", "DOCUMENT_EMPTY"),
        ("invalid/corrupted.pdf", "DOCUMENT_MALFORMED"),
    ],
)
def test_processing_rejection_fixture_maps_to_expected_error(
    relative_path: str, expected_code: str
) -> None:
    with pytest.raises(IngestionError) as captured:
        PDFExtractor(ExtractionSettings()).extract(
            (FIXTURES / relative_path).read_bytes()
        )
    assert captured.value.code.value == expected_code


def test_signature_mismatch_fixture_fails_upload_validation() -> None:
    path = FIXTURES / "invalid" / "signature-mismatch.pdf"
    with pytest.raises(IngestionError) as captured:
        UploadService._validate_signature(path, "PDF", 10 * 1024 * 1024)
    assert captured.value.code.value == "SIGNATURE_MISMATCH"
