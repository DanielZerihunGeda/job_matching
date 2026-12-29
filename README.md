# Job Matching

Turns CVs into structured Candidate profiles in a graph, then ranks those Candidates
against a job description. Built with FastAPI, PostgreSQL, Neo4j and any
OpenAI-compatible LLM and embedding provider.

Domain terms are defined in [CONTEXT.md](CONTEXT.md).

## How it works

```mermaid
flowchart LR
    CV[PDF or DOCX] --> API[Upload checks and ClamAV]
    API --> PG[(PostgreSQL queue)]
    PG --> EX[Extract visible text]
    EX --> LLM[LLM parse and validate]
    LLM --> EMB[Embed Projects]
    EMB --> SNAP[(PostgreSQL snapshot)]
    SNAP --> RES[Resolve shared entities]
    RES --> N4J[(Neo4j graph)]
    JD[Job description] --> ENG[Plan or agent engine]
    N4J --> ENG
    ENG --> OUT[Ranked Candidates with evidence]
```

### Ingestion

- **Upload:** checks size, type and file signature, scans with ClamAV, and queues the job
  in PostgreSQL. An `Idempotency-Key` makes retries safe.
- **Extraction:** keeps visible text only. Hidden, transparent and low-contrast PDF text is
  discarded before the LLM sees it. There is no separate prompt-injection detector.
- **Parsing:** the LLM answers against a strict JSON Schema. An invalid item is dropped with
  a warning. Only a missing Candidate name or a wrong schema version causes a retry.
- **Projection:** Roles, Skills, Organizations, Projects and similar nodes are shared
  between Candidates. Names merge at Levenshtein ≥ 0.85 and Projects at cosine ≥ 0.886.
  See [ADR 0004](docs/adr/0004-candidate-graph-identity-and-merge-rules.md).

Both workers run inside the API process, with leases, retries and backoff. PostgreSQL is
the source of truth, and the graph can be rebuilt from it.

### Matching

`SEARCH_ENGINE` selects the engine behind the same endpoint:

| Engine | How it searches | Status |
|---|---|---|
| `plan` | The LLM extracts requirements. Code resolves them through the alias catalog, runs fixed queries and scores the results. | Default |
| `agent` | The LLM quotes criteria from the text, then writes one read-only Cypher query per kind of criterion through Neo4j MCP. Code checks the quotes, queries and evidence, then scores. | Opt-in, under evaluation |

With the agent engine, a failed batch makes the result `provisional`. It never falls back
to the plan engine. See [ADR 0005](docs/adr/0005-agent-written-cypher-for-candidate-search.md)
and [ADR 0006](docs/adr/0006-one-query-per-criterion-kind.md).

## Quick start

```bash
cp -n .env.example .env    # then replace the placeholder credentials and providers
docker compose up --build
```

The API runs at `http://localhost:8000`, with docs at `/docs`. Database migrations and the
Neo4j schema are applied at startup.

To run the API outside Docker, use `uv sync` and `uv run python -m job_matching`.
PostgreSQL, Neo4j and ClamAV must be reachable. The hosts in `.env.example` are for Compose,
so change them first.

## API

All routes are under `/api/v1`. All except `/health/live` need
`Authorization: Bearer <APP_SERVICE_CREDENTIAL>`.

| Endpoint | Purpose |
|---|---|
| `POST /candidate-ingestions` | Submit a CV. Multipart `document`, `telegramId`, `sourceMessageId`, plus an `Idempotency-Key` header |
| `GET /candidate-ingestions/{job_id}` | Job status, ending in `SUCCEEDED` or `FAILED` |
| `POST /candidate-matches` | Rank Candidates for a job description |
| `GET /health/live`, `/health/ready`, `/health/metrics` | Liveness, dependency status, Prometheus metrics |

```json
{ "jobDescription": "Senior Python Engineer with 5+ years...", "scoreThreshold": 0.6, "resultLimit": 20 }
```

Each match has a `finalScore`, its `evidenceCoverage` and a score per signal.

## Configuration

Settings come from `.env`. [.env.example](.env.example) lists them, and
[config.py](src/job_matching/core/config.py) holds the defaults and limits.

| Prefix | Controls |
|---|---|
| `APP_` | Environment, service credential, docs |
| `POSTGRES_`, `NEO4J_` | Connections, pools, merge thresholds |
| `UPLOAD_`, `EXTRACTION_`, `WORKER_` | Upload limits, text extraction, worker concurrency and retries |
| `LLM_`, `EMBEDDING_` | Provider endpoint, key, model and limits |
| `SEARCH_` | Engine, agent limits, match thresholds |
| `OBSERVABILITY_`, `LANGFUSE_` | Trace export, sampling and payload capture |

