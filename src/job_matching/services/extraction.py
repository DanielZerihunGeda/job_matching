"""Separate bounded PDF and DOCX trusted-text extractors."""

from __future__ import annotations

import hashlib
import io
import re
import zipfile
from dataclasses import dataclass, field
from importlib.metadata import version
from typing import Any, Protocol

import pymupdf
from docx import Document as DocxDocument
from docx.document import Document as DocxDocumentType
from docx.table import Table
from docx.text.paragraph import Paragraph

from job_matching.core.config import ExtractionSettings
from job_matching.domain import ErrorCode, IngestionError


@dataclass(frozen=True, slots=True)
class ExtractionResult:
    trusted_text: str
    extractor: str
    extractor_version: str
    page_or_section_count: int
    discarded_counts: dict[str, int] = field(default_factory=dict)
    trust_metadata: dict[str, str | int | float | bool] = field(default_factory=dict)

    @property
    def digest(self) -> bytes:
        return hashlib.sha256(self.trusted_text.encode("utf-8")).digest()


class DocumentExtractor(Protocol):
    def extract(self, body: bytes) -> ExtractionResult: ...


class PDFExtractor:
    def __init__(self, settings: ExtractionSettings) -> None:
        self.settings = settings

    def extract(self, body: bytes) -> ExtractionResult:
        discarded: dict[str, int] = {}
        try:
            with pymupdf.open(stream=body, filetype="pdf") as document:
                if document.needs_pass:
                    raise IngestionError(ErrorCode.DOCUMENT_ENCRYPTED, False)
                if document.is_repaired and self.settings.reject_repaired_pdf:
                    raise IngestionError(ErrorCode.DOCUMENT_REPAIRED, False)
                if document.page_count <= 0:
                    raise IngestionError(ErrorCode.DOCUMENT_EMPTY, False)
                if document.page_count > self.settings.max_pages:
                    raise IngestionError(ErrorCode.DOCUMENT_RESOURCE_LIMIT, False)
                pages: list[str] = []
                for page in document:
                    traces = page.get_texttrace()
                    accepted: list[tuple[float, float, str]] = []
                    structures = page.get_text(
                        "dict", sort=False, flags=pymupdf.TEXTFLAGS_TEXT
                    )
                    for block in structures.get("blocks", []):
                        for line in block.get("lines", []):
                            for span in line.get("spans", []):
                                text = str(span.get("text", ""))
                                if not text.strip():
                                    continue
                                bbox = pymupdf.Rect(span["bbox"])
                                if (
                                    self._intersection_ratio(bbox, page.rect)
                                    < self.settings.min_bbox_intersection_ratio
                                ):
                                    discarded["outside_page_area"] = (
                                        discarded.get("outside_page_area", 0) + 1
                                    )
                                    continue
                                trace = self._matching_trace(bbox, traces)
                                if trace is None:
                                    discarded["render_unknown"] = (
                                        discarded.get("render_unknown", 0) + 1
                                    )
                                    continue
                                opacity = float(trace.get("opacity", 1.0))
                                render_mode = int(trace.get("type", 0))
                                if opacity < self.settings.min_opacity:
                                    discarded["transparent"] = (
                                        discarded.get("transparent", 0) + 1
                                    )
                                    continue
                                if render_mode == 3:
                                    discarded["invisible_render_mode"] = (
                                        discarded.get("invisible_render_mode", 0) + 1
                                    )
                                    continue
                                if (
                                    self._contrast_ratio(int(span.get("color", 0)))
                                    < self.settings.min_contrast_ratio
                                ):
                                    discarded["low_contrast"] = (
                                        discarded.get("low_contrast", 0) + 1
                                    )
                                    continue
                                accepted.append(
                                    (round(bbox.y0, 2), round(bbox.x0, 2), text)
                                )
                    accepted.sort(key=lambda item: (item[0], item[1]))
                    pages.append("\n".join(item[2] for item in accepted))
                trusted = self._normalize_structure("\f".join(pages))
        except IngestionError:
            raise
        except (pymupdf.FileDataError, RuntimeError, ValueError) as exc:
            raise IngestionError(
                ErrorCode.DOCUMENT_MALFORMED, False, type(exc).__name__
            ) from exc
        self._validate_output(trusted)
        return ExtractionResult(
            trusted_text=trusted,
            extractor="pymupdf-layout",
            extractor_version=version("pymupdf"),
            page_or_section_count=len(pages),
            discarded_counts=discarded,
            trust_metadata={
                "geometry": "crop-rotation-effective-page-rect",
                "visibility": "trace-opacity-render-mode-white-background-contrast",
            },
        )

    @staticmethod
    def _intersection_ratio(span: pymupdf.Rect, page: pymupdf.Rect) -> float:
        if span.is_empty or span.get_area() <= 0:
            return 0.0
        return (span & page).get_area() / span.get_area()

    @staticmethod
    def _matching_trace(
        span: pymupdf.Rect, traces: list[dict[str, Any]]
    ) -> dict[str, Any] | None:
        matches = [
            trace
            for trace in traces
            if pymupdf.Rect(trace.get("bbox", (0, 0, 0, 0))).intersects(span)
        ]
        return max(
            matches,
            key=lambda trace: (pymupdf.Rect(trace["bbox"]) & span).get_area(),
            default=None,
        )

    @staticmethod
    def _contrast_ratio(color: int) -> float:
        channels = ((color >> 16) & 255, (color >> 8) & 255, color & 255)
        converted = [
            channel / 255 / 12.92
            if channel / 255 <= 0.03928
            else ((channel / 255 + 0.055) / 1.055) ** 2.4
            for channel in channels
        ]
        luminance = (
            0.2126 * converted[0] + 0.7152 * converted[1] + 0.0722 * converted[2]
        )
        return 1.05 / (luminance + 0.05)

    @staticmethod
    def _normalize_structure(value: str) -> str:
        lines = [re.sub(r"[ \t\r]+", " ", line).strip() for line in value.splitlines()]
        return "\n".join(line for line in lines if line).strip()

    def _validate_output(self, trusted: str) -> None:
        if not trusted:
            raise IngestionError(ErrorCode.DOCUMENT_EMPTY, False)
        if len(trusted) > self.settings.max_characters:
            raise IngestionError(ErrorCode.DOCUMENT_RESOURCE_LIMIT, False)


