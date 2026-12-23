# Job Matching Platform

A platform for secure candidate document ingestion, structured profile extraction, and intelligent job-to-candidate matching. Built with FastAPI, PostgreSQL, and Neo4j.

## Overview

The platform provides two core capabilities that work together:

**Candidate Ingestion Pipeline** — Securely ingest candidate documents (resumes, CVs), extract structured profile data using LLMs, and project a rich, queryable knowledge graph in Neo4j with full provenance and alias resolution.

**Intelligent Candidate Matching** — Given a job description, extract structured search intent, resolve canonical skill/role/location identifiers, and rank candidates using a deterministic blend of exact structured signals and semantic similarity — all without the LLM ever writing queries or computing scores.

## Architecture at a Glance

```
┌─────────────────────────────────────────────────────────────────────────────┐
│                         CANDIDATE INGESTION PIPELINE                        │
├─────────────────────────────────────────────────────────────────────────────┤
│                                                                             │
│  ┌──────────────┐    ┌──────────────────┐    ┌────────────────────────┐   │
│  │  Ingest API  │    │  Validation &    │    │  Background Workers    │   │
│  │              │    │  Sanitization    │    │                        │   │
│  │  • Auth +    │───▶│                  │───▶│  ┌──────────────────┐ │   │
│  │    Idempotency│    │  • ClamAV scan   │    │  │ Parsing Worker   │ │   │
│  │  • Size/type │    │  • Text extract  │    │  │  • Trusted text  │ │   │
│  │    limits    │    │    & sanitize    │    │  │    isolation     │ │   │
│  └──────────────┘    │  • Hidden artifact│    │  │  • Strict JSON   │ │   │
│                      │    detection     │    │  │    schema + retries│ │   │
│                      │  • Prompt inj.   │    │  │  • Embeddings    │ │   │
│                      │    guardrails    │    │  └────────┬─────────┘ │   │
│                      └────────┬─────────┘    │           │           │   │
│                               │              │  ┌────────▼─────────┐ │   │
│                               │              │  │ Graph Projector  │ │   │
│                               │              │  │  • Atomic upsert │ │   │
│                               │              │  │  • Alias resolve │ │   │
│                               │              │  │  • Provenance    │ │   │
│                               │              │  └────────┬─────────┘ │   │
│                               │              └───────────┼───────────┘   │
│                               ▼                              ▼             │
│                      ┌─────────────────┐           ┌─────────────────┐   │
│                      │  PostgreSQL     │           │      Neo4j      │   │
│                      │  (Durable Queue)│           │  Candidate Graph│   │
│                      └─────────────────┘           └─────────────────┘   │
│                                                                             │
└─────────────────────────────────────────────────────────────────────────────┘
                                                     │
                                                     ▼
┌─────────────────────────────────────────────────────────────────────────────┐
│                        CANDIDATE MATCHING SERVICE                           │
├─────────────────────────────────────────────────────────────────────────────┤
│                                                                             │
│  ┌─────────────┐   ┌────────────────┐   ┌─────────────┐   ┌────────────┐  │
│  │  Match API  │──▶│ Intent Extract │──▶│  Alias      │──▶│  Search    │  │
│  │  (Job Desc) │   │  (LLM + strict │   │  Resolution │   │  Plan      │  │
│  └─────────────┘   │   schema)      │   │  (Catalog + │   │  (Hard +   │  │
│                    └────────────────┘   │   Fuzzy)    │   │   Weighted)│  │
│                                         └─────────────┘   └─────┬──────┘  │
│                                                                   │         │
│                    ┌────────────────┐   ┌─────────────┐           │         │
│                    │  Scoring       │◀───│  Retrieval  │◀──────────┘         │
│                    │  (Deterministic)    │  (Neo4j)    │                     │
│                    │  • Structured    │   │  • Facts    │                     │
│                    │  • Semantic      │   │  • Embeddings│                    │
│                    └────────┬─────────┘   └─────────────┘                     │
│                             ▼                                                │
│                    ┌────────────────┐                                         │
│                    │  Ranked        │                                         │
│                    │  Matches       │                                         │
│                    └────────────────┘                                         │
│                                                                             │
└─────────────────────────────────────────────────────────────────────────────┘
```

