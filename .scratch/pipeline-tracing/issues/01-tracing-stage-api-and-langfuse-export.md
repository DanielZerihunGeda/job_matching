# 01 — Tracing stage API and Langfuse export

Status: ready-for-agent
Blocked by: none

Spec: `.scratch/pipeline-tracing/spec.md` · ADR: `docs/adr/0003-pipeline-traces-with-payloads-in-langfuse-cloud.md`

## What to build

The foundation every other issue relies on:

- a small internal tracing API that pipeline code calls to record stages
- the Langfuse adapter that maps it onto Langfuse's OTel attribute vocabulary
- export to Langfuse Cloud over OTLP

After this issue the API exists and is tested, but no pipeline code uses it yet.

### Stage API (the seam)

- Lets a caller open a stage span with a name and a kind. The kinds are at least
  `span` (plain stage) and `generation` (LLM or embedding call).
- Lets the caller attach `input`, `output` and `metadata` to the stage. For
  generations it also takes model, model parameters and token usage.
- Lets the caller set trace-level attributes once per trace: trace name,
  metadata such as `jobId`, `pipeline_version` and component versions, and
  environment.
- Payload values (`input`, `output`, payload-bearing metadata) are recorded
  **only** when `OBSERVABILITY_CAPTURE_PAYLOADS` is on. When it is off they are
  dropped at the API boundary. Stage name, timings, status, counts and versions
  are always recorded.
- Gives callers a way to mark a value as **document text**, a distinct type or
  wrapper. Issue 02 truncates such values. This issue only defines the marker.
- Every payload value passes through one privacy hook. In this issue the hook is
  a pass-through; issue 02 fills it in. Pipeline code must not be able to record
  a payload that skips the hook.
- Pipeline modules must never name `langfuse.*` attributes or import exporter
  code. All vocabulary lives in the adapter.

### Langfuse adapter and export

- Add a `langfuse` value to `OBSERVABILITY_TRACE_EXPORTER`.
  - With it, the existing `OTLPSpanExporter` (HTTP/protobuf) points at the
    Langfuse OTLP traces endpoint derived from `LANGFUSE_HOST`.
  - It authenticates with HTTP Basic auth built from `LANGFUSE_PUBLIC_KEY` and
    `LANGFUSE_SECRET_KEY`.
  - Keep `none` and generic `otlp` working.
- The adapter maps stage-API concepts to Langfuse's OpenTelemetry attribute
  conventions: observation input and output, observation type (generation),
  model and usage (`gen_ai.*`), trace name and metadata, environment.
  **Confirm the exact attribute keys and endpoint path against the current
  Langfuse OpenTelemetry docs when implementing.** Don't rely on memory.
- Use `BatchSpanProcessor` (as today). If export fails or Langfuse is
  unreachable, spans are dropped, a bounded log or metric is emitted, and the
  request or worker is unaffected.
- Apply `OBSERVABILITY_TRACE_SAMPLE_RATIO` through a parent-based ratio sampler.
  Today it is configured but unused (`src/job_matching/core/config.py:268`,
  `src/job_matching/observability.py:122`).
- Startup validation:
  - `langfuse` without host or keys is a configuration error.
  - Capture on without `OBSERVABILITY_REDACTION_KEY` is a configuration error.
    The key is consumed in issue 02, but validate it here so the switch can
    never be on without it.
- Define `pipeline_version` as a code constant, starting at `v1`. Attach it to
  every trace.

### Configuration

- Add the new settings to `src/job_matching/core/config.py` and document them
  in `.env.example`. Capture is `false` there; the exporter is `none` with a
  comment showing the `langfuse` setup.
- Secrets never appear in logs, wide events or span attributes.

## Pointers

- Current tracer setup: `src/job_matching/observability.py:122`
  (`configure_tracing`), called from `src/job_matching/main.py:44`.
- Existing ad-hoc spans, which later issues migrate to the stage API:
  - `src/job_matching/services/upload.py:118,153`
  - `src/job_matching/workers.py:104`
  - `src/job_matching/services/parsing.py:156`
  - `src/job_matching/services/embeddings.py:158`
  - `src/job_matching/services/projection.py:229`
- OTel packages already in `pyproject.toml`. The Langfuse SDK is **not** to be
  added.

## Acceptance criteria

- [ ] With an in-memory span exporter in tests:
  - [ ] a stage opened through the API produces a span carrying the adapter's
    Langfuse attributes
  - [ ] a generation carries model and usage
  - [ ] trace-level metadata, including `pipeline_version`, is present
- [ ] With capture off, no input, output or payload metadata reaches any span;
  names, timings and status still do.
- [ ] Every payload value passes through the privacy hook. A test proves a
  sentinel hook sees every value recorded.
- [ ] `langfuse` exporter config builds the right endpoint and auth header from
  settings. Missing host or keys fail at startup.
- [ ] Capture on without a redaction key fails at startup.
- [ ] The sample ratio is honoured, and a child span follows its parent's
  sampling decision.
- [ ] An exporter that raises or times out doesn't fail the calling code path.
- [ ] No pipeline module outside the adapter contains Langfuse attribute names.
  A test or lint check enforces this.
- [ ] Existing `tests/test_observability.py` still passes. The wide-event
  allowlist is unchanged.

## Comments
