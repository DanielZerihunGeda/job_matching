# Spec: Full-payload pipeline traces in Langfuse

Decision record: `docs/adr/0003-pipeline-traces-with-payloads-in-langfuse-cloud.md`.

## Goal

You should be able to open one trace in Langfuse and see exactly how one CV
ingestion, or one Candidate Match request, moved through every stage: what each
stage received, what it produced, how long it took, and which versions were
involved. This is for engineers. Recruiters and Candidates never see traces.

## Out of scope (deferred)

- Evaluation: playground UI, datasets, labelled expectations, scoring, v1 vs v2
  dataset runs.
- A variant registry that runs several implementations of a stage side by side.
- Tracing the offline alias-enrichment job
  (`src/job_matching/services/alias_enrichment/enrichment_job.py`).
- Named-entity-recognition masking of names and addresses.
- Any change to the JSON wide-event logs or their allowlist in
  `src/job_matching/observability.py`.
- Prompt management in Langfuse. Prompts stay in the repo.

## Agreed decisions

| Topic | Decision |
|---|---|
| Audience | Engineers only. Traces are not product-facing evidence. |
| Backend | Langfuse Cloud, using the host and keys the user supplies in `.env`. No Langfuse containers in `compose.yaml`. |
| Wiring | Pipeline code calls an internal tracing API (the "stage API"). It produces plain OpenTelemetry spans. Langfuse attribute names live in one adapter. Export goes over the existing OTLP HTTP exporter. No Langfuse SDK. |
| Payload switch | `OBSERVABILITY_CAPTURE_PAYLOADS`: off by default in code, on in the local `.env`. Off means metadata only. |
| Ingestion trace shape | One trace per ingestion job: upload request → queue wait → each worker attempt → graph projection. |
| Matching trace shape | One trace per `POST /api/v1/candidate-matches` request. |
| Depth | Stage spans, automatic FastAPI and httpx spans, and hand-written spans around the key Neo4j queries (vector search, alias resolution, entity resolution). No span per SQL statement. |
| Embeddings | Record input texts, model, dimensions, and a hash and norm per vector. Never the raw vectors. |
| Matching candidates | Record every Candidate considered, including those below the threshold, with per-signal scores. |
| Entity resolution | Record each decision with its score and the entities it was compared against. |
| Versions | Every trace has `pipeline_version` plus component versions (prompt, model, extractor, plan, alias catalog, normalizer, scoring-weights hash). |
| Truncation | Document text (extracted CV text, JD text, the document portion of LLM prompts) keeps its first 2,000 characters, then a marker with the original length and sha256. Prompt instructions and structured outputs are not truncated. |
| Masking | Applied at capture. Contact details are masked by pattern in free text and by field name in structured data. The Candidate's name is masked by field name and, once parsing has found it, by exact occurrence. Placeholders are consistent within a trace. |
| Sampling | `OBSERVABILITY_TRACE_SAMPLE_RATIO` is wired up (it is unused today). It is set to 1.0 locally. Parent-based, so a whole ingestion trace is either kept or dropped together. |
| Failure mode | Batch export in the background. Spans are dropped if Langfuse is unreachable, and the pipeline never blocks. |
| Langfuse identity | No Langfuse `userId`. The Telegram ID never appears unmasked. Ingestion traces carry `jobId` as metadata. |

## Defaults chosen while writing this spec (veto if wrong)

These were not discussed explicitly. They follow from the decisions above.

1. **Placeholder derivation.** A masked value becomes `[<KIND>_<short hash>]`,
   where the hash is keyed on a secret (`OBSERVABILITY_REDACTION_KEY`) plus the
   trace ID. Ingestion spans are produced by different processes and attempts,
   and this keeps placeholders consistent across them without shared state.
   Because the hash is keyed, a guessed email can't be confirmed by hashing it.
   Because the trace ID is part of the key, placeholders can't be linked across
   traces.
2. **Uploaded filename is not recorded.** CV filenames often contain the
   Candidate's name. The upload span records extension, MIME type, size and
   sha256 instead.
3. **Safety cap per captured value.** Any single captured value, structured or
   not, is capped at 32 KB, with the same truncation marker. This guards against
   unexpectedly huge structured outputs. It doesn't affect normal local
   Candidate pools.
4. **Health and metrics endpoints are not traced.** `/health*` requests produce
   no spans, which keeps the noise out.
