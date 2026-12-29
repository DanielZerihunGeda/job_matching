# 05 — Ingestion stage payloads

Status: ready-for-agent
Blocked by: 02, 04

Spec: `.scratch/pipeline-tracing/spec.md` · ADR: `docs/adr/0003-pipeline-traces-with-payloads-in-langfuse-cloud.md`

## What to build

Record each ingestion stage's input, output and versions through the stage API,
so one trace shows exactly how a CV became a graph profile. Every value goes
through the stage API. Nothing is set directly on a span, so masking and
truncation from issue 02 always apply.

| Stage | Where | Records (when capture is on) |
|---|---|---|
| Upload validation | `src/job_matching/services/upload.py:54-174` | Declared vs sniffed MIME, extension, size, sha256, idempotent-replay flag, outcome. **Not the filename.** |
| ClamAV scan | `upload.py:118` | Verdict, scanner duration. |
| Acceptance | `upload.py:153` | `jobId`, `documentId`, outcome. |
| Extraction | `src/job_matching/workers.py:88-121`, `src/job_matching/services/extraction.py` | Input: MIME and size. Output: extractor name and version, page count, `discarded_counts`, trust metadata, and **trusted text as document text**. |
| LLM structured parse (generation) | `src/job_matching/services/parsing.py:156,210` | **One generation per call, including each validation retry.** Model, prompt version, request parameters, prompt messages (instructions plain, CV content as document text), raw response, token usage, provider request ID, validation errors that triggered a retry. Output: the parsed profile. |
| Name registration | right after a successful parse | Register the parsed Candidate name with the masking context (issue 02), so every later value masks it. |
| Embedding (generation per batch) | `src/job_matching/services/embeddings.py:148,253,282` | Model, dimensions, input texts, and per vector its sha256 and L2 norm. **Never the raw vector.** Token usage if the provider returns it. |
| Persist parsed snapshot | `src/job_matching/repositories/processing.py:145-226` | `snapshotId`, model ID, prompt version, entity and link counts per type, outbox ID. |
| Graph projection | `src/job_matching/services/projection.py:193,229` | Per entity: observed value, the existing entities it was compared with and their scores, the 0.75 threshold, and the decision (alias hit, fuzzy reuse, created). Plus the total created and reused counts. Hand-written Neo4j spans around entity resolution and the MERGE. Record query purpose and timing, plus parameters only through the stage API (masked). |

Trace-level component versions (issue 01's setter): extractor version, parse
prompt version (`resume-parse-v1`), profile schema version
(`candidate-profile-v1`), LLM model, embedding model and dimensions, projection
version.

Whenever capture is off, every stage still records name, timing, outcome,
counts and versions.

## Pointers

- Version tags in code: `candidate-profile-v1`, `resume-parse-v1`. The
  projection version is on the outbox row.
- `ExtractionResult`: `src/job_matching/services/extraction.py:24`.
- `LLMResult` / `ParsedProfile`: `src/job_matching/services/parsing.py`.
- Synthetic CVs, valid, invalid and hidden-text:
  `tests/fixtures/candidate_ingestion/` with `manifest.json`.

## Acceptance criteria

- [ ] An integration test ingests a synthetic CV with capture on and asserts
  that each row of the table above produced a span with the listed fields.
- [ ] A forced schema-validation failure on the first LLM call gives two
  generation spans. The first records the validation error.
- [ ] No span attribute contains a float array of embedding dimension length.
- [ ] Extracted text and the CV portion of the prompt are truncated to 2,000
  characters plus a marker. The instruction messages are intact.
- [ ] The Candidate name from the parsed profile does not appear verbatim in any
  span recorded after parsing: embedding inputs, persistence, projection.
- [ ] No email, phone or URL from the fixture appears verbatim in any span.
- [ ] Entity-resolution spans list per-entity decisions with scores for a
  fixture that triggers at least one fuzzy match.
- [ ] With capture off, the same run produces the same span tree with no
  input or output payloads.

## Comments
