# 15 — Criteria: years, projects and remote work

Status: ready-for-agent
Blocked by: —

Spec: `.scratch/agentic-candidate-search/spec.md` · ADR: `docs/adr/0006-one-query-per-criterion-kind.md`

## What to build

Fix two mistakes the failed Job Description showed. Both would give wrong results even
without the timeout.

- **Projects read as years.** "2+ substantial AI/ML projects" became two years of
  experience. Reject `experience_years` unless the quote has a word for years. Keep the
  words in one list: English, plus the languages the evaluation set uses. The rejection
  tells the agent to use `work` for a number of projects.
- **Two requirements in one Criterion.** "Fully remote, contract" became one
  `employment_type`. Instruct the agent to submit one requirement per Criterion, to use
  only the engagement types the profile schema allows, and to submit nothing for remote
  or on-site work.

## Acceptance criteria

- [ ] Rejected as years: "2+ substantial AI/ML projects".
- [ ] Accepted as years: "at least five years", "3+ yrs", "5 años de experiencia".
- [ ] The instructions cover both cases with a short example.
- [ ] The existing criteria tests still pass.
