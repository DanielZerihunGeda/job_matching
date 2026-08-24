# Extract trusted text from PDF and DOCX resumes

## Objective
Produce trusted visible resume text and extraction metadata from validated PDF or DOCX documents while discarding hidden, out-of-area, or otherwise untrustworthy content.

## Source traceability
- Roadmap: `flowcharts/documents/parsing_workflow.mermaid` — nodes A–G and discard branches X1–X2.
- Roadmap: `flowcharts/documents/document_uploading_workflow.mermaid` — accepted PDF/DOCX formats.

## Scope
- PyMuPDF layout-aware PDF extraction using spans and metadata.
- A separate DOCX extractor with the same trusted-text result contract.
- Page-area, visibility, resource, malformed-input, and empty-document handling.

## Non-goals
- Do not perform OCR unless a later roadmap explicitly adds it.
- Do not parse resume semantics or write graph entities.
- Do not introduce chunk nodes or text embeddings.

## Interfaces and contracts
- Input is a PostgreSQL-retained, already security-validated document and immutable document metadata.
- Output contains trusted text, safe structural metadata, extractor/version, discarded-span counts by reason, and extraction outcome.
- The trusted text is stage-internal PII. It is persisted only in the protected parsed-artifact area required for replay and never returned by the status API.

## Dependencies
- Depends on: `02-postgres-ingestion-schema.md`, `04-durable-job-worker.md`.
- Enables: `06-structured-resume-parsing.md`.

## Applicable skills
- `pymupdf`: supported import, layout-aware extraction, document lifetime, malformed/encrypted inputs, and verification.
- `logging-best-practices`: safe stage event and measurements.

## Implementation requirements
1. Use `import pymupdf`; remove `pypdf` from this new PDF path and verify the installed PyMuPDF API version before implementation.
2. Open retained bytes through a bounded worker operation and keep the `Document` alive while accessing pages and text structures.
3. Reject password-protected inputs that cannot be authenticated, repaired documents that violate the chosen policy, over-limit page counts, decompression/resource bombs, malformed PDFs, and configured processing timeouts with stable codes.
4. Extract layout-aware dictionaries or raw dictionaries containing spans, bounding boxes, opacity/render information, color, font, and page metadata needed by the roadmap.
5. Define a valid page area from the effective page/crop box and rotation. Discard spans outside it or without a meaningful intersection; record only aggregate discard counts.
6. Apply deterministic visibility checks for text/background contrast, opacity, render mode, clipping, and rendered presence. Treat uncertain visibility conservatively and test the threshold policy.
7. Preserve reading order using coordinates and documented ordering rules. Normalize only structural whitespace; do not rewrite candidate content.
8. Reject an empty trusted-text result rather than sending it to the LLM.
9. Implement DOCX through a separate extractor. Exclude hidden/deleted content where the format exposes it, preserve visible paragraph/table ordering, and emit the same trusted-text contract with format-specific metadata.
10. Do not apply PDF coordinate rules to DOCX. Record which trust checks are not applicable instead of claiming equivalent geometric validation.
11. Enforce output length and resource limits before persistence or LLM submission.
12. Store extractor/version, trusted-text artifact, counts, page/section totals, and digest in protected PostgreSQL records so retry does not repeat completed extraction.

## Configuration and compatibility
- Pin and report the PyMuPDF version; do not use the unrelated `fitz` package.
- Configure maximum pages, extracted characters, processing time, memory/resource bounds, and visibility thresholds.
- Keep DOCX extraction dependencies separate so PDF correctness does not depend on office conversion software.

## Observability and security
- Emit one extraction completion event with format, safe document ID, page/section counts, trusted character count, aggregate discard reasons, outcome, error code, and duration.
- Metrics cover extraction outcomes, empty documents, rejected encrypted/malformed files, discarded span categories, timeouts, and PDF/DOCX latency.
- Never log text spans, trusted text, document bytes, personal fields, font content, or local temporary paths.

## Verification
- PDF fixtures cover normal, rotated, cropped, multi-column, out-of-page, low-contrast, transparent, invisible render mode, clipped, encrypted, malformed, repaired, empty, and oversized documents.
- DOCX fixtures cover paragraphs, tables, headers/footers according to policy, hidden/deleted text, malformed packages, empty files, and resource limits.
- Reopen/reparse representative fixtures and compare deterministic trusted-text and aggregate metadata.
- Tests assert text and bytes are redacted from events, traces, and failures.

## Acceptance criteria
- [ ] Every PDF span follows the roadmap’s area and visibility decisions.
- [ ] PDF and DOCX have separate extractors and one downstream trusted-text contract.
- [ ] Empty or untrusted content cannot reach the LLM.
- [ ] Extraction is bounded, repeatable, persisted, and safely observable.

## Open questions
- Header/footer inclusion and exact visibility thresholds must be fixed with representative resumes before production tuning; initial values are configuration, not hidden constants.