**Ingestion Security Layers**: The pipeline implements defense-in-depth against adversarial documents:
1. **Edge validation** — Size limits, content-type checks, ClamAV malware scanning
2. **Text extraction & sanitization** — Strips hidden text, zero-width chars, invisible Unicode, embedded objects
3. **Prompt injection guardrails** — Heuristic detection of instruction-like patterns, delimiter confusion, role-play attempts in extracted text
4. **Trusted-text isolation** — Only sanitized, validated text reaches the LLM; system prompt enforces "extract only facts present in the trusted visible resume text"
5. **Strict JSON schema + bounded retries** — Provider-enforced structured output prevents schema deviation; validation failures trigger targeted re-prompting (max N attempts)

## Key Capabilities

### Secure Document Ingestion
- **Authenticated API** with idempotency keys for safe retries
- **Malware scanning** via ClamAV on every upload
- **Size limits** and content-type validation at the edge
- **Structured LLM parsing** with bounded retries and schema validation
- **Durable PostgreSQL queue** with lease-based processing and exponential backoff

### Candidate profile v2 operations

Stop ingestion and projection workers before cutover. Verify the PostgreSQL and Neo4j settings and back up any data you need to retain. The commands below use the application's environment and require a dedicated Neo4j database.

- For the **one-time v1 reset**, `uv run python -m scripts.candidate_graph wipe --confirm` deletes all candidate ingestion records, including documents and snapshots, and every node and relationship in Neo4j. It preserves the migration ledger and applies the graph schema. Run before the application applies migration 0003. The two stores cannot be reset atomically.
- For a **graph rebuild**, keep PostgreSQL intact. Point Neo4j at an empty database and run `uv run python -m scripts.candidate_graph replay`. Snapshots are projected oldest first. Repeating the command resumes after committed snapshots. Start with an empty graph again when changing the alias catalog, normalizer or thresholds.

The default similarity thresholds are `NEO4J_LEVENSHTEIN_THRESHOLD=0.85` for names and `NEO4J_PROJECT_COSINE_THRESHOLD=0.886` for projects. Both are recorded in the normalizer version. See [ADR 0004](docs/adr/0004-candidate-graph-identity-and-merge-rules.md) for identity and merge rules.

### Rich Candidate Profiles
- **Comprehensive extraction**: skills, roles, projects, certifications, languages, locations
- **Relationship preservation**: role↔skill, project↔skill, role↔organization linkage
- **Canonical identity**: stable IDs, aliases, and fuzzy resolution for skills, organizations, locations, certifications
- **Embeddings** on roles and projects for semantic search

### Deterministic Job Matching
- **LLM-powered intent extraction** — converts free-text job descriptions into structured requirements (skills, experience, location, certifications, etc.)
- **Alias catalog resolution** — maps observed terms to canonical keys using a maintained catalog with fuzzy fallback
- **Hybrid search plan** — hard constraints (mandatory requirements) + weighted structured signals + semantic queries
- **Two-path scoring**:
  - *Structured*: exact canonical key matches for skills, roles, certifications, locations, languages
  - *Semantic*: cosine similarity on role/project embeddings for "meaning" queries
- **Weighted aggregation** with evidence coverage — final score = Σ(signal_score × weight) / Σ(weights)
- **Transparent output** — every match includes per-signal scores, match methods, and a summary

### Operational Excellence
- **Health endpoints** (`/live`, `/ready`) with dependency checks (PostgreSQL, Neo4j, ClamAV, LLM, embeddings, workers, queue depth)
- **Prometheus metrics** at `/health/metrics`
- **OpenTelemetry tracing** and structured JSON logging
- **Database migrations** applied automatically at startup
- **Neo4j schema management** with indexes and constraints
- **Graceful worker shutdown** with drain semantics

## Quick Start

### With Docker Compose (Recommended)

```bash
# 1. Configure environment
cp -n .env.example .env
# Edit .env with your credentials (LLM, embeddings, Neo4j, PostgreSQL, ClamAV)

# 2. Start all services
docker compose up --build

# API available at http://localhost:8000
# Docs at http://localhost:8000/docs (if enabled)
```

### Local Development

```bash
# Install locked dependencies
uv sync

# Run with auto-reload (requires running Postgres, Neo4j, ClamAV separately)
uv run fastapi dev
```

