# 03 — Request and HTTP-client spans

Status: ready-for-agent
Blocked by: 01

Spec: `.scratch/pipeline-tracing/spec.md` · ADR: `docs/adr/0003-pipeline-traces-with-payloads-in-langfuse-cloud.md`

## What to build

Automatic spans for incoming FastAPI requests and outgoing httpx calls, so every
trace has a proper root and every LLM or embedding HTTP call shows its latency
and status. The wide-event `traceId` becomes the real OpenTelemetry trace ID.

- Add the OpenTelemetry FastAPI and httpx instrumentations as dependencies and
  enable them during app startup, after `configure_tracing`.
- The FastAPI span is the trace root for both
  `POST /api/v1/candidate-ingestions` and `POST /api/v1/candidate-matches`.
  An incoming `traceparent` header is honoured as parent, which is standard
  W3C propagation.
- Exclude `/health*` (including `/health/metrics`) and the docs routes from
  tracing.
- httpx spans record method, host, path, status code and duration only.
  - Request and response **headers and bodies are never recorded**. The
    `Authorization` header carries the LLM provider key.
  - LLM and embedding bodies are recorded by the explicit generation spans in
    issues 05 and 06, through the privacy hook, never by auto-instrumentation.
- Fix the trace ID mismatch in the wide-event middleware.
  - Today `src/job_matching/observability.py:276` uses the trace ID from the
    `traceparent` header or a random UUID, unrelated to any OTel span.
  - It must use the trace ID of the current OTel request span, so a log line's
    `traceId` finds the trace in Langfuse.
  - Middleware ordering must guarantee the OTel span exists when the wide event
    reads it.
  - `request.state.trace_id`, consumed at `src/job_matching/api/v1/ingestions.py:68`,
    must carry the same value.
- Set the Langfuse trace name on the root span: `candidate-ingestion` for the
  upload route and `candidate-match` for the match route. Use the stage API's
  trace-level setter from issue 01.

## Pointers

- App wiring: `src/job_matching/main.py`.
- Middleware trace ID logic: `src/job_matching/observability.py:276` and `:319`.
- LLM calls over httpx: `src/job_matching/services/parsing.py:135`,
  `src/job_matching/services/embeddings.py:26`. The intent extractor is in
  `src/job_matching/services/search_extraction.py`.

## Acceptance criteria

- [ ] A test request to each POST route produces a root server span, with the
  route template (not the raw path) as its name and the trace name set.
- [ ] A request carrying a valid `traceparent` continues that trace.
- [ ] The wide event's `traceId` and `request.state.trace_id` equal the OTel
  span's trace ID. Covered by a test.
- [ ] An outgoing httpx call made during a request appears as a child client
  span with status and duration, and with no headers or body attributes. A test
  asserts no attribute contains the `Authorization` value.
- [ ] `/health`, `/health/metrics` and `/docs` produce no spans.
- [ ] Existing wide-event, metrics and observability tests still pass.

## Comments
