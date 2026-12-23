# 11 — Batches, parameters and settings

Status: ready-for-agent
Blocked by: —

Spec: `.scratch/agentic-candidate-search/spec.md` · ADR: `docs/adr/0006-one-query-per-criterion-kind.md`

## What to build

Turn accepted criteria into batches, as in "Batches" in the spec. This is a plain
function: no model, no database.

- One batch per `kind`, in the order the kinds first appear. Criterion ids stay unique
  across the whole search.
- Build each batch's `$criteria`, `$candidateIds`, `$wordScore` and `$embeddingModel`.
  The old parameters per Criterion (`$c1Terms`, `$c2Vector`, `$c3Years`) go away in
  issue 13, when nothing uses them.
- Embed all `work` criteria in one call, as today.
- Keep the table of paths per kind in one place. The guard (issue 12) and the
  instructions (issue 13) both read it.
- Add the three `SEARCH_AGENT_BATCH_*` settings to the configuration, `.env.example` and
  `compose.yaml`.

## Acceptance criteria

- [x] The 19 criteria from the failed search (10 kinds) give 10 batches, and every Criterion is in exactly one.
- [x] Forty skills give one batch.
- [x] `minimumYears` arrives as `years`, and vectors have the configured length.
- [x] No criteria give no batches.

## Comments

The original private Job Description is not stored. The regression uses 19
synthetic criteria across ten kinds, preserving the size and grouping of the
failure. The full evaluation also exercises all eleven kinds.