5. **The wide-event `traceId` becomes the OpenTelemetry trace ID.** Today the
   middleware takes it from the `traceparent` header or makes a random UUID.
   Using the OTel trace ID means a log line can be found in Langfuse by its
   `traceId`.

## Trace anatomy (target)

```
candidate-ingestion  (trace; metadata: jobId, pipeline_version, environment)
├─ POST /api/v1/candidate-ingestions        (FastAPI auto span; root)
│  ├─ upload.validate                       (name/MIME/signature, size, sha256)
│  ├─ clamav.scan                           (verdict)
│  └─ postgresql.accept                     (jobId, documentId; traceparent persisted)
├─ ingestion.attempt #1                     (child of stored traceparent; attempt no., outcome)
│  ├─ document.extract                      (extractor/version, pages, discarded counts, trusted text ≤2,000)
│  ├─ llm.structured_parse [generation]     (one per retry: model, prompt version, prompt, response, tokens, validation errors)
│  ├─ embedding.enrich_profile              (per batch: model, dims, input texts, vector hash/norm)
│  └─ postgresql.save_parsed                (snapshotId, entity counts)
├─ ingestion.attempt #2 …                   (retries appear as siblings)
└─ graph.projection                         (child of stored traceparent)
   ├─ neo4j.entity_resolution               (per entity: observed value, candidates compared, score, decision)
   └─ neo4j.merge                           (created/reused counts)

candidate-match  (trace; metadata: pipeline_version, plan/alias/normalizer versions)
└─ POST /api/v1/candidate-matches           (FastAPI auto span; root)
   ├─ llm.search_intent [generation]        (JD ≤2,000 masked, prompt, response, tokens → RawSearchIntent)
   ├─ matching.alias_resolution             (per requirement: observed → canonical, status, method)
   ├─ matching.compile_plan                 (SearchPlan: hard constraints, structured signals, semantic queries, provisional?)
   ├─ neo4j.eligible_candidates             (constraint summary → candidate IDs)
   ├─ neo4j.candidate_facts                 (facts per candidate)
   ├─ matching.semantic                     (query embedding meta, exact|ann path, score per candidate)
   │  └─ embedding.query [generation]
   └─ matching.score                        (every candidate: per-signal scores, total, qualifying?, rank; threshold; result_limit cut)
```

Span names are indicative. Existing span names may be kept where they already
exist.

## Configuration surface (new or changed)

| Variable | Default in code | Local `.env` | Purpose |
|---|---|---|---|
| `OBSERVABILITY_TRACE_EXPORTER` | `none` | `langfuse` | Adds a `langfuse` value alongside `none` and `otlp`. |
| `OBSERVABILITY_CAPTURE_PAYLOADS` | `false` | `true` | Payload switch. |
| `OBSERVABILITY_TRACE_SAMPLE_RATIO` | `0.1` (exists) | `1.0` | Now actually applied. |
| `OBSERVABILITY_REDACTION_KEY` | required when capture is on | random secret | Key for placeholder derivation. |
| `LANGFUSE_HOST` | none | user-supplied | Cloud host (the region is implied by the host). |
| `LANGFUSE_PUBLIC_KEY` / `LANGFUSE_SECRET_KEY` | none | user-supplied | OTLP auth. |

`pipeline_version` is a constant in code, not configuration. It describes the
code that ran, so it changes in a commit, not in a deployment.

## Issues

| # | Issue | Blocked by | Status |
|---|---|---|---|
| 01 | [Tracing stage API and Langfuse export](issues/01-tracing-stage-api-and-langfuse-export.md) | none | ready-for-agent |
| 02 | [Payload truncation and masking](issues/02-payload-truncation-and-masking.md) | 01 | ready-for-agent |
| 03 | [Request and HTTP-client spans](issues/03-request-and-http-client-spans.md) | 01 | ready-for-agent |
| 04 | [One trace per ingestion job](issues/04-one-trace-per-ingestion-job.md) | 01, 03 | ready-for-agent |
| 05 | [Ingestion stage payloads](issues/05-ingestion-stage-payloads.md) | 02, 04 | ready-for-agent |
| 06 | [Matching stage payloads](issues/06-matching-stage-payloads.md) | 02, 03 | ready-for-agent |
| 07 | [Langfuse Cloud smoke verification](issues/07-langfuse-cloud-smoke-verification.md) | 05, 06 | ready-for-human |

Issues 02 and 03 can run in parallel, and so can 05 and 06.