## Configuration

Create `.env` from `.env.example`. All credentials must be provided — Compose will reject startup with placeholders.

Configuration groups:

| Prefix | Purpose |
|--------|---------|
| `APP_*` | FastAPI settings, service authentication, environment |
| `POSTGRES_*` | PostgreSQL connection, pool tuning, migrations |
| `NEO4J_*` | Neo4j connection, database, pool, fuzzy thresholds |
| `UPLOAD_*`, `WORKER_*`, `EXTRACTION_*` | Ingestion limits, worker concurrency, parsing bounds |
| `LLM_*` | Structured-output provider (endpoint, model, API key, schema version) |
| `EMBEDDING_*` | Embedding provider for semantic search |
| `SEARCH_*` | Candidate set limits, exact/ANN thresholds, result caps |
| `OBSERVABILITY_*` | Tracing, metrics namespace, commit/build metadata |

**Production note**: Set `APP_ENVIRONMENT=production` only with a certificate-verified `neo4j+s://` or `bolt+s://` endpoint — enforced at startup.

## API Reference

### Health & Observability

| Endpoint | Auth | Description |
|----------|------|-------------|
| `GET /api/v1/health/live` | None | Liveness probe |
| `GET /api/v1/health/ready` | Bearer token | Readiness with full dependency status |
| `GET /api/v1/health/metrics` | Bearer token | Prometheus metrics |

For structured-output failures, inspect `llm.structured_parse` or `llm.search_intent`
in Langfuse. The span shows the provider HTTP status, `errorCode` and `retryable`.
`LLM_SCHEMA_REJECTED` means the provider rejected the requested schema before
generation. Check the schema before resubmitting. `LLM_REQUEST_REJECTED` covers
other permanent request failures. Neither triggers a worker retry. Both return
HTTP 502 for synchronous matching.

With `OBSERVABILITY_CAPTURE_PAYLOADS=true`, check `provider_error` in the span
metadata for the schema name, recognized provider fields and a sanitized
summary of the schema issue. Use `provider_request_id` when available to
correlate the rejection. The raw error body stays out of traces.

### Candidate Ingestion

| Endpoint | Auth | Description |
|----------|------|-------------|
| `POST /api/v1/candidate-ingestions` | Bearer token | Submit document for processing (multipart: `document`, `telegramId`, `sourceMessageId`; headers: `Idempotency-Key`, optional `X-Document-Size`) |
| `GET /api/v1/candidate-ingestions/{job_id}` | Bearer token | Check ingestion status (QUEUED, PARSING, PROJECTING, COMPLETED, FAILED) |

### Candidate Matching

| Endpoint | Auth | Description |
|----------|------|-------------|
| `POST /api/v1/candidate-matches` | Bearer token | Match candidates to a job description |

**Request**:
```json
{
  "jobDescription": "Senior Python Engineer with 5+ years...",
  "scoreThreshold": 0.6,
  "resultLimit": 20
}
```

**Response** (abridged):
```json
{
  "intentSchemaVersion": "1.0.0",
  "searchPlanVersion": "2024.01.15",
  "aliasCatalogVersion": "2024.01.10",
  "normalizerVersion": "2024.01.01",
  "planComplete": true,
  "provisional": false,
  "unresolvedMandatoryRequirements": [],
  "matches": [
    {
      "candidateId": "cand-abc123",
      "finalScore": 0.87,
      "evidenceCoverage": 0.78,
      "structuredSignals": [
        {"signalId": "skill-python", "category": "structured", "score": 1.0, "evidencePresent": true, "matchMethod": "canonical_key"},
        {"signalId": "exp-years", "category": "structured", "score": 0.8, "evidencePresent": true, "matchMethod": "range_ratio"}
      ],
      "semanticSignals": [
        {"signalId": "role-meaning", "category": "semantic", "score": 0.92, "evidencePresent": true, "matchMethod": "exact_cosine_max"}
      ],
      "matchSummary": ["skill-python:canonical_key", "role-meaning:exact_cosine_max", "exp-years:range_ratio"]
    }
  ]
}
```

## How matching works

