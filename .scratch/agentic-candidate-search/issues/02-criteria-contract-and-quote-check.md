# 02 — Criteria contract and quote check

Status: ready-for-agent
Blocked by: —

Spec: `.scratch/agentic-candidate-search/spec.md` · ADR: `docs/adr/0005-agent-written-cypher-for-candidate-search.md`

## What to build

The proposed and accepted Criterion models and the function that turns one into the
other, following the spec's "Criteria" section.

- Whole words only: "java" is not quoted by "javascript".
- Collapse spaces and ignore case before comparing. Line breaks count as spaces.
- Number words count for `minimumYears`: "five years" states 5.
- Drop exact duplicates. Lowercase `terms`, and use `observed` when `terms` is empty.
- Ids are `c1`, `c2`, … in the order accepted. Thresholds come from settings.

## Acceptance criteria

- [ ] "find", "find me good candidates" and "hello" accept nothing, whatever the agent proposes.
- [ ] Python proposed for the text "find" is rejected with a reason.
- [ ] "3+ years" accepts 3 and rejects 5.
- [ ] A quote split across two lines of a Job Description is accepted.
- [ ] "C++", "C#" and ".NET" can be quoted.
- [ ] Each rejection message names the Criterion and the reason.
