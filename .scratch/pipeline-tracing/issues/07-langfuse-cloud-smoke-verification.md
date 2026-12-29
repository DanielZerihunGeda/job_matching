# 07 — Langfuse Cloud smoke verification

Status: ready-for-human
Blocked by: 05, 06

Spec: `.scratch/pipeline-tracing/spec.md` · ADR: `docs/adr/0003-pipeline-traces-with-payloads-in-langfuse-cloud.md`

## Why human

This needs real Langfuse Cloud credentials and a person looking at the Langfuse
UI. Automated tests in issues 01–06 use an in-memory exporter. This issue
confirms the real backend shows what we think it does.

## Steps

1. Set the following in the local `.env`:
   - `OBSERVABILITY_TRACE_EXPORTER=langfuse`
   - `LANGFUSE_HOST`, `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`
   - `OBSERVABILITY_CAPTURE_PAYLOADS=true`
   - `OBSERVABILITY_TRACE_SAMPLE_RATIO=1.0`
   - a random `OBSERVABILITY_REDACTION_KEY`
2. Check the project's data-retention setting in Langfuse Cloud and set it
   deliberately (ADR 0003 leaves retention to the project settings).
3. Start the stack (`compose.yaml`: api, postgres, neo4j, clamav).
4. Ingest two or three **synthetic** CVs from `tests/fixtures/candidate_ingestion/`
   via Bruno or Swagger. Include one that is known to trigger a parse retry or a
   fuzzy entity match, if available.
5. Run two matches via `bruno/collections/job-matching/30-candidate-matches/01-match.yml`:
   one with a JD that should qualify some Candidates, and one with an
   unresolvable mandatory requirement (Provisional Plan).
6. Repeat one ingestion with `OBSERVABILITY_CAPTURE_PAYLOADS=false`.

## Check in Langfuse

- [ ] Each ingestion is **one** trace named `candidate-ingestion`, with the
  upload, attempt(s) and graph projection nested, and the queue wait visible
  as a gap.
- [ ] Each match is one trace named `candidate-match`, with every stage from
  issue 06 present.
- [ ] The LLM parse and intent calls show as generations, with model, tokens,
  prompt and response rendered readably.
- [ ] Inputs and outputs render as structured JSON, not as escaped strings.
- [ ] Document text is cut at 2,000 characters with the truncation marker.
- [ ] Spot-check every trace for any visible email, phone, URL, Telegram handle
  or the Candidate's name. The only allowed name occurrences are in extraction
  output and the parse prompt (the accepted gap).
- [ ] Trace metadata shows `jobId` (for ingestion), `pipeline_version` and the
  component versions, and you can filter traces by them.
- [ ] The capture-off ingestion shows the same tree with timings and counts but
  no input or output.
- [ ] A `traceId` from the API's JSON logs finds the matching trace in Langfuse.
- [ ] Stopping network access to Langfuse (or using a wrong key) doesn't affect
  ingestion or matching results.

Record anything that renders poorly or looks wrong under `## Comments`. Mapping
fixes belong in the adapter from issue 01.

## Comments

### Cloud API verification, 2026-12-21

I ran the FastAPI app and its workers against isolated PostgreSQL and Neo4j
databases and ClamAV. A local OpenAI-compatible simulator supplied synthetic
model outputs, usage counts, embeddings and a validation failure. Langfuse
Cloud received the real OTLP exports in the testing environment.

I retrieved the following traces by the IDs in the request logs.

| Scenario | Trace ID | Observations |
| --- | --- | ---: |
| Kitchen-sink PDF with a validation retry | `15cc7aa05abfeb5f4288d0b5d24f4d25` | 22 |
| Complete PDF | `ebd126d9e44bc7183dfc9d27fce2fcd2` | 20 |
| Complete search plan | `0abb31a92066a31dd9c7820b3570e025` | 13 |
| Unresolved mandatory skill | `c2376538a045622e9bd81b901fdeeda7` | 13 |
| Kitchen-sink PDF with payloads off | `247c030bd34728dea92d43e346e71662` | 22 |

The first run showed empty request summaries, generic retrieval spans and
invalid model responses only in metadata. After the fixes, the API returned
structured summaries, typed lookups, separate generations for each attempt,
model usage, component versions and the 2,000-character truncation marker.
The checks found no fixture contact details, raw vectors or uploaded filename.
The retry also masked a known name repeated in the rejected response summary
and in raw response metadata. With capture off, the same stages ran with no input or output. A deliberately
invalid export credential produced HTTP 401 while ingestion and matching
both succeeded.

Still open for human review are the project's retention policy and the UI
checks for rendering, queue gaps and metadata filters. The API checks cover
synthetic traffic only. Names may appear in extraction output and the parse
prompt before name registration, as described in ADR 0003.