`SEARCH_ENGINE=plan` remains the default while the agent is evaluated. Both engines
serve `POST /api/v1/candidate-matches`. Candidate Search never sends a Job Alert.

### Plan engine

1. **Extract Intent** — LLM reads the job description and outputs structured requirements with types (skill, experience, location, certification, language, role_title, industry, employment_type, proficiency) plus semantic "meaning" queries for roles/projects.

2. **Resolve Aliases** — Each requirement is mapped to a canonical key via the alias catalog (exact, alias, or fuzzy Levenshtein). Unresolved mandatory requirements are flagged.

3. **Build Search Plan** — Hard constraints (mandatory structured signals) filter the candidate pool first. Remaining signals become weighted scoring inputs; semantic queries become vector searches.

4. **Retrieve & Score** —
   - Fetch candidate facts from Neo4j (skills, roles, locations, certifications, languages, experience tenures, embeddings)
   - Compute structured scores (1.0 for canonical match, 0 otherwise; range ratio for experience)
   - Compute semantic scores via exact cosine or ANN on role/project embeddings
   - Aggregate with weights, filter by threshold, sort by score → coverage → candidate_id

5. **Return** — Ranked matches with per-signal breakdown, evidence coverage, and a human-readable summary.

The plan engine uses fixed queries. For a given extracted intent, configuration and
graph snapshot, the application controls retrieval, scoring and ranking.

### Agent engine

Set `SEARCH_ENGINE=agent` on the API and start the internal `neo4j-mcp` Compose
service. The agent quotes requirements from the request. Code checks those quotes,
embeds descriptions of work together and reads the graph schema once per ten-minute
cache window. The agent then writes one parameterized read query per kind of
requirement. Code checks the query against the permitted graph path and validates
the evidence returned by Neo4j. Up to five batches run concurrently by default.

Each query returns up to 200 Candidates. For a full batch, the application reuses
the accepted query to check people found only by other batches. It scores names
by similarity, work by Project embeddings, and years by the fraction of the
minimum attained. Mandatory city and country are hard filters. Every accepted
requirement keeps its weight, including missing evidence. For the same accepted
criteria and rows, scoring and ranking are deterministic. Repeated searches may
produce different criteria or Cypher.

The response reports `matched`, `no_matches` or `no_criteria`. A failed batch sets
`searched: false` on its criteria and makes the response provisional. An unsearched
mandatory requirement has reason `not_searched`. If all batches fail or a mandatory
place cannot be searched, the API returns `SEARCH_AGENT_FAILED`. There is no automatic
fallback to the plan engine.

See the [retrieval flowchart](docs/design/flowcharts/candidate_retrieval_scoring_workflow.mermaid)
and [evaluation results](.scratch/agentic-candidate-search/issues/16-evaluate-full-job-descriptions.md).

## Testing

```bash
# Lint
uv run ruff check .

# Unit tests
uv run pytest

# Integration tests (require TEST_POSTGRES_DSN, TEST_NEO4J_*)
uv run pytest -m integration
```

## Project Structure

```
src/job_matching/
├── api/
│   ├── v1/
│   │   ├── ingestions.py      # Candidate ingestion endpoints
│   │   └── matches.py         # Candidate matching endpoint
│   ├── dependencies.py        # FastAPI dependency providers
│   ├── errors.py              # Error handlers
│   └── router.py              # Route composition
├── core/
│   ├── config.py              # Pydantic Settings (all env groups)
│   ├── lifespan.py            # Startup/shutdown lifecycle
│   └── runtime.py             # ApplicationRuntime (workers, connectors, services)
├── db/
│   ├── neo4j.py               # Neo4j connector + session management
│   ├── neo4j_schema.py        # Schema DDL (constraints, indexes, vector)
│   ├── postgres.py            # PostgreSQL connector + pool
│   └── __init__.py
├── domain/
│   └── ingestion.py           # Domain errors, error codes
├── repositories/
│   ├── ingestion.py           # Job queue CRUD, status
│   ├── processing.py          # Parsed profile persistence
│   └── matching.py            # Candidate facts retrieval, semantic search
├── schemas/
│   ├── ingestion.py           # Ingestion request/response models
│   ├── matching.py            # Matching request/response, search plan, signals
│   └── profile.py             # Parsed profile, LLM profile schemas
├── security/
│   ├── auth.py                # Service identity (Bearer token)
│   ├── clamav.py              # ClamAV client
│   └── body_limit.py          # Request size middleware
├── services/
│   ├── matching.py            # CandidateMatchingService (orchestration, scoring)
│   ├── parsing.py             # LLM resume parsing with validation retries
│   ├── projection.py          # Neo4j graph projection (atomic, replay-safe)
│   ├── search_intent.py       # Search intent resolution, plan compilation
│   ├── search_extraction.py   # LLM job description → structured intent
│   ├── aliases.py             # Alias catalog, canonical keys, fuzzy resolution
│   ├── embeddings.py          # Embedding provider + enrichment
│   └── normalization.py       # Text normalization, Levenshtein, composite keys
├── workers/
│   ├── parsing_worker.py      # Lease-based parsing + embedding loop
│   └── graph_worker.py        # Lease-based graph projection loop
├── main.py                    # FastAPI app factory
└── observability.py           # Logging, tracing, metrics
```

