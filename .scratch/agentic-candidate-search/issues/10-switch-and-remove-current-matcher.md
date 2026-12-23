# 10 — Switch to the agent and remove the current matcher

Status: ready-for-human
Blocked by: 08, 09

Spec: `.scratch/agentic-candidate-search/spec.md` · ADR: `docs/adr/0005-agent-written-cypher-for-candidate-search.md`

## What to build

Needs a person to accept the evaluation results, including time and cost per search.

- Make `agent` the default and run it on real Job Descriptions.
- Then remove `SEARCH_ENGINE` and the current matcher: `search_intent.py`,
  `search_extraction.py`, the fixed queries in `repositories/matching.py`, and settings
  nothing else uses. Keep the alias catalog, which ingestion needs.
- Update the README: how matching works, and the determinism guarantee.
- Update `docs/design/flowcharts/candidate_retrieval_scoring_workflow.mermaid`.
- Mark ADR 0005 as implemented.

## Acceptance criteria

- [ ] Issue 09's pass marks are met, and a person has approved the switch.
- [ ] No code refers to the removed modules or settings.
- [ ] Ingestion tests still pass.
- [ ] The README no longer says that the LLM never writes Cypher.