Production requires a certificate-verified `neo4j+s://` or `bolt+s://` endpoint. Payload
capture is off by default. Read [ADR 0003](docs/adr/0003-pipeline-traces-with-payloads-in-langfuse-cloud.md)
before turning it on, because it sends masked CV and job text to Langfuse.

## Evaluation results

All evals use invented people. The results below are from commit `05fd63b`. Both CV evals
used `gpt-4o` with a single trial, so treat them as a snapshot rather than a stable rate.

### CV parsing and entity resolution (2026-12-26)

| Eval | Fully correct | Individual checks |
|---|---:|---:|
| Parser, plain text | 23/38 cases | 1,417/1,437 (98.6%) |
| Ingestion, 26 PDFs | 15/26 CVs | Parse 1,009/1,018 · Flatten 207/208 · Resolve 13/16 |

Known problems:

- **C, C++ and C# are treated as one skill**, because normalization drops the symbols.
- **Similar names merge wrongly:** AI Engineer with BI Engineer, Nile Insurance with Nile
  Assurance, Azure Fundamentals with Azure AI Fundamentals.
- **Seniority stays in some Role titles**, such as "Senior Data Engineer".
- **A document that is not a CV, or has no name, is accepted** instead of refused.
- **Location is sometimes lost** when the CV gives a city without a clear country.

### Matching (2026-12-27)

36 searches × 3 trials per engine:

| Measure | `plan` | `agent` |
|---|---:|---:|
| Expected Candidates in the top 10 | 157/174 (90.2%) | 174/174 (100%) |
| – 31 short searches | 151/159 (95.0%) | 159/159 (100%) |
| – 5 full job descriptions | 6/15 (40%)* | 15/15 (100%) |
| Wrong Candidates returned | 823 | 123 |
| Same Candidates in every trial | 31/36 | 36/36 |
| Mean time per search | 3.84 s | 5.23 s |
| Mean cost per search | $0.0043 | $0.0172 |

\* Understated: the test data stores location keys differently from production, which
excluded everyone in three of these five searches.

**`plan` stays the default for now.** The agent finds more of the right people but missed two
targets: it added 3 criteria nobody asked for (target 0) and left 3.2% of full-job criteria
unsearched (target at most 2%). Details are in the
[full report](.scratch/agentic-candidate-search/issues/17-rerun-plan-and-agent-evaluation.md).

### Running the evals

```bash
uv run python -m scripts.parser_eval check           # free
uv run python -m scripts.ingestion_eval ideal        # free
uv run python -m scripts.search_eval .scratch/agentic-candidate-search/scores-v3.jsonl --replay  # free
uv run python -m scripts.parser_eval run             # PAID
uv run python -m scripts.ingestion_eval run FILE     # PAID
```

A default parser run covers 23 cases. The 15 that failed the run above are kept apart in
`cases/failed_cases/`. See the [parser eval guide](scripts/parser_eval/README.md). Raw
answers from the CV evals are not in the repository.

## Development

```bash
uv sync
uv run pytest -m "not integration"
uv run pytest -m integration    # needs TEST_POSTGRES_DSN and TEST_NEO4J_*
uv run ruff check .
npm install && npm run test:api # Bruno tests against the running stack
```

| Path | Contents |
|---|---|
| `src/job_matching/api`, `security` | Routes, authentication, upload limits, ClamAV client |
| `src/job_matching/services` | Extraction, parsing, resolution, projection, both matching engines |
| `src/job_matching/workers.py` | Parsing and graph projection loops |
| `src/job_matching/schemas`, `domain` | Data contracts, vocabularies, job states and error codes |
| `src/job_matching/repositories`, `db` | PostgreSQL and Neo4j access |
| `src/job_matching/tracing` | Traces, masking and Langfuse export |
| `migrations` | PostgreSQL schema |
| `scripts` | Evals, graph maintenance, synthetic CV upload |
| `docs/adr` | Architecture decisions |

## Operations

**Rebuild the graph.** Point Neo4j at an empty database and keep PostgreSQL intact. Rerun
the command to resume. Do this after changing the alias catalog, normalizer or thresholds.

```bash
uv run python -m scripts.candidate_graph replay
```

**Delete everything.** `uv run python -m scripts.candidate_graph wipe --confirm` permanently
removes all ingestion records and every Neo4j node. Stop the application and back up first.

**Propose new aliases.** An offline job asks the LLM for alternate names and writes a report
for review. It never changes the catalog by itself.

```bash
uv run python -m job_matching.services.alias_enrichment.enrichment_job --domain skill --output report.md
```

**Debug an LLM failure.** Look at `llm.structured_parse` or `llm.search_intent` in the trace.
`LLM_SCHEMA_REJECTED` and `LLM_REQUEST_REJECTED` are permanent and are not retried.

## Planned

- Telegram bot for submitting CVs and searching
- Semantic caching for repeated searches