## License


---

## Alias Catalog Enrichment (Offline LLM-Assisted)

The alias catalog (`src/job_matching/resources/alias_catalog.v2.json`) is the authoritative source for canonical entity resolution across all domains (skills, certifications, locations, languages, etc.). While the catalog is hand-curated, we provide an **offline enrichment pipeline** to help propose new aliases using an LLM — without ever changing the runtime resolution behavior.

### Key Principles

- **Catalog-side only** — Enrichment runs as a separate batch job, never during ingestion or search
- **No runtime LLM calls** — `AliasResolver`, `CandidateGraphProjector`, and `SearchIntentResolver` remain purely deterministic
- **Domain-scoped validation** — Alias uniqueness is validated within each domain only (cross-domain collisions are intentionally NOT checked, per architecture)
- **Human-in-the-loop** — Proposals are reviewed before merging; no auto-writes to the catalog

### Architecture

```
┌─────────────────────────────────────────────────────────────────────────────┐
│                    ALIAS ENRICHMENT PIPELINE (OFFLINE)                      │
├─────────────────────────────────────────────────────────────────────────────┤
│                                                                             │
│  alias_catalog.v2.json ──▶ LLM Candidate Generation ──▶ Validation Gate    │
│                              (per entity, batched)    (domain-scoped)       │
│                                  │                        │                │
│                                  ▼                        ▼                │
│                          Proposed Aliases         Validation Report       │
│                                  │                        │                │
│                                  └──────────┬─────────────┘                │
│                                             ▼                            │
│                                    Human Review (diff)                   │
│                                             │                            │
│                                             ▼                            │
│                                    alias_catalog.v3.json                 │
│                                                                             │
└─────────────────────────────────────────────────────────────────────────────┘
```

### Running the Enrichment Job

```bash
# Dry run for a single domain (default output: markdown to stdout)
uv run python -m job_matching.services.alias_enrichment.enrichment_job --domain skill --dry-run

# Full run for all domains, save markdown report
uv run python -m job_matching.services.alias_enrichment.enrichment_job --all-domains --output report.md

# Limit entities per domain (for testing)
uv run python -m job_matching.services.alias_enrichment.enrichment_job --domain certification --limit 5 --output candidates.json --format json

# After human review, apply approved report to create new catalog version
uv run python -m job_matching.services.alias_enrichment.enrichment_job --apply-report report.json --output-catalog src/job_matching/resources/alias_catalog.v3.json
```

### CLI Options

| Option | Description |
|--------|-------------|
| `--catalog PATH` | Path to input catalog (default: `src/job_matching/resources/alias_catalog.v2.json`) |
| `--domain DOMAIN` | Single domain to process (skill, certification, city, language, country, role_title, industry, employment_type, proficiency, organization, certification_issuer) |
| `--all-domains` | Process all domains |
| `--limit N` | Limit entities per domain (for testing) |
| `--dry-run` | Default: no catalog changes, just produce report |
| `--output PATH` | Output report file (default: stdout) |
| `--format FORMAT` | `markdown` or `json` (default: markdown) |
| `--apply-report PATH` | Apply a previously generated JSON report to create new catalog version |
| `--output-catalog PATH` | Output path for new catalog version (required with `--apply-report`) |

