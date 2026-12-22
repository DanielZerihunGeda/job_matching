# ADR 0003: Pipeline traces carry masked, truncated payloads to Langfuse Cloud

Status: accepted

Supersedes in part: `docs/implementations/candidate-document-ingestion/09-status-api-and-monitoring.md`,
requirement 10 ("Trace significant external calls without recording
request/response bodies or Cypher parameters").

Every CV ingestion and every Candidate Match request produces one OpenTelemetry
trace. When payload capture is switched on, each stage in that trace records its
input and output: extracted text, LLM prompts and responses, the parsed profile,
the search plan, every Candidate considered with its per-signal scores, and each
entity-resolution decision. Traces are exported over OTLP to **Langfuse Cloud**.
They are an engineering tool for seeing how the pipeline behaves. Recruiters and
Candidates never see them, and they are not the source of Candidate Match evidence.

This reverses the earlier rule that traces carry metadata only. Timings and
outcome counts can show *that* a stage misbehaved but not *why*. Seeing why means
seeing what the stage received and returned. The JSON wide-event logs keep their
allowlist and remain content-free; only traces change.

## What this persists, and where

Turning capture on creates a new copy of personal data with a third party:

- **CV content.** The first 2,000 characters of the extracted text and of the
  document embedded in the LLM parse prompt, plus the parsed profile and its
  embedding input texts. The full text already lives in PostgreSQL
  (`extracted_artifacts`). The trace copy is truncated and masked.
- **Job Description text.** JDs are deliberately not persisted anywhere in this
  system: matching is in-request and event-driven. With capture on, the first
  2,000 characters of a JD (masked), the search intent extracted from it and the
  resulting plan **are retained in Langfuse Cloud**. That is the only place a JD
  outlives its request. This is accepted for traces only. It does not license
  storing JDs in PostgreSQL or Neo4j.

Retention of that data is governed by the Langfuse Cloud project's settings, not
by this codebase.

## Controls that make it acceptable

1. **Capture is opt-in per process.** `OBSERVABILITY_CAPTURE_PAYLOADS` defaults
   to off in code. When it is off, traces carry stage names, timings, outcomes,
   counts and versions, but no content. It is a process setting, so no request
   can switch it on. A deployment that forgets to set it leaks nothing.
2. **Masking happens at capture.** Values are masked before they enter a span, so
   no exporter, log or debug printout ever sees the unmasked value.
   - Contact details (email, phone, URLs, Telegram handle or ID) are masked by
     pattern in free text and by field name in structured outputs.
   - The Candidate's name is masked by field name, and its exact occurrences are
     masked in every field captured after parsing has identified it.
   - Each masked value becomes a placeholder such as `[EMAIL_…]`, which stays the
     same everywhere in one trace and differs between traces.
3. **Document text is truncated.** Long free text (the extracted CV text, the JD,
   and the document portion of LLM prompts) keeps its first 2,000 characters.
   A marker records the original length and a sha256 hash, so a trace can be
   joined to the full local copy. Prompt instructions and structured outputs are
   not truncated, because they are the behaviour being observed.
4. **Tracing never blocks the pipeline.** Spans are exported in batches in the
   background. If Langfuse is unreachable, spans are dropped. Ingestion and
   matching outcomes never depend on it.

**Amended by issue 13.** Entity names, dates and evaluation metrics remain
readable because they are not personal data. The Candidate’s own name,
contact details and Telegram identifiers remain masked, including known
occurrences of the name in entity descriptions.

**Known gap, accepted:** a Candidate's name in text captured *before* parsing (the
extraction output and the parse prompt) is not masked. Catching it would need a
named-entity recognition dependency such as Presidio or spaCy. That is not worth
its cost yet.

## Instrumentation stays vendor-neutral

Pipeline code calls a small internal tracing API, which creates plain
OpenTelemetry spans. Langfuse-specific attribute names live in one adapter, and
the exporter is the existing OTLP HTTP exporter pointed at Langfuse's OTLP
endpoint. The Langfuse SDK is not a pipeline dependency. Switching to a
self-hosted Langfuse, Phoenix or a generic OTLP backend is a configuration change
plus at most a new adapter. A v2 of any stage reuses the same API. Every trace
carries a `pipeline_version` and per-component versions, so v1 and v2 behaviour
can be told apart.

## Rejected alternatives

- **Metadata-only traces everywhere** (the previous rule). This is safe, but it
  cannot answer the question the work exists for: how each stage transformed its
  input.
- **A generic trace backend (Jaeger, Tempo).** It needs no third party, but
  multi-kilobyte payloads become unreadable tag strings, and it has no view of
  LLM calls and no path to evaluation.
- **Self-hosted Langfuse.** It keeps payloads local, but costs about six extra
  containers. It was declined in favour of Cloud with masking and truncation, and
  stays available as a configuration change.
- **A per-request "capture" header.** One instance could then serve both modes,
  but any client could switch on payload capture.
- **Named-entity recognition for names and addresses.** Better coverage, at the
  cost of a heavy dependency, slower capture, and imperfect detection anyway.

## Consequences

- Widening what is captured (raising the truncation limit, dropping a masking
  rule, adding raw vectors) or sending payload-carrying traces to any additional
  third party must revisit this ADR.
- Every new pipeline stage must go through the internal tracing API. Values
  recorded any other way bypass masking and truncation.
- Evaluation (datasets, scoring, a playground) is deliberately deferred. It will
  build on these traces, but is not decided here.