class DOCXExtractor:
    def __init__(self, settings: ExtractionSettings) -> None:
        self.settings = settings

    def extract(self, body: bytes) -> ExtractionResult:
        try:
            with zipfile.ZipFile(io.BytesIO(body)) as archive:
                if len(archive.infolist()) > self.settings.max_docx_entries:
                    raise IngestionError(ErrorCode.DOCUMENT_RESOURCE_LIMIT, False)
            document = DocxDocument(io.BytesIO(body))
            values: list[str] = []
            hidden = 0
            for item in self._iter_body(document):
                if isinstance(item, Paragraph):
                    text, count = self._visible_paragraph(item)
                    hidden += count
                    if text:
                        values.append(text)
                else:
                    for row in item.rows:
                        cells: list[str] = []
                        for cell in row.cells:
                            parts = [
                                self._visible_paragraph(p)[0] for p in cell.paragraphs
                            ]
                            cells.append(" ".join(part for part in parts if part))
                        if any(cells):
                            values.append("\t".join(cells))
            if self.settings.include_headers_footers:
                for section in document.sections:
                    for container in (section.header, section.footer):
                        for paragraph in container.paragraphs:
                            text, count = self._visible_paragraph(paragraph)
                            hidden += count
                            if text:
                                values.append(text)
            trusted = PDFExtractor._normalize_structure("\n".join(values))
        except IngestionError:
            raise
        except (zipfile.BadZipFile, KeyError, ValueError, OSError) as exc:
            raise IngestionError(
                ErrorCode.DOCUMENT_MALFORMED, False, type(exc).__name__
            ) from exc
        PDFExtractor(self.settings)._validate_output(trusted)
        return ExtractionResult(
            trusted_text=trusted,
            extractor="python-docx-visible",
            extractor_version=version("python-docx"),
            page_or_section_count=max(1, len(document.sections)),
            discarded_counts={"hidden_or_deleted": hidden},
            trust_metadata={
                "geometry": "not_applicable",
                "headersFootersIncluded": self.settings.include_headers_footers,
            },
        )

    @staticmethod
    def _iter_body(document: DocxDocumentType) -> list[Paragraph | Table]:
        return list(document.iter_inner_content())

    @staticmethod
    def _visible_paragraph(paragraph: Paragraph) -> tuple[str, int]:
        visible: list[str] = []
        hidden = 0
        for run in paragraph.runs:
            xml = run._element
            vanished = (
                run.font.hidden is True
                or xml.xpath("./w:rPr/w:vanish")
                or xml.xpath("ancestor::w:del")
            )
            if vanished:
                hidden += 1
            else:
                visible.append(run.text)
        return "".join(visible).strip(), hidden


def extractor_for(format_name: str, settings: ExtractionSettings) -> DocumentExtractor:
    if format_name == "PDF":
        return PDFExtractor(settings)
    if format_name == "DOCX":
        return DOCXExtractor(settings)
    raise IngestionError(ErrorCode.DOCUMENT_MALFORMED, False)


__all__ = [
    "DOCXExtractor",
    "DocumentExtractor",
    "ExtractionResult",
    "PDFExtractor",
    "extractor_for",
]