### Validation Gate (Domain-Scoped)

The validation gate enforces these rules **within each domain only**:

1. **Within-domain uniqueness** — Reject if `normalize_text(alias)` already belongs to a **different** canonical key in the same domain
2. **Canonical collision** — Reject if normalized alias equals another entity's canonical display name in the same domain
3. **Format sanity** — Reject aliases that are:
   - Too short (< 2 chars after normalization, configurable)
   - In the generic denylist (overly broad terms like "api", "ui", "dev", "v1", etc.)

Cross-domain collisions are **not checked** — `skill:python` and `city:python` can both exist because `canonical_key()` prefixes with domain.

### Report Formats

**Markdown** (human-readable diff):
```markdown
## Domain: skill

### Entity: `skill:javascript` (JavaScript)
**Existing Aliases:** js, javascript

#### ✅ Accepted
- `ecmascript` → `ecmascript`
- `es6` → `es6`

#### ❌ Rejected
- `ts` → `ts` — normalized alias already belongs to different entity in same domain: ['skill:typescript']
- `python` → `python` — alias in generic denylist
```

**JSON** (machine-readable):
```json
{
  "catalog_version": "candidate-aliases-v2",
  "normalizer_version": "candidate-normalizer-v2-0.85-0.886",
  "domain_reports": {
    "skill": {
      "entity_reports": [
        {
          "canonical_key": "skill:javascript",
          "canonical_display": "JavaScript",
          "existing_aliases": ["js", "javascript"],
          "proposed_aliases": ["ecmascript", "es6", "ts"],
          "results": [
            {"proposed_alias": "ecmascript", "normalized_alias": "ecmascript", "status": "accepted", "reason": "passed all validation checks"},
            {"proposed_alias": "es6", "normalized_alias": "es6", "status": "accepted", "reason": "passed all validation checks"},
            {"proposed_alias": "ts", "normalized_alias": "ts", "status": "rejected", "reason": "normalized alias already belongs to different entity in same domain: ['skill:typescript']"}
          ]
        }
      ],
      "summary": {"accepted": 2, "rejected": 1, "needs_human_review": 0, "total": 3}
    }
  }
}
```

### Versioning & Deployment

- On approval, the tool produces `alias_catalog.v3.json` (or next version) — **never mutates in place**
- Version increment follows the `v{N}` suffix pattern in `catalogVersion`
- Compatible with `normalizerVersion` gating so in-flight graph state isn't affected by the new catalog version
- Deploy by replacing the catalog file and restarting workers (or hot-reload if implemented)

### Testing

```bash
# Run validation tests
uv run pytest tests/test_alias_enrichment_validation.py -v

# All tests pass: 21 tests covering:
# - Basic validation (length, denylist, acceptance)
# - Within-domain uniqueness (different entity, same entity duplicate)
# - Canonical display collision
# - Cross-domain isolation (NOT checked)
# - Certification domain specifics
# - City domain specifics
# - Domain-level and multi-domain validation
# - Idempotency
# - Edge cases (special chars, unicode)
# - Report structure
```

### Constraints & Guarantees

| Constraint | Status |
|------------|--------|
| No changes to `AliasResolver.resolve()` | ✅ Enforced |
| No changes to `CandidateGraphProjector._resolve()` | ✅ Enforced |
| No changes to `SearchIntentResolver` | ✅ Enforced |
| No changes to `canonical_key()` / `normalized_aliases()` | ✅ Enforced |
| No runtime LLM calls during ingestion/search | ✅ Enforced (offline only) |
| No reads/writes to live Neo4j `normalizedAliases` | ✅ Catalog-side only |
| Idempotent runs | ✅ Same input → same output |

---

## TODO / Roadmap

- [ ] **RedisVL semantic caching for candidate matching** — Cache embedding lookups and match results using Redis Vector Library (RedisVL) to accelerate repeated job description queries. Semantic cache keys derived from normalized intent hashes; TTL and invalidation tied to candidate graph projection snapshots.

- [ ] **Telegram bot service integration** — Expose ingestion and matching via a Telegram bot: `/start` onboarding, document forwarding for ingestion, `/match <job description>` for interactive candidate search, status notifications on ingestion completion, and webhook-based deployment for production.
