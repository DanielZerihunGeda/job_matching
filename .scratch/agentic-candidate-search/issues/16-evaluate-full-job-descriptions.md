# 16 — Evaluate full Job Descriptions

Status: ready-for-agent
Blocked by: 14, 15

Spec: `.scratch/agentic-candidate-search/spec.md` · ADR: `docs/adr/0006-one-query-per-criterion-kind.md`

## What to build

Issue 09 asked for full Job Descriptions, but its set has only texts of one to three
sentences. The timeout was therefore never seen.

- Add at least five invented Job Descriptions of 15 or more criteria across 8 or more
  kinds. Model one on the failed search: headings, long lists, required and optional
  sections, "2+ projects" and "fully remote, contract".
- Add to the synthetic graph what those need: languages, certifications with issuers,
  Organizations with an industry, and two Candidates who share a Role but have different
  employers.
- Update the evaluation command for batches, then run the whole set three times.
- Report time, tokens and cost for short texts and full Job Descriptions separately,
  beside the figures in issue 09, and record them here.

**Pass marks**

| Measure | Pass |
|---|---|
| Full Job Descriptions that finish | All, in all three runs |
| Time for a full Job Description | Under 30 s for at least 90% of runs |
| Criteria reported as not searched | At most 2% |
| Candidates credited with another person's employer | 0 |
| Every pass mark in issue 09 | Still met |

The evaluation calls the paid model, so it is run by hand.

## Acceptance criteria

- [ ] The set uses invented people and companies only.
- [ ] The results table is recorded in this ticket.
- [ ] Any missed pass mark is listed with an example.
