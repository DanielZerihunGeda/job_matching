"""Trusted visible-text behavior tests with synthetic documents."""

from io import BytesIO

import pymupdf
import pytest
from docx import Document

from job_matching.core.config import ExtractionSettings
from job_matching.domain import ErrorCode, IngestionError
from job_matching.services.extraction import DOCXExtractor, PDFExtractor


def synthetic_pdf(text: str) -> bytes:
    document = pymupdf.open()
    page = document.new_page()
    page.insert_text((72, 72), text, color=(0, 0, 0))
    body = document.tobytes()
    document.close()
    return body


def synthetic_docx() -> bytes:
    document = Document()
    paragraph = document.add_paragraph("Visible ")
    hidden = paragraph.add_run("SYNTHETIC_HIDDEN_SENTINEL")
    hidden.font.hidden = True
    table = document.add_table(rows=1, cols=2)
    table.cell(0, 0).text = "Table A"
    table.cell(0, 1).text = "Table B"
    stream = BytesIO()
    document.save(stream)
    return stream.getvalue()


def test_pdf_extractor_uses_layout_and_returns_repeatable_trusted_text() -> None:
    extractor = PDFExtractor(ExtractionSettings())
    first = extractor.extract(synthetic_pdf("Synthetic Resume"))
    second = extractor.extract(synthetic_pdf("Synthetic Resume"))
    assert first.trusted_text == second.trusted_text == "Synthetic Resume"
    assert first.digest == second.digest


def test_docx_extractor_is_separate_and_excludes_hidden_content() -> None:
    result = DOCXExtractor(ExtractionSettings()).extract(synthetic_docx())
    assert "Visible" in result.trusted_text
    assert "Table A Table B" in result.trusted_text
    assert "SYNTHETIC_HIDDEN_SENTINEL" not in result.trusted_text
    assert result.trust_metadata["geometry"] == "not_applicable"


def test_empty_pdf_is_terminal_and_cannot_reach_llm() -> None:
    document = pymupdf.open()
    document.new_page()
    body = document.tobytes()
    document.close()
    with pytest.raises(IngestionError) as captured:
        PDFExtractor(ExtractionSettings()).extract(body)
    assert captured.value.code == ErrorCode.DOCUMENT_EMPTY
