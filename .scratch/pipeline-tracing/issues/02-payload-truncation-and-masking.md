# 02 — Payload truncation and masking

Status: ready-for-agent
Blocked by: 01

Spec: `.scratch/pipeline-tracing/spec.md` · ADR: `docs/adr/0003-pipeline-traces-with-payloads-in-langfuse-cloud.md`

## What to build

Fill in the privacy hook from issue 01, so every payload value is truncated and
masked **before** it is set on a span. This is the control that makes it
acceptable to send payloads to Langfuse Cloud. Build it as one deep, well-tested
module with a small interface.

### Truncation

- Values marked as **document text** keep their first 2,000 characters, followed
  by a marker such as `…[truncated <kept> of <original> chars, sha256=<hex>]`.
  - The hash is of the full original text, so the trace can be joined to
    `extracted_artifacts`.
  - Document text covers the extracted CV text, the JD text, and the document
    portion of LLM prompt messages.
- Prompt **instructions** (system or instruction messages) are not truncated.
  Stages that record prompts must mark the document-bearing message content as
  document text and leave the instructions plain.
- A safety cap of 32 KB applies to **any** single captured value, using the same
  marker style. Normal structured outputs fall well below it.
- Truncate **after** masking. The kept prefix must never contain unmasked data
  that masking would have caught.

### Masking

- **Free text.** Pattern-based masking of:
  - email addresses
  - phone numbers (international and local formats)
  - URLs, including LinkedIn, GitHub and portfolio links
  - Telegram handles (`@name`) and numeric Telegram IDs where they appear next
    to Telegram context
- **Structured values** (dicts, lists, Pydantic models). Mask by field name, so
  values under keys such as `email`, `phone`, `links`/`urls`, `telegram_id`,
  `telegramId`, `name`, `full_name` and `address` are masked whatever their
  content. Keep the list of names in one place.
- **Candidate name.** The trace's masking context can learn a name. Once a stage
  registers the parsed Candidate name (issue 05 does this after parsing), every
  exact occurrence of it, case-insensitive, in values captured later in that
  process is masked. Name text captured *before* registration is not masked.
  This is the accepted gap in ADR 0003.
- **Placeholders.**
  - The format is `[<KIND>_<short hash>]`, for example `[EMAIL_3f9a1c]`.
  - The hash is an HMAC keyed on `OBSERVABILITY_REDACTION_KEY` over the trace ID
    plus the normalised value.
  - So the same value gives the same placeholder anywhere in one trace, even
    across worker processes and retries. Different traces give different
    placeholders, and a guessed value can't be confirmed without the key.
- Masking applies whether or not a value is document text.

### Interface

Pipeline code never calls masking or truncation directly. It records values
through the stage API, marks document text, and registers the Candidate name.
Nothing else.

## Pointers

- Privacy hook and document-text marker: defined in issue 01.
- Existing log redaction for comparison, which is a different mechanism (an
  allowlist), and must stay unchanged: `src/job_matching/observability.py`
  (`safe_event`).
- Synthetic CVs useful for tests: `tests/fixtures/candidate_ingestion/`.

## Acceptance criteria

- [ ] A text of 8,000 characters marked as document text becomes 2,000
  characters plus a marker with the correct original length and the sha256 of
  the original.
- [ ] A non-document string under 32 KB is not truncated. A 40 KB structured
  value is capped with a marker.
- [ ] Emails, phone numbers (at least E.164, spaced, dashed and parenthesised
  forms), URLs and Telegram handles are masked in free text.
- [ ] Contact and name fields in nested dicts, lists and Pydantic models are
  masked by key.
- [ ] After a name is registered, later captured values have every exact,
  case-insensitive occurrence masked. Values captured before registration are
  untouched.
- [ ] The same email in two spans of one trace gives the same placeholder. Two
  traces give different placeholders. Without the key, a placeholder can't be
  recomputed from the value.
- [ ] Masking runs before truncation. A contact detail that straddles the
  2,000-character boundary leaves no unmasked fragment.
- [ ] Property-style test: none of the email, phone or URL values from the
  synthetic CV fixtures appears verbatim in any span attribute after a full
  capture.

## Comments
