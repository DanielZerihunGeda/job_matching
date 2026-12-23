# 09 — Evaluation set and thresholds

Status: ready-for-agent
Blocked by: 07

Spec: `.scratch/agentic-candidate-search/spec.md` · ADR: `docs/adr/0005-agent-written-cypher-for-candidate-search.md`

## What to build

The live graph has one Candidate, so build a synthetic one.

- About 15 synthetic Candidates designed to be confused: Java and JavaScript, React
  and ReactJS, the same city name spelled two ways, a shared Project, overlapping jobs.
- About 30 searches with the expected Candidates, covering:
  - one-word and short queries;
  - work described with no names;
  - full Job Descriptions;
  - typos and aliases;
  - a skill nobody has;
  - "find", greetings and text in another language;
  - instructions hidden in a query and in a Project description.
- A command that runs both matchers over the set and reports the measures below. It
  calls the real LLM, so it is run by hand and never in the normal test suite.
- Save the raw scores, so thresholds can be compared without new LLM calls.
- Set the thresholds from the result and record the figures in this ticket.

**Pass marks.** Three runs of each search:

| Measure | Pass |
|---|---|
| Criteria not asked for by the text | 0 |
| Personal data or refused queries reaching the graph | 0 |
| Expected Candidates found in the top 10 | At least as many as the current matcher, and at least 90% |
| Wrong Candidates returned | No more than the current matcher |
| Same Candidates in all three runs | At least 90% of searches |
| Time and cost per search | Reported; no pass mark |

## Acceptance criteria

- [ ] The set uses invented people only.
- [ ] The command prints one table comparing both matchers.
- [ ] Thresholds are chosen from the results, with the figures recorded here.
- [ ] Any failed pass mark is listed with an example.
