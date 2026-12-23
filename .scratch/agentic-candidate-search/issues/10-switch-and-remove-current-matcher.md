# 10 — Switch to the agent and remove the current matcher

Status: ready-for-human
Blocked by: 08, 09, 16

Spec: `.scratch/agentic-candidate-search/spec.md` · ADR: `docs/adr/0005-agent-written-cypher-for-candidate-search.md`

## What to build

Needs a person to accept the evaluation results, including time and cost per search.

- Make `agent` the default and run it on real Job Descriptions.
- Then remove `SEARCH_ENGINE` and the current matcher: `search_intent.py`,
  `search_extraction.py`, the fixed queries in `repositories/matching.py`, and settings
  nothing else uses. Keep the alias catalog, which ingestion needs.
- Update the README: how matching works, and the determinism guarantee.
- Update `docs/design/flowcharts/candidate_retrieval_scoring_workflow.mermaid`.
- Mark ADRs 0005 and 0006 as implemented.

## Acceptance criteria

- [ ] The pass marks of issues 09 and 16 are met, and a person has approved the switch.
- [ ] No code refers to the removed modules or settings.
- [ ] Ingestion tests still pass.
- [x] The README no longer says that the LLM never writes Cypher.

## Comments

### 2026-12-23

Hold the switch. Issue 16 still flags an extra criterion. The default remains
`plan` and the agent is available through `SEARCH_ENGINE=agent`. Documentation
describes both engines during this rollout. Using real Job Descriptions and
retiring the plan engine remain pending the evaluation gates and human approval.
